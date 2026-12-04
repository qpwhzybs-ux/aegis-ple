# Copyright 2026 Aegis-PLE Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Hardened, prompt-cache-first streaming LLM engine for Aegis-PLE.

Supports all eleven Google-sponsored `google-cloud/*` models as well as local
OpenAI, Anthropic, Gemini, and OpenAI-compatible endpoints:
- Preserves Gemini `extra_content` thought signatures and Claude signed
  `thinking_blocks` across streamed tool-call turns.
- Adds explicit Claude `cache_control` breakpoints while keeping earlier
  conversation prefixes byte-stable for maximum cache hit rates.
- Leaves `reasoning_effort` unset in `auto` mode for `google-cloud/*` endpoints
  so the evaluation gateway injects the model's highest tier (`XHIGH` on
  Gemini 4 Neon/Hydrogen, `HIGH` on Carbon/Argon, `max` on Claude/GLM).
- Attaches multimodal images safely in `role: "user"` follow-up messages with
  sliding-window image eviction and automatic HTTP 400 fallback for text-only
  endpoints.
- Implements deadline-aware retries, Responses API fallback, and cache-aware
  context compaction.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
import types
from typing import Any

import openai
import prompts
import taskbridge
import tools as tools_mod

MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions", re.I
)
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)|extra (inputs|fields)|unexpected",
    re.I,
)
VISION_UNSUPPORTED = re.compile(
    r"image_url|image input|vision|multimodal|does not support image|"
    r"invalid content type.{0,40}image",
    re.I,
)
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

RETRY_WAITS = (5, 15, 30, 60, 120)
KEEP_RECENT_RESULTS = 14
MAX_ACTIVE_IMAGES = 6
MIN_OUTPUT = 1024
UNREAD_KEEP = 600
CONTEXT_MARGIN = 1024


@dataclasses.dataclass
class UsageTotals:
  """Cumulative token usage tracker for phase telemetry."""

  calls: int = 0
  input_tokens: int = 0
  cached_tokens: int = 0
  output_tokens: int = 0

  def add(self, inp: int, out: int, cached: int) -> None:
    self.calls += 1
    self.input_tokens += inp
    self.output_tokens += out
    self.cached_tokens += cached

  def summary(self) -> str:
    hit = (
        100.0 * self.cached_tokens / self.input_tokens
        if self.input_tokens > 0
        else 0.0
    )
    return (
        f"calls={self.calls} in={self.input_tokens:,}"
        f" cached={self.cached_tokens:,} ({hit:.1f}%)"
        f" out={self.output_tokens:,}"
    )


def resolve_effort(
    model_api: str, model_name: str, configured: str = "auto"
) -> dict[str, str]:
  """Resolves `reasoning_effort` parameter for the target model & gateway."""
  cfg = (configured or "auto").strip().lower()
  if cfg in ("none", "off"):
    return {}
  if cfg == "auto":
    # Omit reasoning_effort for google-cloud/* so the competition gateway
    # injects the model's true highest level (XHIGH on Gemini 4 Neon/Hydrogen,
    # HIGH on Carbon/Argon, max on Claude/GLM).
    if model_api.startswith("google-cloud/"):
      return {}
    low = model_name.lower()
    if any(k in low for k in MAX_EFFORT_MODELS):
      return {"reasoning_effort": "max"}
    if any(k in low for k in ("gemini", "gpt-oss", "o1", "o3", "o4", "grok")):
      return {"reasoning_effort": "high"}
    return {}
  return {"reasoning_effort": cfg}


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's JSON arguments and normalizes `call['arguments']`."""

  def reject(constant: str) -> None:
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def visible(text: str) -> str:
  """Strips inline `<think>...</think>` blocks from response text."""
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null provider-specific extra fields from a streamed object."""
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas."""
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Recursively merges streamed provider-specific extra fields."""
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def signed(block: Any) -> bool:
  """Returns whether a Claude thinking block carries a signature or data."""
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`."""
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]], cache_mark: bool) -> list[dict[str, Any]]:
  """Adds Claude `cache_control` breakpoints on the system & newest messages."""
  if not cache_mark or not messages:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m = out[i]
    content = m.get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    elif isinstance(content, list) and content:
      blocks = list(content)
      last = blocks[-1]
      if isinstance(last, dict):
        blocks[-1] = {**last, "cache_control": {"type": "ephemeral"}}
      out[i] = {**m, "content": blocks}
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items."""
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        converted = []
        for blk in content:
          if isinstance(blk, dict) and blk.get("type") == "image_url":
            url = (blk.get("image_url") or {}).get("url") or ""
            converted.append({"type": "input_image", "image_url": url})
          elif isinstance(blk, dict) and blk.get("type") == "text":
            converted.append(
                {"type": "input_text", "text": blk.get("text") or ""}
            )
        items.append({"role": m["role"], "content": converted})
      else:
        items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Normalizes Responses API usage to match Chat Completions shape."""
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


