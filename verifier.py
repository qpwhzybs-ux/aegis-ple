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

"""Phase 4 physically blinded fresh-context Adversarial PE Reviewer."""

from __future__ import annotations

import re

import llm
import openai
import prompts
import taskbridge
import tools as tools_mod

PASS_RE = re.compile(r"^[\s*_`\"'.-]*PASS[\s*_`\"'.!-]*$", re.IGNORECASE)
BLOCKER_RE = re.compile(r"\[BLOCKER\]", re.IGNORECASE)
MAX_VERIFY_TURNS = 16


def is_pass(verdict: str) -> bool:
  """Returns True when the reviewer explicitly passed or returned empty."""
  cleaned = (verdict or "").strip()
  return not cleaned or bool(PASS_RE.fullmatch(cleaned))


def has_blocker(verdict: str) -> bool:
  """Returns True when the reviewer flagged at least one `[BLOCKER]` defect."""
  return bool(BLOCKER_RE.search(verdict or ""))


async def run_verification(
    session: taskbridge.Session,
    suite: tools_mod.ToolSuite,
    *,
    worker_summary: str,
    recon_summary: str,
    mcp_directory: str = "",
    disk_manifest: str = "",
    contract_status: str = "",
    blind: bool = True,
    round_num: int,
    reserve_sec: float,
    client: openai.AsyncOpenAI | None = None,
    effort_cfg: str = "auto",
    max_output_tokens: int = 65536,
    compact_at_tokens: int = 620000,
    max_active_images: int = 18,
    use_native_gemini: bool = True,
) -> tuple[bool, str, llm.UsageTotals]:
  """Runs a clean-context read-only review of deliverables on disk.

  When `blind=True` (default), `worker_summary` is physically withheld so the
  reviewing PE cannot be anchored by worker rationalizations.
  """
  runner = llm.ConversationRunner(
      session,
      suite,
      client=client,
      effort_cfg=effort_cfg,
      max_output_tokens=max_output_tokens,
      compact_at_tokens=compact_at_tokens,
      max_active_images=max_active_images,
      use_native_gemini=use_native_gemini,
      read_only=True,
      phase_name=f"verifier-{round_num}",
  )
  parts = [
      f"Working directory: `{session.workdir}` (Audit Round {round_num}).",
      f"## Original Engineering Task\n{session.instruction}",
  ]
  if mcp_directory:
    parts.append(mcp_directory)
  if recon_summary:
    parts.append(recon_summary)
  if disk_manifest:
    parts.append(disk_manifest)
  if contract_status:
    parts.append(contract_status)
  if not blind and worker_summary:
    parts.append(
        f"## Lead Engineer's Summary (unblinded mode — verify independently)\n"
        f"{worker_summary}"
    )
  parts.append(
      "Begin your independent, refute-by-default read-only audit now (you have"
      f" {MAX_VERIFY_TURNS} turns — batch file reads into 1–2 scripts!)."
      " (1) Run `audit_deliverable` on every deliverable (`parity_paths` across"
      " companions, `render_ifc=true` for `.ifc`). (2) If the project has"
      " engineering plan/detail PDFs or PNGs, visually inspect governing sheets"
      " with `render_pdf`/`view_image` — NEVER sign off `PASS` from raw text"
      " dumps alone! (3) Independently verify template unit scaling (`*_pct`),"
      " that every addendum/survey/wage correction was applied inside formulas,"
      " all hard physical/geometric/clearance gates (`G = 1`), and multi-zone"
      " cost optimization (`O'`). Reply `PASS` only if everything holds;"
      " otherwise list concrete `[BLOCKER]` / `[MAJOR]` defects."
  )
  runner.messages = [
      {"role": "system", "content": prompts.VERIFIER_SYSTEM},
      {"role": "user", "content": "\n\n".join(parts)},
  ]
  try:
    verdict = await runner.run_loop(
        reserve_sec=reserve_sec,
        max_turns=MAX_VERIFY_TURNS,
        update_final=False,
    )
  finally:
    await runner.close()
  passed = is_pass(verdict)
  await session.log(
      f"verifier-{round_num}: passed={passed} blind={blind}"
      f" ({runner.usage_totals.summary()}) | preview={verdict[:300]!r}"
  )
  return passed, verdict, runner.usage_totals
