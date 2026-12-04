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

"""Phase 4 independent fresh-context Licensed-Reviewer Verifier."""

from __future__ import annotations

import re

import llm
import openai
import prompts
import taskbridge
import tools as tools_mod

PASS_RE = re.compile(r"^[\s*_`\"'.-]*PASS[\s*_`\"'.!-]*$", re.IGNORECASE)
MAX_VERIFY_TURNS = 24


def is_pass(verdict: str) -> bool:
  """Returns True when the verifier explicitly passed or returned empty."""
  cleaned = (verdict or "").strip()
  return not cleaned or bool(PASS_RE.fullmatch(cleaned))


async def run_verification(
    session: taskbridge.Session,
    suite: tools_mod.ToolSuite,
    *,
    worker_summary: str,
    recon_summary: str,
    round_num: int,
    reserve_sec: float,
    client: openai.AsyncOpenAI | None = None,
    effort_cfg: str = "auto",
    max_output_tokens: int = 32000,
    compact_at_tokens: int = 220000,
) -> tuple[bool, str, llm.UsageTotals]:
  """Runs a clean-context read-only review of the engineer's deliverables.

  Args:
    session: Active task session.
    suite: Shared `ToolSuite` (dispatched in `read_only=True` mode).
    worker_summary: Lead Engineer's summary of what it produced.
    recon_summary: Phase 0 recon report, if available.
    round_num: 1-based verification round number.
    reserve_sec: Seconds to hold back before task deadline.
    client: Optional shared AsyncOpenAI client (for testing).
    effort_cfg: Reasoning effort configuration string.
    max_output_tokens: Output token ceiling.
    compact_at_tokens: Compaction trigger threshold.

  Returns:
    Tuple of `(passed, verdict_text, usage_totals)`.
  """
  runner = llm.ConversationRunner(
      session,
      suite,
      client=client,
      effort_cfg=effort_cfg,
      max_output_tokens=max_output_tokens,
      compact_at_tokens=compact_at_tokens,
      read_only=True,
      phase_name=f"verifier-{round_num}",
  )
  parts = [
      f"## Original Engineering Task\n{session.instruction}",
  ]
  if recon_summary:
    parts.append(recon_summary)
  parts.append(
      f"## Lead Engineer's Summary (Round {round_num} — verify independently on"
      f" disk)\n{worker_summary or '(empty summary)'}"
  )
  parts.append(
      "Begin your independent read-only audit now. Check every deliverable path"
      " with `audit_deliverable`, verify governing revisions, recompute key"
      " numbers & hard constraints (`G = 1`), and inspect visual drawings or"
      " MCP state as applicable. Reply `PASS` if everything holds, otherwise"
      " list concrete `[BLOCKER]` / `[MAJOR]` defects."
  )
  runner.messages = [
      {
          "role": "system",
          "content": prompts.VERIFIER_SYSTEM.format(workdir=session.workdir),
      },
      {"role": "user", "content": "\n\n".join(parts)},
  ]
  verdict = await runner.run_loop(
      reserve_sec=reserve_sec,
      max_turns=MAX_VERIFY_TURNS,
      update_final=False,
  )
  passed = is_pass(verdict)
  await session.log(
      f"verifier-{round_num}: passed={passed} ({runner.usage_totals.summary()})"
      f" | preview={verdict[:300]!r}"
  )
  return passed, verdict, runner.usage_totals
