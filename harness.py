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

"""Aegis-PLE v2 multi-phase physical-engineering agent harness orchestrator."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shlex
import sys
import time
from typing import Any

import llm
import openai
import prompts
import recon
import taskbridge
import tools as tools_mod
import verifier

FINISH_MARGIN_SEC = 180.0
MIN_VERIFY_WORK_SEC = 150.0
MIN_RETRY_TIME_SEC = 5400.0  # 90 minutes required to authorize selective rescue
CONTRACT_SCRIPT_PATH = "/tmp/.ple_harness/verify_task_contract.py"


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
  enable_serve_tools: bool = True
  enable_verifier: bool = True
  blind_verifier: bool = True
  enable_selective_retry: bool = True
  use_native_gemini: bool = True
  max_verify_rounds: int = 2
  verify_share: float = 0.22
  compact_at_tokens: int = 620000
  max_output_tokens: int = 65536
  max_active_images: int = 120
  reasoning_effort: str = "auto"
  verify_effort: str = "auto"

  @classmethod
  def from_env(cls) -> Config:
    return cls(
        enable_recon=_env_bool("AEGIS_ENABLE_RECON", True),
        enable_vision=_env_bool("AEGIS_ENABLE_VISION", True),
        enable_audit=_env_bool("AEGIS_ENABLE_AUDIT", True),
        enable_serve_tools=_env_bool("AEGIS_ENABLE_SERVE_TOOLS", True),
        enable_verifier=_env_bool("AEGIS_ENABLE_VERIFIER", True),
        blind_verifier=_env_bool("AEGIS_BLIND_VERIFIER", True),
        enable_selective_retry=_env_bool("AEGIS_SELECTIVE_RETRY", True),
        use_native_gemini=_env_bool("AEGIS_USE_NATIVE_GEMINI", True),
        max_verify_rounds=max(
            0, int(os.environ.get("AEGIS_MAX_VERIFY_ROUNDS", "2"))
        ),
        verify_share=max(
            0.05, min(0.45, float(os.environ.get("AEGIS_VERIFY_SHARE", "0.22")))
        ),
        compact_at_tokens=max(
            16000, int(os.environ.get("AEGIS_COMPACT_AT_TOKENS", "620000"))
        ),
        max_output_tokens=max(
            1024, int(os.environ.get("AEGIS_MAX_OUTPUT_TOKENS", "65536"))
        ),
        max_active_images=max(
            2, int(os.environ.get("AEGIS_MAX_ACTIVE_IMAGES", "120"))
        ),
        reasoning_effort=os.environ.get("AEGIS_REASONING_EFFORT", "auto"),
        verify_effort=os.environ.get("AEGIS_VERIFY_EFFORT", "auto"),
    )


class AegisHarness:
  """Orchestrates Phase 0 recon, Lead Engineer execution, blinded QA, & rescue."""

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
        else min(FINISH_MARGIN_SEC, max(left, 0.0) * 0.12)
    )
    self.suite = tools_mod.ToolSuite(
        session,
        enable_vision=self.config.enable_vision,
        enable_audit=self.config.enable_audit,
        enable_serve_tools=self.config.enable_serve_tools,
        finish_margin_sec=self.finish_margin,
    )
    self._contract_sha256: str | None = None
    self._start_epoch = time.time()

  def _build_initial_user_turn(
      self, mcp_directory: str, recon_summary: str, minutes_label: str
  ) -> str:
    """Packs all per-task context into Turn 1 user message (keeps system frozen)."""
    blocks = [
        f"Working directory: `{self.session.workdir}` | Time limit:"
        f" ~{minutes_label} minutes.",
        self.session.instruction,
    ]
    if mcp_directory:
      blocks.append(mcp_directory)
    if recon_summary:
      blocks.append(recon_summary)
    return "\n\n".join(blocks)

  async def _snapshot_disk_and_contract(self) -> tuple[str, str, bool]:
    """Lists recently written deliverables and runs hash-checked contract script.

    Returns:
      Tuple of `(disk_manifest_md, contract_status_md, contract_failed)`.
    """
    probe = r"""
import hashlib, json, os, subprocess, sys
workdir, start_ts, cpath = sys.argv[1], float(sys.argv[2]), sys.argv[3]
roots = []
for cand in (workdir, "/app", "/filesystem"):
    if cand and os.path.isdir(cand):
        real = os.path.realpath(cand)
        if real not in {os.path.realpath(r) for r in roots}:
            roots.append(cand)
modified = []
for root in roots:
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in (".git", "__pycache__", "node_modules", ".venv") and not d.startswith(".ple_")]
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if st.st_mtime >= start_ts - 5.0:
                modified.append([fp, st.st_size, os.path.islink(fp)])
