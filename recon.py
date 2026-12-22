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

"""Phase 0 zero-token deterministic reconnaissance of the task container.

Inspects the workspace file tree, file types, revision indicators, and
pre-installed engineering libraries/CLI tools in a single read-only `exec` call
without writing any files inside `workdir`.
"""

from __future__ import annotations

import dataclasses
import json
import shlex
from typing import Any

import taskbridge

RECON_SCRIPT = r"""
import importlib.util, json, os, shutil, sys

workdir = sys.argv[1]
roots = []
# Prefer /filesystem before /app so user project files always appear first
for candidate in (workdir, "/filesystem", "/app"):
    if candidate and os.path.isdir(candidate):
        real = os.path.realpath(candidate)
        if real not in {os.path.realpath(r) for r in roots}:
            roots.append(candidate)

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".cache",
    "mcp_servers", "verifiers", ".golden_snapshots", ".apps_data",
}
REV_TOKENS = ("rev", "superseded", "addendum", "final", "draft", "v1", "v2", "v3", "revised", "r1", "r2")
DRAWING_TOKENS = ("plan", "sheet", "drawing", "section", "detail", "elev", "layout", "civil", "struct", "mep", "arch", "c-", "s-", "m-", "e-", "a-", "f-")

files = []
seen_real = set()
ext_counts = {}
rev_hits = []
py_helpers = []
template_files = []
drawing_pdfs = []
total_bytes = 0
max_files = 400

for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
        # Skip internal MCP world runtime tree under /app/tools
        if os.path.realpath(dirpath) == "/app":
            if os.path.isdir("/app/tools/mcp_servers"):
                dirnames[:] = [d for d in dirnames if d != "tools"]
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".ple_"))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            fpath = os.path.join(dirpath, fname)
            try:
                rpath = os.path.realpath(fpath)
                if rpath in seen_real:
                    continue
                seen_real.add(rpath)
                st = os.stat(fpath)
            except OSError:
                continue
            size = st.st_size
            total_bytes += size
            ext = os.path.splitext(fname)[1].lower() or "(none)"
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
            low = fpath.lower()
            fn_low = fname.lower()
            if ext == ".py":
                py_helpers.append(fpath)
            if any(tok in low for tok in REV_TOKENS):
                rev_hits.append(fpath)
            if ext in (".xlsx", ".csv") and ("template" in low or "register" in fn_low or "estimate" in fn_low):
                template_files.append(fpath)
            if ext == ".pdf" and (size >= 250_000 or any(tok in fn_low for tok in DRAWING_TOKENS)):
                drawing_pdfs.append((fpath, size))
            if len(files) < max_files:
                files.append({"path": fpath, "size": size, "ext": ext})

pkgs = [
    "numpy", "scipy", "pandas", "openpyxl", "docx", "pypdf", "fitz",
    "pdfplumber", "ezdxf", "ifcopenshell", "matplotlib", "PIL",
    "shapely", "trimesh", "networkx", "pulp", "ortools", "cvxpy", "sympy",
]
installed_pkgs = [p for p in pkgs if importlib.util.find_spec(p) is not None]

bins = [
    "python3", "libreoffice", "soffice", "pdftoppm", "pdfinfo", "pdftotext",
    "gs", "unzip", "zip", "jq", "rg", "freecadcmd", "gmsh",
]
installed_bins = [b for b in bins if shutil.which(b) is not None]

# Zero-token schema preview of template workbooks (headers + sample values/formats)
template_schemas = []
if "openpyxl" in installed_pkgs and template_files:
    import openpyxl
    for tf in template_files[:6]:
        if not tf.lower().endswith(".xlsx"):
            continue
        try:
            wb = openpyxl.load_workbook(tf, data_only=False)
            sheets_info = []
            for sname in wb.sheetnames[:10]:
                ws = wb[sname]
                hdr = []
                sample = []
                for c in range(1, min(ws.max_column + 1, 16)):
                    hv = ws.cell(1, c).value
                    if hv is not None:
                        hdr.append(str(hv)[:28])
                    sv = ws.cell(2, c).value if ws.max_row >= 2 else None
                    fmt = ws.cell(2, c).number_format if ws.max_row >= 2 else ""
                    if sv is not None:
                        sample.append(f"{str(hv)[:18]}={repr(sv)[:24]}[{fmt}]")
                sheets_info.append({
                    "sheet": sname,
                    "shape": f"{ws.max_row}x{ws.max_column}",
                    "headers": hdr[:14],
                    "row2": sample[:8],
                })
            template_schemas.append({"path": tf, "sheets": sheets_info})
        except Exception:
            continue

out = {
    "roots": roots,
    "file_count": sum(ext_counts.values()),
    "total_bytes": total_bytes,
    "ext_counts": ext_counts,
    "files": files,
    "rev_hits": rev_hits[:40],
    "py_helpers": py_helpers[:20],
    "drawing_pdfs": [p for p, _ in sorted(drawing_pdfs, key=lambda x: -x[1])[:12]],
    "template_schemas": template_schemas,
    "installed_pkgs": installed_pkgs,
    "installed_bins": installed_bins,
}
print(json.dumps(out))
"""


