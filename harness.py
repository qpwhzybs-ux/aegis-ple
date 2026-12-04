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

"""Aegis-PLE multi-phase physical-engineering agent harness orchestrator."""

from __future__ import annotations

import dataclasses
import os
import sys

import llm
import openai
import prompts
import recon
import taskbridge
import tools as tools_mod
import verifier

FINISH_MARGIN_SEC = 180.0
MIN_VERIFY_WORK_SEC = 150.0


def _env_bool(name: str, default: bool) -> bool:
  raw = os.environ.get(name)
  if raw is None:
    return default
  return raw.strip().lower() not in ("0", "false", "no", "off", "")


@dataclasses.dataclass(frozen=True)
class Config:
  """Runtime harness configuration loaded from `submission.yaml` env."""

  enable_recon: bool = True
  enable_vision: bool = True
  enable_audit: bool = True
  enable_verifier: bool = True
  max_verify_rounds: int = 2
  verify_share: float = 0.22
  compact_at_tokens: int = 220000
  max_output_tokens: int = 32000
  reasoning_effort: str = "auto"
  verify_effort: str = "auto"

  @classmethod
  def from_env(cls) -> Config:
    return cls(
        enable_recon=_env_bool("AEGIS_ENABLE_RECON", True),
        enable_vision=_env_bool("AEGIS_ENABLE_VISION", True),
        enable_audit=_env_bool("AEGIS_ENABLE_AUDIT", True),
        enable_verifier=_env_bool("AEGIS_ENABLE_VERIFIER", True),
        max_verify_rounds=max(
            0, int(os.environ.get("AEGIS_MAX_VERIFY_ROUNDS", "2"))
        ),
        verify_share=max(
            0.05, min(0.45, float(os.environ.get("AEGIS_VERIFY_SHARE", "0.22")))
        ),
        compact_at_tokens=max(
            16000, int(os.environ.get("AEGIS_COMPACT_AT_TOKENS", "220000"))
        ),
        max_output_tokens=max(
            1024, int(os.environ.get("AEGIS_MAX_OUTPUT_TOKENS", "32000"))
        ),
        reasoning_effort=os.environ.get("AEGIS_REASONING_EFFORT", "auto"),
        verify_effort=os.environ.get("AEGIS_VERIFY_EFFORT", "auto"),
    )