class Reply:
  """Accumulates a streamed completion response and its tool calls."""

  def __init__(self):
    self.text = ""
    self.reasoning = ""
    self.calls: dict[int, dict[str, Any]] = {}
    self.usage: Any = None
    self.finish: str | None = None
    self.extra: dict[str, Any] = {}
    self._by_index: dict[int, int] = {}
    self._by_id: dict[str, int] = {}
    self._last: int | None = None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta, preserving extra_content fields."""
    index = getattr(part, "index", None)
    call_id = getattr(part, "id", None) or ""
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for conversation history."""
    msg: dict[str, Any] = {
        **self.extra,
        "role": "assistant",
        "content": self.text or None,
    }
    if self.calls:
      msg["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      msg["reasoning_content"] = self.reasoning
    return drop_thinking(msg, unless=signed)


class OutOfTime(Exception):
  """Raised when retrying a failed call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):
  """Raised when a streamed reply is cut off by its per-step deadline."""


class StreamBadRequest(openai.OpenAIError):
  """Raised when an SSE stream reports a non-retryable bad request error."""


class StreamCut(openai.OpenAIError):
  """Raised when an SSE stream terminates before emitting a finish reason."""


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error as StreamBadRequest or retryable StreamCut."""

  def field(name: str) -> Any:
    return (
        error.get(name) if isinstance(error, dict) else getattr(error, name, None)
    )

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


def evict_excess_images(
    messages: list[dict[str, Any]], max_images: int = MAX_ACTIVE_IMAGES
) -> int:
  """Evicts oldest image_url blocks once active images exceed `max_images`."""
  positions: list[tuple[int, int]] = []
  for mi, m in enumerate(messages):
    content = m.get("content")
    if isinstance(content, list):
      for bi, blk in enumerate(content):
        if isinstance(blk, dict) and blk.get("type") == "image_url":
          positions.append((mi, bi))
  overflow = len(positions) - max_images
  if overflow <= 0:
    return 0
  for mi, bi in positions[:overflow]:
    messages[mi]["content"][bi] = {
        "type": "text",
        "text": "[earlier image omitted to save context]",
    }
  return overflow


def strip_all_images(messages: list[dict[str, Any]]) -> bool:
  """Replaces all image_url blocks in `messages` with text notes."""
  changed = False
  for m in messages:
    content = m.get("content")
    if isinstance(content, list):
      new_blocks = []
      for blk in content:
        if isinstance(blk, dict) and blk.get("type") == "image_url":
          changed = True
          new_blocks.append({
              "type": "text",
              "text": "[image omitted: model endpoint does not support image_url]",
          })
        else:
          new_blocks.append(blk)
      m["content"] = new_blocks
  return changed


def make_image_message(images: list[tools_mod.PendingImage]) -> dict[str, Any]:
  """Builds a clean `role: "user"` multimodal follow-up message."""
  blocks: list[dict[str, Any]] = [
      {"type": "text", "text": "Visual inspection attachment(s):"}
  ]
  for img in images:
    blocks.append({"type": "text", "text": f"[{img.label}]"})
    blocks.append({
        "type": "image_url",
        "image_url": {"url": f"data:{img.mime};base64,{img.b64}"},
    })
  return {"role": "user", "content": blocks}


class ConversationRunner:
  """Executes a tool-calling agent conversation with streaming & compaction."""

  def __init__(
      self,
      session: taskbridge.Session,
      suite: tools_mod.ToolSuite,
      client: openai.AsyncOpenAI | None = None,
      *,
      model_api: str | None = None,
      model_name: str | None = None,
      effort_cfg: str = "auto",
      max_output_tokens: int = 32000,
      compact_at_tokens: int = 220000,
      read_only: bool = False,
      phase_name: str = "worker",
  ):
    self.session = session
    self.suite = suite
    self.model_api = model_api or os.environ.get("MODEL_API", "")
    self.model = model_name or os.environ.get("MODEL_NAME", "")
    self.client = client or openai.AsyncOpenAI(
        base_url=os.environ.get("MODEL_BASE_URL"),
        api_key=os.environ.get("MODEL_API_KEY") or "none",
        max_retries=0,
        timeout=900,
    )
    self.cache_mark = "claude" in self.model.lower()
    self.read_only = read_only
    self.phase_name = phase_name
    self.effort = resolve_effort(self.model_api, self.model, effort_cfg)
    self.output_ceiling = max_output_tokens
    self.max_output = max_output_tokens
    self.compact_threshold = compact_at_tokens
    self.context_window: int | None = None
    self.token_limit = "max_completion_tokens"
    self.responses = self.model.lower().startswith(RESPONSES_MODELS)
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    self.usage_totals = UsageTotals()
    self.turns = 0

  def active_tools(self) -> list[dict[str, Any]]:
    return self.suite.schemas(read_only=self.read_only)

  async def run_loop(
      self,
      *,
      reserve_sec: float,
      max_turns: int | None = None,
      update_final: bool = True,
  ) -> str:
    """Runs the tool-calling loop until the model answers or time runs low."""
    nudges, head = 0, ""
    step_turns = 0
    while True:
      left = self.session.time_left()
      if left is not None and left < reserve_sec:
        return await self.wrap_up("Time is almost up for this phase.", reserve_sec)
      if max_turns is not None and step_turns >= max_turns:
        return await self.wrap_up(
            "Step turn budget reached; provide your concise final response now.",
            reserve_sec,
        )
      step_turns += 1
      self.turns += 1
      try:
        reply = await self.complete(reserve=reserve_sec, head=head if update_final else None)
      except OutOfTime:
        return await self.wrap_up(
            "Time is almost up and the model stopped answering.", reserve_sec
        )
      except CutOff:
        return await self.wrap_up("Time is almost up for this phase.", reserve_sec)

      arguments = [parse_arguments(c) for c in reply.calls.values()]
      if reply.text or reply.calls:
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if update_final and text:
        self.session.final_message = text

      if not reply.calls:
        if visible(reply.text) and reply.finish == "length":
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and write long"
                  " artifacts to files with write_file."
              ),
          })
          continue
        if visible(reply.text) or nudges >= 2:
          return text or (self.session.final_message if update_final else "")
        nudges += 1
        self.messages.append({
            "role": "user",
            "content": (
                "Continue the task; when finished, reply with your concise"
                " summary."
            ),
        })
        continue

      nudges, head = 0, ""
      self.suite.drain_images()
      for call, args in zip(reply.calls.values(), arguments):
        result = (
            await self.suite.dispatch(
                call["name"], args, read_only=self.read_only
            )
            if isinstance(args, dict)
            else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        self.messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": result,
        })

      left = self.session.time_left()
      if left is not None:
        rem_min = max(0, int((left - reserve_sec) // 60))
        self.messages[-1]["content"] += f"\n[{rem_min} minutes left in phase]"

      pending_imgs = self.suite.drain_images()
      if pending_imgs and self.suite.vision_supported:
        self.messages.append(make_image_message(pending_imgs))
        evicted = evict_excess_images(self.messages, MAX_ACTIVE_IMAGES)
        if evicted:
          await self.session.log(
              f"{self.phase_name}: evicted {evicted} older image(s) from context"
          )

      if self.prompt_tokens > self.compact_at():
        await self.compact(reserve=reserve_sec)

  async def wrap_up(self, why: str, reserve_sec: float) -> str:
    """Asks for a final tool-free response when a phase deadline is hit."""
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop calling tools now and reply with your concise final"
            " answer."
        ),
    })
    left = self.session.time_left()
    call_reserve = (
        0.0
        if left is None
        else max(0.0, left - max(5.0, taskbridge.time_share(left, 30.0)))
    )
    try:
      reply = await self.complete(
          tool_choice="none", reserve=call_reserve, head=""
      )
      text = visible(reply.text)
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    return text or self.session.final_message

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float = 0.0,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and 400-error self-remedy."""
    waits = iter(RETRY_WAITS)
    while True:
      try:
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc), reserve):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure: Exception = exc
      except StreamBadRequest as exc:
        if await self.remedy(str(exc), reserve):
          continue
        raise
      except (openai.APIError, StreamCut) as exc:
        failure = exc

      wait = next(waits, None)
      if wait is None:
        raise failure
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"{self.phase_name}: model failed ({str(failure)[:250]}); no time"
            f" to wait {wait}s"
        )
        raise OutOfTime(str(failure)[:250]) from failure
      await self.session.log(
          f"{self.phase_name}: model failed ({str(failure)[:250]}); retrying"
          f" in {wait}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str, reserve: float) -> bool:
    """Self-heals common HTTP 400 errors so the run never crashes on 400."""
    if VISION_UNSUPPORTED.search(error):
      if strip_all_images(self.messages):
        self.suite.vision_supported = False
        await self.session.log(
            f"{self.phase_name}: endpoint rejected image_url; falling back to"
            " text-only mode"
        )
        return True
    if CONTEXT_FULL.search(error):
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() is not None
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True, reserve=reserve)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def use_responses(self, error: str) -> bool:
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    if not self.effort or not re.search(r"reasoning[._]effort|thinking", error, re.I):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    return (
        self.context_window - self.prompt_tokens - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    if not self.context_window:
      return self.compact_threshold
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(self.compact_threshold, self.context_window - room - CONTEXT_MARGIN),
    )

  def estimate_prompt_tokens(self) -> int:
    return (
        sum(
            len(json.dumps({k: v for k, v in m.items() if k != "output_items"}))
            for m in self.messages
        )
        // 4
    )

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion up to `reserve` seconds before deadline."""
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()
    tools_payload = self.active_tools()

    async def read() -> None:
      if self.responses:
        await self.respond(reply, messages, tools_payload, tool_choice)
        return
      kwargs: dict[str, Any] = {
          "model": self.model,
          "messages": marked(messages, self.cache_mark),
          "stream": True,
          "stream_options": {"include_usage": True},
          **self.effort,
          self.token_limit: self.max_output,
      }
      if tools_payload:
        kwargs["tools"] = tools_payload
        kwargs["tool_choice"] = tool_choice
      stream = await self.client.chat.completions.create(**kwargs)
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    timeout = None if left is None else max(1.0, left - reserve)
    try:
      await asyncio.wait_for(read(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None:
        self.session.final_message = (
            visible(head + reply.text) or self.session.final_message
        )
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc

    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self,
      reply: Reply,
      messages: list[dict[str, Any]],
      tools_payload: list[dict[str, Any]],
      tool_choice: str,
  ) -> None:
    """Streams a single Responses API call into `reply`."""
    effort = self.effort.get("reasoning_effort")
    stream = await self.client.responses.create(
        model=self.model,
        input=response_input(messages),
        tools=[
            {"type": "function", **t["function"], "strict": False}
            for t in tools_payload
        ],
        tool_choice=tool_choice,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      return
    inp = reply.usage.prompt_tokens or 0
    out = reply.usage.completion_tokens or 0
    cached = (
        getattr(
            getattr(reply.usage, "prompt_tokens_details", None),
            "cached_tokens",
            0,
        )
        or 0
    )
    self.prompt_tokens = inp
    self.usage_totals.add(inp, out, cached)
    await self.session.usage(self.model, inp, out, cached)

  def unread(self) -> list[dict[str, Any]]:
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False, reserve: float = 0.0) -> bool:
    """Compacts conversation history without breaking tool pairs or thinking."""
    evict_excess_images(self.messages, 2)
    unread = {id(m) for m in self.unread()}
    results = [
        (n, m) for n, m in enumerate(self.messages) if m["role"] == "tool"
    ]
    cuts: list[int] = []
    size = max(
        self.estimate_prompt_tokens(), self.prompt_tokens if force else 0
    )
    for n, m in results if force else results[:-KEEP_RECENT_RESULTS]:
      if force and self.context_window and size <= self.compact_at():
        break
      if isinstance(m.get("content"), str) and len(m["content"]) > 600 and id(m) not in unread:
        size -= (len(m["content"]) - 400) // 4
        m["content"] = (
            m["content"][:400]
            + "\n[... trimmed to save context; re-read if needed ...]"
        )
        cuts.append(n)
    if cuts:
      await self.session.log(
          f"{self.phase_name}: compacted {len(cuts)} old tool result(s)"
      )
      self.prompt_tokens = self.estimate_prompt_tokens()
      if (
          not force
          or not self.context_window
          or self.prompt_tokens <= self.compact_at()
      ):
        return True

    cut = len(self.messages) - 6
    while cut > 3 and self.messages[cut]["role"] in ("tool", "user"):
      cut -= 1
    if cut < 10:
      return bool(cuts)
    try:
      notes = await self.stream(
          self.messages[:cut]
          + [{"role": "user", "content": prompts.COMPACT_SUMMARY_PROMPT}],
          "none",
          reserve,
      )
    except (openai.APIError, StreamCut, asyncio.TimeoutError) as exc:
      await self.session.log(
          f"{self.phase_name}: compaction summary failed ({str(exc)[:200]})"
      )
      return bool(cuts)
    await self.record(notes)
    text = visible(notes.text)
    if notes.finish is None or not text:
      return bool(cuts)
    if notes.finish == "length":
      text += "\n[notes cut off at output limit]"
    self.messages = (
        self.messages[:2]
        + [{
            "role": "user",
            "content": (
                "Engineering state handoff memo (earlier turns compacted):\n"
                + text
            ),
        }]
        + self.messages[cut:]
    )
    await self.session.log(
        f"{self.phase_name}: summarized {cut - 2} messages into handoff memo"
    )
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True

  def cut_unread(self) -> bool:
    unread = [
        m
        for m in self.unread()
        if isinstance(m.get("content"), str) and len(m["content"]) > 2 * UNREAD_KEEP
    ]
    if not unread:
      return False
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = tools_mod.clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True
