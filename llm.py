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

"""Hardened, prompt-cache-first streaming LLM engine for Aegis-PLE v2.

Supports two native transports with identical orchestration semantics:
1. **Native Gemini API (`google-genai` via `GOOGLE_GEMINI_BASE_URL`)**:
   - Used automatically on Gemini models (`google-cloud/gemini-*`, `gemini/*`)
     when `AEGIS_USE_NATIVE_GEMINI=1` and `GOOGLE_GEMINI_BASE_URL` is set.
   - Replays returned `Content.parts` verbatim (lossless `thought_signature`
     round-tripping across parallel `function_call` turns).
   - Uses per-part `media_resolution` (`LOW`/`MEDIUM`/`HIGH`) on PDF renders.
   - Keeps `thinking_level`, `system_instruction`, and `tools` byte-frozen for
     Gemini 4's 95% implicit KV prefix cache discount, and omits `thinking_config`
     in `auto` mode on `google-cloud/*` so the evaluation gateway injects `XHIGH`.
2. **OpenAI-Compatible Chat Completions & Responses API**:
   - Supports Claude Opus 5.5 (explicit `cache_control` breakpoints & signed
     `thinking_blocks`), GLM 5.2, GPT-OSS 120B, Gemma 4, Llama 4, and mocks.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import os
import random
import re
import types
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as gtypes
import openai
import prompts
import taskbridge
import tools as tools_mod

_transport_errs: list[type[BaseException]] = [ConnectionError]
for _mod_name, _attr_name in (
    ("httpx2", "HTTPError"),
    ("httpx", "HTTPError"),
    ("aiohttp", "ClientError"),
):
  try:
    _m = __import__(_mod_name)
    _cls = getattr(_m, _attr_name, None)
    if isinstance(_cls, type) and issubclass(_cls, BaseException):
      _transport_errs.append(_cls)
  except ImportError:
    pass
_TRANSIENT_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = tuple(
    _transport_errs
)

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

RETRY_WAITS = (5, 12, 25, 45, 75, 120, 180)
KEEP_RECENT_RESULTS = 16
MAX_ACTIVE_IMAGES = 18
MIN_OUTPUT = 1024
UNREAD_KEEP = 600
CONTEXT_MARGIN = 1024


@dataclasses.dataclass
class UsageTotals:
  """Cumulative token & cache telemetry tracker."""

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
  """Resolves OpenAI-compat `reasoning_effort` parameter for the target model."""
  cfg = (configured or "auto").strip().lower()
  if cfg in ("none", "off"):
    return {}
  if cfg == "auto":
    if model_api.startswith("google-cloud/"):
      return {}
    low = model_name.lower()
    if any(k in low for k in MAX_EFFORT_MODELS):
      return {"reasoning_effort": "max"}
    if any(k in low for k in ("gemini", "gpt-oss", "o1", "o3", "o4", "grok")):
      return {"reasoning_effort": "high"}
    return {}
  return {"reasoning_effort": cfg}


def resolve_native_thinking_level(
    model_api: str, model_name: str, configured: str = "auto"
) -> str | None:
  """Resolves Gemini native `thinking_level` (`LOW`/`MEDIUM`/`HIGH`/`XHIGH`).

  In `auto` mode on `google-cloud/*`, returns `None` so `thinking_config` is
  omitted and the evaluation gateway applies its true default (`XHIGH` on
  Gemini 4 Neon/Hydrogen, `HIGH` on Carbon/Argon/3.8-Flash).
  """
  cfg = (configured or "auto").strip().lower()
  if cfg in ("none", "off"):
    return None
  if cfg == "auto":
    if model_api.startswith("google-cloud/"):
      return None
    low = model_name.lower()
    if any(k in low for k in ("gemini-4", "gemini-3", "gemini-helium")):
      return "HIGH"
    return None
  mapped = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "XHIGH", "max": "XHIGH"}
  return mapped.get(cfg)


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


def _strip_schema_meta(obj: Any) -> Any:
  """Recursively removes `$schema` keys from JSON Schema dicts for Gemini."""
  if isinstance(obj, dict):
    return {
        k: _strip_schema_meta(v) for k, v in obj.items() if k != "$schema"
    }
  if isinstance(obj, list):
    return [_strip_schema_meta(v) for v in obj]
  return obj


def openai_tools_to_gemini(
    tools_payload: list[dict[str, Any]],
) -> list[gtypes.Tool]:
  """Converts OpenAI function-tool schemas into a single Gemini `Tool` list."""
  decls = []
  for t in tools_payload:
    fn = t.get("function") or {}
    params = _strip_schema_meta(
        fn.get("parameters") or {"type": "object", "properties": {}}
    )
    decls.append(
        gtypes.FunctionDeclaration(
            name=fn["name"],
            description=(fn.get("description") or fn["name"])[:2048],
            parameters_json_schema=params,
        )
    )
  return [gtypes.Tool(function_declarations=decls)] if decls else []


def _coalesce_native_parts(parts: list[gtypes.Part]) -> list[gtypes.Part]:
  """Coalesces adjacent unsigned plain-text parts while preserving all others verbatim."""
  out: list[gtypes.Part] = []
  for p in parts:
    is_plain_text = (
        p.text is not None
        and not p.thought
        and not p.thought_signature
        and p.function_call is None
        and p.inline_data is None
    )
    if (
        is_plain_text
        and out
        and out[-1].text is not None
        and not out[-1].thought
        and not out[-1].thought_signature
        and out[-1].function_call is None
        and out[-1].inline_data is None
    ):
      out[-1] = gtypes.Part.from_text(text=(out[-1].text or "") + (p.text or ""))
    else:
      out.append(p)
  return out


def _gemini_resolution_enum(res: str) -> gtypes.PartMediaResolutionLevel:
  r = (res or "MEDIUM").upper()
  if r == "LOW":
    return gtypes.PartMediaResolutionLevel.MEDIA_RESOLUTION_LOW
  if r == "HIGH":
    return gtypes.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
  return gtypes.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM


def messages_to_gemini_contents(
    messages: list[dict[str, Any]],
    *,
    use_media_resolution: bool = True,
) -> tuple[str, list[gtypes.Content]]:
  """Converts conversation history into `(system_instruction, contents)`.

  When a model message carries `_native_parts` (raw `gtypes.Part` objects saved
  from Gemini), those exact parts are replayed verbatim so `thought_signature`
  bytes are never lost or mutated.
  """
  sys_parts: list[str] = []
  contents: list[gtypes.Content] = []
  i = 0
  n = len(messages)
  while i < n:
    m = messages[i]
    role = m.get("role")
    if role == "system":
      if isinstance(m.get("content"), str) and m["content"]:
        sys_parts.append(m["content"])
      i += 1
      continue

    if role == "assistant":
      native_parts = m.get("_native_parts")
      if native_parts:
        contents.append(gtypes.Content(role="model", parts=list(native_parts)))
      else:
        parts: list[gtypes.Part] = []
        if m.get("content"):
          parts.append(gtypes.Part.from_text(text=str(m["content"])))
        for tc in m.get("tool_calls") or []:
          fn = tc.get("function") or {}
          try:
            arg_obj = json.loads(fn.get("arguments") or "{}")
          except ValueError:
            arg_obj = {}
          parts.append(
              gtypes.Part.from_function_call(
                  name=fn.get("name", ""), args=arg_obj
              )
          )
        if parts:
          contents.append(gtypes.Content(role="model", parts=parts))
      i += 1
      continue

    if role == "tool":
      # Group all consecutive tool results into a single user Content turn
      # (strictly matching parallel functionCall -> parallel functionResponse).
      fr_parts: list[gtypes.Part] = []
      while i < n and messages[i].get("role") == "tool":
        tm = messages[i]
        fr_kwargs: dict[str, Any] = {
            "name": tm.get("_tool_name") or tm.get("name") or "tool",
            "response": {"result": str(tm.get("content") or "")},
        }
        cid = tm.get("_native_call_id")
        if cid:
          fr_kwargs["id"] = cid
        fr_parts.append(gtypes.Part.from_function_response(**fr_kwargs))
        i += 1
      contents.append(gtypes.Content(role="user", parts=fr_parts))
      continue

    # role == "user"
    content = m.get("content")
    parts = []
    if isinstance(content, str):
      parts.append(gtypes.Part.from_text(text=content))
    elif isinstance(content, list):
      for blk in content:
        if not isinstance(blk, dict):
          continue
        if blk.get("type") == "text":
          parts.append(gtypes.Part.from_text(text=str(blk.get("text") or "")))
        elif blk.get("type") == "image_url":
          url = (blk.get("image_url") or {}).get("url") or ""
          if url.startswith("data:") and ";base64," in url:
            hdr, b64_s = url.split(";base64,", 1)
            mime = hdr[5:] or "image/png"
            raw = base64.b64decode(b64_s)
            if use_media_resolution:
              res_lvl = _gemini_resolution_enum(blk.get("_resolution", "MEDIUM"))
              parts.append(
                  gtypes.Part(
                      inline_data=gtypes.Blob(mime_type=mime, data=raw),
                      media_resolution=gtypes.PartMediaResolution(level=res_lvl),
                  )
              )
            else:
              parts.append(gtypes.Part.from_bytes(data=raw, mime_type=mime))
    if parts:
      # Merge consecutive user contents (e.g. tool responses + image follow-up)
      # so Gemini always sees alternating user/model roles cleanly.
      if contents and contents[-1].role == "user":
        contents[-1] = gtypes.Content(
            role="user", parts=list(contents[-1].parts or []) + parts
        )
      else:
        contents.append(gtypes.Content(role="user", parts=parts))
    i += 1

  return "\n\n".join(sys_parts), contents


class Reply:
  """Accumulates a streamed completion response and its tool calls."""

  def __init__(self):
    self.text = ""
    self.reasoning = ""
    self.calls: dict[int, dict[str, Any]] = {}
    self.usage: Any = None
    self.finish: str | None = None
    self.extra: dict[str, Any] = {}
    self.native_parts: list[Any] = []
    self._by_index: dict[int, int] = {}
    self._by_id: dict[str, int] = {}
    self._last: int | None = None

  def add_call(self, part: Any) -> None:
    """Adds one streamed OpenAI tool-call delta, preserving extra_content."""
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
          "native_id": None,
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
    if self.native_parts:
      msg["_native_parts"] = _coalesce_native_parts(self.native_parts)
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
  """Evicts oldest image_url blocks ONLY once active images exceed `max_images`."""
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
        "_resolution": img.resolution,
    })
  return {"role": "user", "content": blocks}


class ConversationRunner:
  """Executes a tool-calling agent conversation with streaming & cache hygiene."""

  def __init__(
      self,
      session: taskbridge.Session,
      suite: tools_mod.ToolSuite,
      client: openai.AsyncOpenAI | None = None,
      *,
      model_api: str | None = None,
      model_name: str | None = None,
      effort_cfg: str = "auto",
      max_output_tokens: int = 65536,
      compact_at_tokens: int = 620000,
      max_active_images: int = MAX_ACTIVE_IMAGES,
      use_native_gemini: bool = True,
      read_only: bool = False,
      phase_name: str = "worker",
  ):
    self.session = session
    self.suite = suite
    self.model_api = model_api or os.environ.get("MODEL_API", "")
    self.model = model_name or os.environ.get("MODEL_NAME", "")
    self.read_only = read_only
    self.phase_name = phase_name
    self.output_ceiling = max_output_tokens
    self.max_output = max_output_tokens
    self.compact_threshold = compact_at_tokens
    self.max_active_images = max(2, int(max_active_images))
    self.context_window: int | None = None
    self.token_limit = "max_completion_tokens"
    self.responses = self.model.lower().startswith(RESPONSES_MODELS)
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    self.usage_totals = UsageTotals()
    self.turns = 0
    self._prefix_hash_logged: str | None = None

    # Select native Gemini API transport automatically on Gemini models when
    # GOOGLE_GEMINI_BASE_URL & GEMINI_API_KEY are configured and no mock
    # OpenAI client was injected.
    gemini_url = os.environ.get("GOOGLE_GEMINI_BASE_URL", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    self.use_native_gemini = (
        bool(use_native_gemini)
        and client is None
        and bool(gemini_url)
        and bool(gemini_key)
        and "gemini" in self.model.lower()
    )
    self.native_client: genai.Client | None = None
    self.native_thinking_level: str | None = None
    self.native_media_resolution = True
    if self.use_native_gemini:
      self.native_client = genai.Client(
          api_key=gemini_key,
          http_options=gtypes.HttpOptions(
              base_url=gemini_url.rstrip("/"),
              timeout=1_200_000,  # 20 min read timeout for long XHIGH thoughts
          ),
      )
      self.native_thinking_level = resolve_native_thinking_level(
          self.model_api, self.model, effort_cfg
      )

    self._owns_client = client is None
    self.client = client or openai.AsyncOpenAI(
        base_url=os.environ.get("MODEL_BASE_URL"),
        api_key=os.environ.get("MODEL_API_KEY") or "none",
        max_retries=0,
        timeout=1200,
    )
    self.cache_mark = "claude" in self.model.lower()
    self.effort = resolve_effort(self.model_api, self.model, effort_cfg)

  async def close(self) -> None:
    """Closes owned async HTTP clients to prevent socket leaks across tasks."""
    if self.native_client is not None:
      try:
        await self.native_client.aio.aclose()
      except Exception:  # pylint: disable=broad-exception-caught
        pass
    if self._owns_client and hasattr(self.client, "close"):
      try:
        await self.client.close()
      except Exception:  # pylint: disable=broad-exception-caught
        pass

  def active_tools(self) -> list[dict[str, Any]]:
    return self.suite.schemas(read_only=self.read_only)

  def _prefix_fingerprint(self, tools_payload: list[dict[str, Any]]) -> str:
    sys_txt = ""
    if self.messages and self.messages[0].get("role") == "system":
      sys_txt = str(self.messages[0].get("content") or "")
    blob = (
        f"lvl={self.native_thinking_level or self.effort}|"
        f"{sys_txt[:4096]}|"
        f"{json.dumps(tools_payload, sort_keys=True)[:4096]}"
    )
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()[:12]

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
        reply = await self.complete(
            reserve=reserve_sec, head=head if update_final else None
        )
      except OutOfTime:
        return await self.wrap_up(
            "Time is almost up and the model stopped answering.", reserve_sec
        )
      except CutOff:
        return await self.wrap_up("Time is almost up for this phase.", reserve_sec)

      arguments = [parse_arguments(c) for c in reply.calls.values()]
      if reply.text or reply.calls or reply.native_parts:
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
                " final summary."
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
            "_tool_name": call["name"],
            "_native_call_id": call.get("native_id"),
            "content": result,
        })

      left = self.session.time_left()
      if left is not None:
        rem_sec = max(0.0, left - reserve_sec)
        rem_min = int(rem_sec // 60)
        urgent = (
            " | URGENT: phase deadline imminent — write, recalculate, and"
            " audit ALL required deliverables on disk NOW!"
            if rem_sec <= 180.0 and not self.read_only
            else ""
        )
        self.messages[-1]["content"] += (
            f"\n[STATE: turn={self.turns} | phase={self.phase_name} |"
            f" time_left={rem_min}m{urgent}]"
        )

      pending_imgs = self.suite.drain_images()
      if pending_imgs and self.suite.vision_supported:
        self.messages.append(make_image_message(pending_imgs))
        evicted = evict_excess_images(self.messages, self.max_active_images)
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
    except (
        CutOff,
        openai.OpenAIError,
        genai_errors.APIError,
        OutOfTime,
        *_TRANSIENT_TRANSPORT_ERRORS,
    ):
      text = ""
    return text or self.session.final_message

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float = 0.0,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with resilient 429/503 retries & 400 self-heal."""
    waits = iter(RETRY_WAITS)
    while True:
      try:
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except genai_errors.ClientError as exc:
        code = getattr(exc, "code", None) or 400
        if code == 400 and await self.remedy(str(exc), reserve):
          continue
        if code not in (408, 409, 429):
          raise
        failure: BaseException = exc
      except genai_errors.ServerError as exc:
        failure = exc
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc), reserve):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure = exc
      except StreamBadRequest as exc:
        if await self.remedy(str(exc), reserve):
          continue
        raise
      except (
          openai.APIError,
          genai_errors.APIError,
          StreamCut,
          *_TRANSIENT_TRANSPORT_ERRORS,
      ) as exc:
        failure = exc

      base_wait = next(waits, None)
      err_str = str(failure)
      if re.search(r"requests per day|PerDay|retry in \d+h", err_str, re.I):
        await self.session.log(
            f"{self.phase_name}: daily quota exhausted ({err_str[:220]});"
            " stopping retries"
        )
        raise failure
      if base_wait is None:
        raise failure
      hint_m = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, re.I)
      if hint_m:
        suggested = min(180.0, float(hint_m.group(1)) + 1.5)
        wait = max(base_wait, suggested) + random.uniform(0.0, 2.0)
      else:
        wait = base_wait + random.uniform(0.0, min(4.0, base_wait * 0.15))
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"{self.phase_name}: model failed ({str(failure)[:250]}); no time"
            f" to wait {wait:.0f}s"
        )
        raise OutOfTime(str(failure)[:250]) from failure
      await self.session.log(
          f"{self.phase_name}: model failed ({str(failure)[:250]}); retrying"
          f" in {wait:.1f}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str, reserve: float) -> bool:
    """Self-heals common HTTP 400 errors so the run never crashes on 400."""
    if self.use_native_gemini and self.native_media_resolution and "media_resolution" in error.lower():
      self.native_media_resolution = False
      await self.session.log(
          f"{self.phase_name}: endpoint rejected part media_resolution; retrying without it"
      )
      return True
    if VISION_UNSUPPORTED.search(error):
      if strip_all_images(self.messages):
        self.suite.vision_supported = False
        await self.session.log(
            f"{self.phase_name}: endpoint rejected image input; falling back to"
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
    if self.use_native_gemini or self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    if (
        self.use_native_gemini
        or self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    if not re.search(r"reasoning[._]effort|thinking", error, re.I):
      return False
    if self.use_native_gemini and self.native_thinking_level is not None:
      self.native_thinking_level = None
      return True
    if self.effort:
      self.effort = {}
      return True
    return False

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
            len(
                json.dumps(
                    {
                        k: v
                        for k, v in m.items()
                        if k not in ("output_items", "_native_parts")
                    },
                    default=str,
                )
            )
            for m in self.messages
        )
        // 4
    )

  async def _stream_native_gemini(
      self,
      reply: Reply,
      messages: list[dict[str, Any]],
      tools_payload: list[dict[str, Any]],
      tool_choice: str,
  ) -> None:
    """Streams one turn via native `google-genai` preserving thought signatures."""
    assert self.native_client is not None
    sys_instruction, contents = messages_to_gemini_contents(
        messages, use_media_resolution=self.native_media_resolution
    )
    cfg_kwargs: dict[str, Any] = {
        "max_output_tokens": self.max_output,
    }
    if sys_instruction:
      cfg_kwargs["system_instruction"] = sys_instruction
    if tools_payload and tool_choice != "none":
      cfg_kwargs["tools"] = openai_tools_to_gemini(tools_payload)
    elif tools_payload and tool_choice == "none":
      cfg_kwargs["tools"] = openai_tools_to_gemini(tools_payload)
      cfg_kwargs["tool_config"] = gtypes.ToolConfig(
          function_calling_config=gtypes.FunctionCallingConfig(mode="NONE")
      )
    if self.native_thinking_level is not None:
      cfg_kwargs["thinking_config"] = gtypes.ThinkingConfig(
          thinking_level=self.native_thinking_level
      )
    cfg = gtypes.GenerateContentConfig(**cfg_kwargs)
    try:
      stream = await asyncio.wait_for(
          self.native_client.aio.models.generate_content_stream(
              model=self.model,
              contents=contents,
              config=cfg,
          ),
          timeout=240.0,
      )
    except asyncio.TimeoutError as exc:
      raise StreamCut("native Gemini stream open timed out (>240s)") from exc
    usage_meta = None
    ait = stream.__aiter__()
    while True:
      try:
        chunk = await asyncio.wait_for(ait.__anext__(), timeout=240.0)
      except StopAsyncIteration:
        break
      except asyncio.TimeoutError as exc:
        raise StreamCut("native Gemini stream stalled (>240s idle)") from exc
      if chunk.usage_metadata:
        usage_meta = chunk.usage_metadata
      if not chunk.candidates:
        continue
      cand = chunk.candidates[0]
      if cand.finish_reason is not None:
        fr = str(cand.finish_reason).upper()
        if "MAX_TOKENS" in fr:
          reply.finish = "length"
        elif "SAFETY" in fr or "RECITATION" in fr:
          reply.finish = "content_filter"
        else:
          reply.finish = "stop"
      if cand.content and cand.content.parts:
        for p in cand.content.parts:
          reply.native_parts.append(p)
          if p.function_call is not None:
            fc = p.function_call
            idx = len(reply.calls)
            cid = fc.id or f"call_{idx}_{len(messages)}"
            reply.calls[idx] = {
                "id": cid,
                "native_id": fc.id,
                "name": fc.name or "",
                "arguments": json.dumps(fc.args or {}, ensure_ascii=False),
                "extra": {},
                "function_extra": {},
            }
          elif p.text:
            if p.thought:
              reply.reasoning += p.text
            else:
              reply.text += p.text
    if reply.calls and reply.finish == "stop":
      reply.finish = "tool_calls"
    if usage_meta is not None:
      inp = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
      cached = int(getattr(usage_meta, "cached_content_token_count", 0) or 0)
      cand_out = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
      think_out = int(getattr(usage_meta, "thoughts_token_count", 0) or 0)
      reply.usage = types.SimpleNamespace(
          prompt_tokens=inp,
          completion_tokens=cand_out + think_out,
          prompt_tokens_details=types.SimpleNamespace(cached_tokens=cached),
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

    fp = self._prefix_fingerprint(tools_payload)
    if self._prefix_hash_logged != fp:
      await self.session.log(
          f"{self.phase_name}: transport={'native-gemini' if self.use_native_gemini else 'openai'}"
          f" prefix_sha256={fp} tools={len(tools_payload)}"
      )
      self._prefix_hash_logged = fp

    async def read() -> None:
      if self.use_native_gemini:
        await self._stream_native_gemini(reply, messages, tools_payload, tool_choice)
        return
      if self.responses:
        await self.respond(reply, messages, tools_payload, tool_choice)
        return
      # Strip private keys before sending to OpenAI-compatible servers
      clean_msgs = [
          {k: v for k, v in m.items() if not k.startswith("_")}
          for m in messages
      ]
      for m in clean_msgs:
        if isinstance(m.get("content"), list):
          m["content"] = [
              {k: v for k, v in blk.items() if not k.startswith("_")}
              if isinstance(blk, dict)
              else blk
              for blk in m["content"]
          ]
      kwargs: dict[str, Any] = {
          "model": self.model,
          "messages": marked(clean_msgs, self.cache_mark),
          "stream": True,
          "stream_options": {"include_usage": True},
          **self.effort,
          self.token_limit: self.max_output,
      }
      if tools_payload:
        kwargs["tools"] = tools_payload
        kwargs["tool_choice"] = tool_choice
      try:
        stream = await asyncio.wait_for(
            self.client.chat.completions.create(**kwargs), timeout=240.0
        )
      except asyncio.TimeoutError as exc:
        raise StreamCut("OpenAI stream open timed out (>240s)") from exc
      ait = stream.__aiter__()
      while True:
        try:
          chunk = await asyncio.wait_for(ait.__anext__(), timeout=240.0)
        except StopAsyncIteration:
          break
        except asyncio.TimeoutError as exc:
          raise StreamCut("OpenAI stream stalled (>240s idle)") from exc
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
                "native_id": None,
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
    """Milestone compaction strictly at completed turn boundaries."""
    evict_excess_images(self.messages, 4)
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
      if isinstance(m.get("content"), str) and len(m["content"]) > 800 and id(m) not in unread:
        size -= (len(m["content"]) - 500) // 4
        m["content"] = (
            m["content"][:500]
            + "\n[... trimmed during milestone compaction; re-read if needed ...]"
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
    except (openai.APIError, genai_errors.APIError, StreamCut, asyncio.TimeoutError) as exc:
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