@dataclasses.dataclass
class ReconReport:
  """Structured result from Phase 0 workspace reconnaissance."""

  is_trivial: bool
  file_count: int
  summary: str
  raw: dict[str, Any]


def _human_size(size: int) -> str:
  """Formats byte counts compactly."""
  for unit in ("B", "KB", "MB", "GB"):
    if size < 1024 or unit == "GB":
      return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
    size /= 1024
  return f"{size:.1f}GB"


def format_recon(data: dict[str, Any]) -> str:
  """Formats raw recon JSON into a concise, token-efficient briefing."""
  file_count = int(data.get("file_count") or 0)
  total_bytes = int(data.get("total_bytes") or 0)
  roots = data.get("roots") or []
  ext_counts = data.get("ext_counts") or {}
  files = data.get("files") or []
  rev_hits = data.get("rev_hits") or []
  py_helpers = data.get("py_helpers") or []
  drawing_pdfs = data.get("drawing_pdfs") or []
  template_schemas = data.get("template_schemas") or []
  pkgs = data.get("installed_pkgs") or []
  bins = data.get("installed_bins") or []

  lines = [
      "## Pre-Flight Environment Recon (Read-Only)",
      f"- Scanned roots: {', '.join(roots)} | Unique files: {file_count}"
      f" ({_human_size(total_bytes)})",
  ]
  if ext_counts:
    top_exts = sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
    lines.append(
        "- File types: " + ", ".join(f"{k}: {v}" for k, v in top_exts)
    )
  if pkgs:
    lines.append(
        "- Task-container Python packages (run directly via `bash` with zero"
        f" staging): {', '.join(pkgs)}"
    )
    serve_only = [
        p for p in ("ifcopenshell", "ortools", "pulp", "pint", "shapely", "ezdxf", "pymupdf", "openpyxl")
        if p not in pkgs and not (p == "pymupdf" and "fitz" in pkgs)
    ]
    if serve_only:
      lines.append(
          "- Missing in task container (use `serve_python` with `input_paths`/"
          f"`output_files` for these): {', '.join(serve_only)}, formualizer, wolfxl, aegis_eng"
      )
  else:
    lines.append(
        "- Task container has stdlib Python only (use `serve_python` with"
        " `input_paths`/`output_files` for numpy/scipy/openpyxl/ifcopenshell/shapely/pymupdf/ortools/aegis_eng)"
    )
  if bins:
    lines.append(f"- Installed CLI tools: {', '.join(bins)}")
  if py_helpers:
    lines.append(
        "- Provided Python scripts/helpers in workspace (inspect in Phase 1): "
        + ", ".join(py_helpers[:12])
    )
  if drawing_pdfs:
    lines.append(
        "- Drawing/Plan PDFs detected (VISUAL INSPECTION MANDATORY via"
        " `render_pdf(..., show_grid=True)` + zoom — never rely on raw"
        " `pdftotext` alone!):"
    )
    for dp in drawing_pdfs[:10]:
      lines.append(f"  - {dp}")
  if template_schemas:
    lines.append(
        "- Workbook Template Schemas (match exact sheet names, column units"
        " & `*_pct` number formats):"
    )
    for ts in template_schemas[:5]:
      lines.append(f"  - `{ts['path']}`:")
      for sh in (ts.get("sheets") or [])[:8]:
        hdr_str = ", ".join(sh.get("headers") or [])
        r2_str = "; ".join(sh.get("row2") or [])
        row_note = f" | row2: {r2_str}" if r2_str else ""
        lines.append(f"    - `{sh['sheet']}` ({sh['shape']}): [{hdr_str}]{row_note}"[:260])
  if rev_hits:
    lines.append(
        f"- Potential revision/superseded paths ({len(rev_hits)} shown —"
        " verify governing edition):"
    )
    for p in rev_hits[:12]:
      lines.append(f"  - {p}")
  if files:
    shown = files[:120]
    lines.append(
        f"- File inventory (showing {len(shown)} of {file_count}):"
    )
    for item in shown:
      lines.append(f"  - {item['path']} ({_human_size(item['size'])})")
    if file_count > len(shown):
      lines.append(
          f"  - ... ({file_count - len(shown)} more files; inspect with `find`"
          " in bash)"
      )
  return "\n".join(lines)