class AegisHarness:
  """Orchestrates Phase 0 recon, Lead Engineer execution, and QA sign-off."""

  def __init__(
      self,
      session: taskbridge.Session,
      config: Config | None = None,
      client: openai.AsyncOpenAI | None = None,
  ):
    self.session = session
    self.config = config or Config.from_env()
    self.client = client
    left = session.time_left()
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0.0) * 0.20)
    )
    self.suite = tools_mod.ToolSuite(
        session,
        enable_vision=self.config.enable_vision,
        enable_audit=self.config.enable_audit,
        finish_margin_sec=self.finish_margin,
    )

  def _build_system_prompt(self, mcp_info: str, minutes_label: str) -> str:
    vision_note = prompts.VISION_NOTE if self.config.enable_vision else ""
    audit_note = prompts.AUDIT_NOTE if self.config.enable_audit else ""
    if mcp_info == "direct":
      mcp_note = prompts.MCP_DIRECT_NOTE
    elif mcp_info:
      mcp_note = prompts.MCP_CATALOG_NOTE.format(catalog=mcp_info)
    else:
      mcp_note = ""
    return prompts.LEAD_ENGINEER_SYSTEM.format(
        workdir=self.session.workdir,
        vision_note=vision_note,
        audit_note=audit_note,
        mcp_note=mcp_note,
        minutes=minutes_label,
    )

  async def run(self) -> str:
    """Runs all harness phases and returns the final executive summary."""
    total_time = self.session.time_left()
    minutes_label = "unlimited" if total_time is None else str(int(total_time // 60))

    # Phase 0: MCP connection + zero-token deterministic workspace recon.
    mcp_info = await self.suite.connect_mcp()
    recon_report = await recon.run_recon(
        self.session, enabled=self.config.enable_recon
    )

    # Phase 1–3: Lead Engineer loop (warm prompt cache across build & fix).
    worker = llm.ConversationRunner(
        self.session,
        self.suite,
        client=self.client,
        effort_cfg=self.config.reasoning_effort,
        max_output_tokens=self.config.max_output_tokens,
        compact_at_tokens=self.config.compact_at_tokens,
        read_only=False,
        phase_name="lead-engineer",
    )
    user_turn = self.session.instruction
    if recon_report.summary:
      user_turn = f"{self.session.instruction}\n\n{recon_report.summary}"
    worker.messages = [
        {
            "role": "system",
            "content": self._build_system_prompt(mcp_info, minutes_label),
        },
        {"role": "user", "content": user_turn},
    ]

    # Hold back verify_share of time on substantial tasks so QA sign-off runs.
    should_verify = (
        self.config.enable_verifier
        and self.config.max_verify_rounds > 0
        and not recon_report.is_trivial
    )
    worker_reserve = (
        max(self.finish_margin, total_time * self.config.verify_share)
        if should_verify and total_time is not None and total_time >= 900
        else self.finish_margin
    )

    summary = await worker.run_loop(reserve_sec=worker_reserve, update_final=True)
    await self.session.log(
        f"lead-engineer: initial pass complete ({worker.usage_totals.summary()})"
    )

    # Skip verification if the task was trivial (e.g., smoke/MCP check) or
    # there is not enough remaining time to run a meaningful review + fix.
    if not should_verify or (recon_report.file_count == 0 and worker.turns <= 3):
      return summary or self.session.final_message

    # Phase 4: Independent fresh-context Licensed-Reviewer Verifier + Fix loop.
    for round_num in range(1, self.config.max_verify_rounds + 1):
      left = self.session.time_left()
      if left is not None and left < self.finish_margin + MIN_VERIFY_WORK_SEC:
        await self.session.log(
            f"verifier-{round_num}: skipped ({left:.0f}s left)"
        )
        break
      verify_reserve = (
          max(self.finish_margin, left * 0.50)
          if left is not None
          else self.finish_margin
      )
      passed, verdict, _ = await verifier.run_verification(
          self.session,
          self.suite,
          worker_summary=summary,
          recon_summary=recon_report.summary,
          round_num=round_num,
          reserve_sec=verify_reserve,
          client=self.client,
          effort_cfg=self.config.verify_effort,
          max_output_tokens=self.config.max_output_tokens,
          compact_at_tokens=self.config.compact_at_tokens,
      )
      if passed:
        await self.session.log(f"verifier-{round_num}: PASS — signing off")
        break

      left = self.session.time_left()
      if left is not None and left < self.finish_margin + 90.0:
        await self.session.log(
            f"fix-{round_num}: skipped ({left:.0f}s left after review)"
        )
        break

      # Route concrete findings back into the warm Lead Engineer conversation
      # (reusing cached conversation prefix!).
      worker.phase_name = f"fix-{round_num}"
      worker.messages.append({
          "role": "user",
          "content": (
              f"An independent reviewing engineer audited your deliverables on"
              f" disk (Round {round_num}) and flagged the following concrete"
              f" issues:\n\n{verdict}\n\n"
              "Fix EVERY `[BLOCKER]` and `[MAJOR]` issue, re-run your"
              " verification script and `audit_deliverable` on modified files,"
              " and then reply with your updated concise final summary."
          ),
      })
      fix_reserve = (
          max(self.finish_margin, left * 0.25)
          if (
              left is not None
              and round_num < self.config.max_verify_rounds
              and left >= 600
          )
          else self.finish_margin
      )
      updated = await worker.run_loop(reserve_sec=fix_reserve, update_final=True)
      if updated:
        summary = updated
      await self.session.log(
          f"fix-{round_num}: complete ({worker.usage_totals.summary()})"
      )

    return summary or self.session.final_message


async def solve(session: taskbridge.Session) -> str:
  """Entrypoint called by `taskbridge.run` for each task WebSocket session."""
  print(
      f"aegis-ple: workdir={session.workdir}"
      f" model={os.environ.get('MODEL_NAME', '')}"
      f" mcp={len(session.mcp_servers)}",
      file=sys.stderr,
      flush=True,
  )
  return await AegisHarness(session).run()