out = {"modified": modified[:80], "contract_exists": False}
if os.path.isfile(cpath):
    data = open(cpath, "rb").read()
    out["contract_exists"] = True
    out["contract_sha256"] = hashlib.sha256(data).hexdigest()
    try:
        p = subprocess.run([sys.executable, cpath], cwd=workdir, capture_output=True, text=True, timeout=60, check=False)
        out["contract_rc"] = p.returncode
        out["contract_out"] = (p.stdout + "\n" + p.stderr).strip()[:3000]
    except subprocess.TimeoutExpired:
        out["contract_rc"] = 124
        out["contract_out"] = "verify_task_contract.py timed out after 60s"
print(json.dumps(out))
"""
    try:
      cmd = (
          f"python3 -c {shlex.quote(probe)}"
          f" {shlex.quote(self.session.workdir)}"
          f" {shlex.quote(str(self._start_epoch))}"
          f" {shlex.quote(CONTRACT_SCRIPT_PATH)}"
      )
      res = await self.session.exec(cmd, timeout_sec=75)
      if res.get("exit_code") != 0:
        return "", "", False
      info: dict[str, Any] = json.loads((res.get("output") or "").strip())
    except Exception:  # pylint: disable=broad-exception-caught
      return "", "", False

    modified = info.get("modified") or []
    disk_lines = []
    deliverable_rows = []
    script_rows = []
    for fp, sz, is_link in modified[:50]:
      tag = " [SYMLINK!]" if is_link else ""
      row = f"- `{fp}` ({sz:,} bytes){tag}"
      if fp.lower().endswith((".py", ".sh", ".pyc")) and "/output/" not in fp:
        script_rows.append(row)
      else:
        deliverable_rows.append(row)
    if deliverable_rows:
      disk_lines.append("## Deliverables / Files Created or Modified On Disk")
      disk_lines.extend(deliverable_rows)
    if script_rows:
      disk_lines.append(
          "\n## Newly Created Scripts in Workspace (DO NOT import/trust as"
          " ground truth; flag stray non-deliverable scripts as hygiene"
          " defects)"
      )
      disk_lines.extend(script_rows)
    disk_md = "\n".join(disk_lines)

    contract_failed = False
    contract_lines = []
    if info.get("contract_exists"):
      sha = str(info.get("contract_sha256") or "")
      rc = int(info.get("contract_rc") or 0)
      cout = str(info.get("contract_out") or "")
      tamper = ""
      if self._contract_sha256 is None:
        self._contract_sha256 = sha
      elif sha != self._contract_sha256:
        tamper = (
            " [ALERT: verify_task_contract.py SHA-256 CHANGED since initial"
            " pass — audit the script to ensure no hard assertions were"
            " weakened!]"
        )
        self._contract_sha256 = sha
      contract_failed = rc != 0
      contract_lines.append(
          f"## Executable Contract Check (`{CONTRACT_SCRIPT_PATH}`){tamper}"
      )
      contract_lines.append(f"- Exit code: `{rc}` (sha256=`{sha[:12]}`)")
      if cout:
        contract_lines.append(f"```\n{cout[:2000]}\n```")
    return disk_md, "\n".join(contract_lines), contract_failed

  def _make_worker(self, phase_name: str, effort_cfg: str) -> llm.ConversationRunner:
    return llm.ConversationRunner(
        self.session,
        self.suite,
        client=self.client,
        effort_cfg=effort_cfg,
        max_output_tokens=self.config.max_output_tokens,
        compact_at_tokens=self.config.compact_at_tokens,
        max_active_images=self.config.max_active_images,
        use_native_gemini=self.config.use_native_gemini,
        read_only=False,
        phase_name=phase_name,
    )

  async def run(self) -> str:
    """Runs all harness phases and returns the final executive summary."""
    try:
      return await self._run_inner()
    except taskbridge.Cancelled:
      await self.session.log("aegis-ple: cancelled; returning best final_message")
      return self.session.final_message or (
          "Task cancelled before final wrap-up; partial deliverables saved on disk."
      )

  async def _run_inner(self) -> str:
    total_time = self.session.time_left()
    minutes_label = "unlimited" if total_time is None else str(int(total_time // 60))

    # Phase 0: Progressive MCP indexing + zero-token workspace recon.
    mcp_directory = await self.suite.connect_mcp()
    recon_report = await recon.run_recon(
        self.session, enabled=self.config.enable_recon
    )

    # Phase 1–3: Lead Engineer loop (frozen static system prompt + warm cache).
    worker = self._make_worker("lead-engineer", self.config.reasoning_effort)
    user_turn = self._build_initial_user_turn(
        mcp_directory, recon_report.summary, minutes_label
    )
    worker.messages = [
        {"role": "system", "content": prompts.LEAD_ENGINEER_SYSTEM},
        {"role": "user", "content": user_turn},
    ]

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

    last_verdict = ""
    last_passed = False
    last_contract_failed = False
    try:
      summary = await worker.run_loop(
          reserve_sec=worker_reserve, update_final=True
      )
      await self.session.log(
          f"lead-engineer: initial pass complete ({worker.usage_totals.summary()})"
      )

      if not should_verify or (recon_report.file_count == 0 and worker.turns <= 3):
        return summary or self.session.final_message

      # Phase 4: Physically Blinded Adversarial PE Reviewer + Warm-Cache Repair Loop.
      for round_num in range(1, self.config.max_verify_rounds + 1):
        left = self.session.time_left()
        if left is not None and left < self.finish_margin + MIN_VERIFY_WORK_SEC:
          await self.session.log(
              f"verifier-{round_num}: skipped ({left:.0f}s left)"
          )
          break
        disk_md, contract_md, last_contract_failed = (
            await self._snapshot_disk_and_contract()
        )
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
            mcp_directory=mcp_directory,
            disk_manifest=disk_md,
            contract_status=contract_md,
            blind=self.config.blind_verifier,
            round_num=round_num,
            reserve_sec=verify_reserve,
            client=self.client,
            effort_cfg=self.config.verify_effort,
            max_output_tokens=self.config.max_output_tokens,
            compact_at_tokens=self.config.compact_at_tokens,
            max_active_images=self.config.max_active_images,
            use_native_gemini=self.config.use_native_gemini,
        )
        last_passed = passed and not last_contract_failed
        last_verdict = verdict
        if last_passed:
          await self.session.log(f"verifier-{round_num}: PASS — signing off")
          break

        left = self.session.time_left()
        if left is not None and left < self.finish_margin + 45.0:
          await self.session.log(
              f"fix-{round_num}: skipped ({left:.0f}s left after review)"
          )
          break

        # Route defect ledger back into the warm-cached Lead Engineer session!
        worker.phase_name = f"fix-{round_num}"
        repair_note = [
            f"An independent blinded reviewing PE audited your deliverables on"
            f" disk (Round {round_num}) and flagged concrete defects:"
        ]
        if last_contract_failed and contract_md:
          repair_note.append(contract_md)
        if verdict:
          repair_note.append(verdict)
        repair_note.append(
            "Fix EVERY `[BLOCKER]` and `[MAJOR]` issue, re-run"
            f" `{CONTRACT_SCRIPT_PATH}` and `audit_deliverable` (with"
            " `recalc_xlsx=true` on `.xlsx` files), and reply with your updated"
            " concise 400–900 word executive summary."
        )
        worker.messages.append({
            "role": "user",
            "content": "\n\n".join(repair_note),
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
        updated = await worker.run_loop(
            reserve_sec=fix_reserve, update_final=True
        )
        if updated:
          summary = updated
        await self.session.log(
            f"fix-{round_num}: complete ({worker.usage_totals.summary()})"
        )
    finally:
      await worker.close()

    # Phase 5: Verifier-Gated 1-Shot Selective Rescue (ONLY if hard BLOCKER
    # or contract failure persists AND >= 90 min remain — never blind Best-of-N).
    left = self.session.time_left()
    needs_rescue = (
        self.config.enable_selective_retry
        and not last_passed
        and (last_contract_failed or verifier.has_blocker(last_verdict))
        and (left is None or left >= MIN_RETRY_TIME_SEC)
    )
    if needs_rescue:
      await self.session.log(
          "rescue-1: hard-gate BLOCKER persisted after warm repairs; starting"
          " single clean-slate rescue pass"
      )
      disk_md, contract_md, _ = await self._snapshot_disk_and_contract()
      rescue = self._make_worker("rescue-1", self.config.verify_effort)
      rescue_blocks = [
          user_turn,
          "## HARD-GATE RESCUE DIRECTIVE\n"
          "An earlier attempt left unresolved `[BLOCKER]` hard-gate defects."
          " Inspect the current files on disk, diagnose the root cause cleanly"
          " (do NOT repeat the failed shortcut), rebuild or repair the"
          " deliverables so EVERY hard constraint (`G = 1`), Excel formula"
          " cache, IFC clash check, and contract assertion passes cleanly.",
      ]
      if disk_md:
        rescue_blocks.append(disk_md)
      if contract_md:
        rescue_blocks.append(contract_md)
      if last_verdict:
        rescue_blocks.append(f"## Unresolved Reviewer Defect Ledger\n{last_verdict}")
      rescue.messages = [
          {"role": "system", "content": prompts.LEAD_ENGINEER_SYSTEM},
          {"role": "user", "content": "\n\n".join(rescue_blocks)},
      ]
      try:
        rescue_summary = await rescue.run_loop(
            reserve_sec=self.finish_margin, update_final=True
        )
        if rescue_summary:
          summary = rescue_summary
        await self.session.log(
            f"rescue-1: complete ({rescue.usage_totals.summary()})"
        )
      finally:
        await rescue.close()

    return summary or self.session.final_message


async def solve(session: taskbridge.Session) -> str:
  """Entrypoint called by `taskbridge.run` for each task WebSocket session."""
  print(
      f"aegis-ple v2: workdir={session.workdir}"
      f" model={os.environ.get('MODEL_NAME', '')}"
      f" mcp={len(session.mcp_servers)}",
      file=sys.stderr,
      flush=True,
  )
  return await AegisHarness(session).run()