async def run_recon(
    session: taskbridge.Session, enabled: bool = True
) -> ReconReport:
  """Runs deterministic zero-token pre-flight workspace recon.

  Args:
    session: Active taskbridge session.
    enabled: Whether recon is enabled via configuration.

  Returns:
    A `ReconReport` indicating whether the task appears trivial (e.g., smoke
    or simple MCP test) and a concise summary to inject into Turn 1.
  """
  if not enabled:
    return ReconReport(is_trivial=False, file_count=-1, summary="", raw={})
  # Skip recon if the task has very little remaining time.
  left = session.time_left()
  if left is not None and left < 30:
    return ReconReport(is_trivial=True, file_count=0, summary="", raw={})
  try:
    cmd = (
        f"python3 -c {shlex.quote(RECON_SCRIPT)}"
        f" {shlex.quote(session.workdir)}"
    )
    res = await session.exec(cmd, timeout_sec=30)
  except (taskbridge.TaskError, taskbridge.Cancelled):
    raise
  except Exception as exc:  # pylint: disable=broad-exception-caught
    await session.log(f"recon: skipped ({exc})")
    return ReconReport(is_trivial=False, file_count=-1, summary="", raw={})

  if res.get("exit_code") != 0:
    await session.log(
        f"recon: non-zero exit ({res.get('exit_code')}):"
        f" {(res.get('output') or '')[:200]}"
    )
    return ReconReport(is_trivial=False, file_count=-1, summary="", raw={})

  try:
    raw = json.loads((res.get("output") or "").strip())
  except ValueError:
    await session.log("recon: could not parse JSON output")
    return ReconReport(is_trivial=False, file_count=-1, summary="", raw={})

  file_count = int(raw.get("file_count") or 0)
  # Trivial smoke / MCP test tasks have an empty workspace and short prompt.
  is_trivial = (
      file_count == 0
      and len(session.instruction) < 600
      and len(session.mcp_servers) <= 1
  )
  await session.log(
      f"recon: {file_count} files across {raw.get('roots')},"
      f" trivial={is_trivial}"
  )
  summary = "" if is_trivial else format_recon(raw)
  return ReconReport(
      is_trivial=is_trivial,
      file_count=file_count,
      summary=summary,
      raw=raw,
  )
