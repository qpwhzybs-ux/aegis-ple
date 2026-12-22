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

"""Domain-general serve-side physical-engineering verification & routing library.

Runs inside `/opt/harness/venv` (2 CPUs, 4 GB RAM, Debian Bookworm) with zero
task-specific hardcoding. Importable both by `tools.py` and by scripts invoked
via `serve_python`.
"""

from __future__ import annotations

import collections
import heapq
import io
import json
import math
import multiprocessing
import os
import posixpath
import re
import tempfile
import zipfile
from typing import Any

import docx
import ezdxf
import formualizer
import networkx as nx
import numpy as np
import openpyxl
import pint
import pymupdf
from shapely.geometry import Polygon
import wolfxl

EXCEL_ERRORS = frozenset({
    "#REF!",
    "#DIV/0!",
    "#VALUE!",
    "#NAME?",
    "#N/A",
    "#NUM!",
    "#NULL!",
    "#GETTING_DATA",
    "#SPILL!",
    "#CALC!",
})

CELL_REF_RE = re.compile(
    r"(?:(?:'([^']+)'|([A-Za-z0-9_.-]+))!)?\$?([A-Z]{1,3})\$?(\d{1,7})"
    r"(?::\$?([A-Z]{1,3})\$?(\d{1,7}))?"
)
EXT_LINK_RE = re.compile(r"\[[^\]]+\][^!]+!")
NUM_STR_RE = re.compile(r"^\s*[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*$")

# Classic engineering unit-conversion ratio traps between deliverables
UNIT_RATIO_TRAPS: tuple[tuple[str, float], ...] = (
    ("12x (ft vs in)", 12.0),
    ("144x (ft^2 vs in^2)", 144.0),
    ("3.2808x (m vs ft)", 3.2808399),
    ("10.7639x (m^2 vs ft^2)", 10.76391),
    ("25.4x (in vs mm)", 25.4),
    ("1000x (m vs mm or kW vs W or kip vs lb)", 1000.0),
    ("sqrt(3)x (3-phase line-vs-phase)", math.sqrt(3.0)),
    ("2/sqrt(3)x (1-phase vs 3-phase voltage drop)", 2.0 / math.sqrt(3.0)),
    ("0.3048x (ft vs m)", 0.3048),
)

_QTY_LINE_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9 _/\-()]{2,42}?)\s*(?:=|:|\bis\b)\s*"
    r"\$?\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*"
    r"(kVA|kVAR|kW|MW|W|kV|V|A|ohm|Ω|kcmil|AWG|plf|psf|klf|ksf|ksi|psi|kip|"
    r"kips|lbf|lb|lbs|kN|MPa|kPa|Pa|mm|cm|m|ft|in|gpm|GPM|cfm|CFM|BTU/hr|"
    r"tons?|USD|%|°F|°C|degF|degC)\b"
)


def make_ureg() -> pint.UnitRegistry:
  """Returns a pre-configured US/SI physical-engineering `pint.UnitRegistry`."""
  ureg = pint.UnitRegistry()
  defs = [
      "kip = 1000 * lbf = kips",
      "plf = lbf / foot",
      "psf = lbf / foot**2",
      "klf = kip / foot",
      "ksf = kip / foot**2",
      "ksi = kip / inch**2",
      "ton_refrig = 12000 * BTU / hour = TR",
      "gpm = gallon / minute = GPM",
      "cfm = foot**3 / minute = CFM",
      "ft_H2O = 0.4335275 * psi = ftH2O",
      "circular_mil = 0.7853981633974483 * (0.001 * inch)**2 = cmil",
      "kcmil = 1000 * circular_mil = MCM",
      "kVA = 1000 * volt * ampere",
      "kVAR = 1000 * volt * ampere",
  ]
  for line in defs:
    try:
      ureg.define(line)
    except Exception:  # pylint: disable=broad-exception-caught
      pass
  return ureg


def _has_charts_or_pivots(xlsx_bytes: bytes) -> bool:
  """Returns True if an `.xlsx` archive contains charts, pivots, or VBA."""
  try:
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
      for name in zf.namelist():
        low = name.lower()
        if (
            "/charts/" in low
            or "/pivottables/" in low
            or "vbaproject.bin" in low
        ):
          return True
  except zipfile.BadZipFile:
    return False
  return False


def _col_to_idx(col: str) -> int:
  n = 0
  for ch in col.upper():
    n = n * 26 + (ord(ch) - ord("A") + 1)
  return n


def _idx_to_col(idx: int) -> str:
  chars = []
  while idx > 0:
    idx, rem = divmod(idx - 1, 26)
    chars.append(chr(ord("A") + rem))
  return "".join(reversed(chars))


def _expand_refs(sheet: str, formula: str, max_range_cells: int = 200) -> list[str]:
  """Extracts referenced `Sheet!Cell` targets from an Excel formula."""
  refs: list[str] = []
  # Strip quoted string literals so text containing A1 doesn't pollute graph
  cleaned = re.sub(r'"[^"]*"', '""', formula)
  for m in CELL_REF_RE.finditer(cleaned):
    target_sheet = m.group(1) or m.group(2) or sheet
    c1, r1, c2, r2 = m.group(3), int(m.group(4)), m.group(5), m.group(6)
    if c2 and r2:
      ci1, ci2 = _col_to_idx(c1), _col_to_idx(c2)
      ri1, ri2 = r1, int(r2)
      if ci1 > ci2:
        ci1, ci2 = ci2, ci1
      if ri1 > ri2:
        ri1, ri2 = ri2, ri1
      area = (ci2 - ci1 + 1) * (ri2 - ri1 + 1)
      if area <= max_range_cells:
        for ci in range(ci1, ci2 + 1):
          col_str = _idx_to_col(ci)
          for ri in range(ri1, ri2 + 1):
            refs.append(f"{target_sheet}!{col_str}{ri}")
      else:
        refs.append(f"{target_sheet}!{c1}{ri1}")
        refs.append(f"{target_sheet}!{c2}{ri2}")
    else:
      refs.append(f"{target_sheet}!{c1}{r1}")
  return refs


def recalc_and_audit_xlsx_bytes(
    data: bytes, *, recalculate: bool = True
) -> dict[str, Any]:
  """Recalculates Excel formulas in Rust and runs the 6-invariant audit.

  Uses `formualizer` (400+ Excel functions) for full cached-value computation,
  and prefers `wolfxl` when preserving template charts/pivots/macros or as a
  fallback if `formualizer` leaves uncached formulas.

  Args:
    data: Raw `.xlsx` bytes.
    recalculate: Whether to recalculate cached values and return updated bytes.

  Returns:
    Dictionary with `ok`, `updated_bytes`, `engine`, `recalc_summary`, `issues`,
    `warnings`, `info`, `stats`.
  """
  issues: list[str] = []
  warnings: list[str] = []
  info: list[str] = []
  updated_bytes = data
  engine_used = "none"
  recalc_summary: dict[str, Any] = {}

  if recalculate:
    has_rich = _has_charts_or_pivots(data)
    with tempfile.TemporaryDirectory(prefix="aegis-xlsx-") as td:
      src = os.path.join(td, "in.xlsx")
      dst = os.path.join(td, "out.xlsx")
      with open(src, "wb") as fh:
        fh.write(data)

      def _try_wolfxl(in_path: str, out_path: str) -> bytes | None:
        try:
          wwb = wolfxl.load_workbook(in_path)
          calc_map = wwb.calculate()
          wwb.save(out_path)
          recalc_summary["wolfxl_cells"] = len(calc_map) if isinstance(calc_map, dict) else 0
          with open(out_path, "rb") as fh2:
            return fh2.read()
        except Exception as exc:  # pylint: disable=broad-exception-caught
          recalc_summary["wolfxl_error"] = str(exc)[:200]
          return None

      def _try_formualizer(in_path: str, out_path: str) -> bytes | None:
        try:
          res = formualizer.recalculate_file(in_path, output=out_path)
          if isinstance(res, dict):
            recalc_summary["formualizer"] = {
                k: res.get(k)
                for k in ("status", "coverage", "evaluated", "errors", "unknown_functions")
                if k in res
            }
          if os.path.isfile(out_path):
            with open(out_path, "rb") as fh2:
              return fh2.read()
        except Exception as exc:  # pylint: disable=broad-exception-caught
          recalc_summary["formualizer_error"] = str(exc)[:200]
        return None

      # For templates with charts/pivots/VBA try wolfxl first to preserve rich XML,
      # otherwise formualizer first for 400+ function coverage.
      order = (
          [("wolfxl", _try_wolfxl), ("formualizer", _try_formualizer)]
          if has_rich
          else [("formualizer", _try_formualizer), ("wolfxl", _try_wolfxl)]
      )
      for name, fn in order:
        cand = fn(src, dst)
        if cand:
          updated_bytes = cand
          engine_used = name
          # Check if any formulas remained uncached; if so try secondary engine
          try:
            wb_f = openpyxl.load_workbook(io.BytesIO(cand), data_only=False)
            wb_v = openpyxl.load_workbook(io.BytesIO(cand), data_only=True)
            left_uncached = sum(
                1
                for sn in wb_f.sheetnames
                for rf, rv in zip(
                    wb_f[sn].iter_rows(values_only=True),
                    wb_v[sn].iter_rows(values_only=True),
                )
                for vf, vv in zip(rf, rv)
                if isinstance(vf, str) and vf.startswith("=") and vv is None
            )
            if left_uncached == 0:
              break
            # Feed original into next engine if rich fallback left uncached cells
          except Exception:  # pylint: disable=broad-exception-caught
            break

  # Run full 6-invariant deterministic audit on resulting workbook bytes
  try:
    wb_f = openpyxl.load_workbook(io.BytesIO(updated_bytes), data_only=False)
    wb_v = openpyxl.load_workbook(io.BytesIO(updated_bytes), data_only=True)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return {
        "ok": False,
        "updated_bytes": data,
        "engine": engine_used,
        "recalc_summary": recalc_summary,
        "issues": [f"FAIL: invalid xlsx ({exc})"],
        "warnings": [],
        "info": [],
        "stats": {},
    }

  sheet_summaries: list[str] = []
  err_cells: list[str] = []
  ext_links: list[str] = []
  text_numbers: list[str] = []
  hardcode_suspects: list[str] = []
  uncached_cells: list[str] = []
  formula_count = 0
  dep_graph = nx.DiGraph()

  for sname in wb_f.sheetnames:
    ws_f, ws_v = wb_f[sname], wb_v[sname]
    sheet_summaries.append(f"{sname}({ws_f.max_row}x{ws_f.max_column})")
    col_formula_rows: dict[int, list[int]] = collections.defaultdict(list)
    col_const_rows: dict[int, list[int]] = collections.defaultdict(list)
    col_num_count: dict[int, int] = collections.Counter()
    col_text_num: dict[int, list[str]] = collections.defaultdict(list)

    for row_f, row_v in zip(
        ws_f.iter_rows(values_only=False), ws_v.iter_rows(values_only=True)
    ):
      for cell_f, val_v in zip(row_f, row_v):
        val_f = cell_f.value
        coord = f"{sname}!{cell_f.coordinate}"
        col_i, row_i = cell_f.column, cell_f.row

        if isinstance(val_f, str) and val_f.startswith("="):
          formula_count += 1
          col_formula_rows[col_i].append(row_i)
          if val_v is None:
            uncached_cells.append(coord)
          if EXT_LINK_RE.search(val_f):
            ext_links.append(coord)
          for target in _expand_refs(sname, val_f):
            dep_graph.add_edge(coord, target)
        elif isinstance(val_f, (int, float)) and not isinstance(val_f, bool):
          col_const_rows[col_i].append(row_i)
          col_num_count[col_i] += 1
        elif isinstance(val_f, str) and NUM_STR_RE.match(val_f):
          col_text_num[col_i].append(coord)

        for val in (val_f, val_v):
          if isinstance(val, str) and val.strip() in EXCEL_ERRORS:
            err_cells.append(f"{coord}={val.strip()}")

    # Invariant 4: Hardcoded constant inside a predominantly formula column band
    for col_i, f_rows in col_formula_rows.items():
      if len(f_rows) >= 5:
        lo, hi = min(f_rows), max(f_rows)
        c_in_band = [r for r in col_const_rows[col_i] if lo <= r <= hi]
        if 1 <= len(c_in_band) <= max(2, len(f_rows) // 5):
          col_l = _idx_to_col(col_i)
          for r in c_in_band[:5]:
            hardcode_suspects.append(f"{sname}!{col_l}{r}")

    # Invariant 6: Numbers stored as text strings in numeric columns
    for col_i, coords in col_text_num.items():
      if col_num_count[col_i] + len(col_formula_rows[col_i]) >= 2:
        text_numbers.extend(coords[:10])

  # Invariant 2: Circular references (bounded search for speed)
  cycles: list[list[str]] = []
  if dep_graph.number_of_edges() > 0:
    try:
      for scc in nx.strongly_connected_components(dep_graph):
        if len(scc) > 1:
          cycles.append(sorted(scc)[:8])
        elif len(scc) == 1:
          node = next(iter(scc))
          if dep_graph.has_edge(node, node):
            cycles.append([node])
        if len(cycles) >= 10:
          break
    except Exception:  # pylint: disable=broad-exception-caught
      pass

  # Check workbook-level external links
  if getattr(wb_f, "_external_links", None):
    ext_links.append(f"workbook_external_links({len(wb_f._external_links)})")

  info.append(
      f"XLSX OK ({engine_used}): {len(wb_f.sheetnames)} sheet(s): "
      + ", ".join(sheet_summaries)
      + f" | formulas={formula_count}"
  )
  if err_cells:
    issues.append(
        f"FAIL: Excel formula errors ({len(err_cells)}): "
        + ", ".join(err_cells[:20])
    )
  if cycles:
    issues.append(
        f"FAIL: circular formula reference(s) ({len(cycles)}): "
        + "; ".join(" -> ".join(c) for c in cycles[:5])
    )
  if uncached_cells:
    warnings.append(
        f"WARN: {len(uncached_cells)}/{formula_count} formula cell(s) still"
        f" have None cached value (sample: {', '.join(uncached_cells[:10])})"
    )
  if ext_links:
    warnings.append(
        f"WARN: external workbook link(s) detected: {', '.join(ext_links[:10])}"
    )
  if hardcode_suspects:
    warnings.append(
        "WARN: possible hardcoded constant(s) inside formula column(s): "
        + ", ".join(hardcode_suspects[:12])
    )
  if text_numbers:
    warnings.append(
        "WARN: number(s) stored as text string (SUM skips these): "
        + ", ".join(text_numbers[:12])
    )

  return {
      "ok": not issues,
      "updated_bytes": updated_bytes,
      "engine": engine_used,
      "recalc_summary": recalc_summary,
      "issues": issues,
      "warnings": warnings,
      "info": info,
      "stats": {
          "sheets": len(wb_f.sheetnames),
          "formulas": formula_count,
          "errors": len(err_cells),
          "uncached": len(uncached_cells),
          "cycles": len(cycles),
          "text_numbers": len(text_numbers),
      },
  }


def _ifc_worker(
    ifc_path: str,
    clearance_m: float,
    render_png_path: str | None,
    out_q: Any,
) -> None:
  """Isolated single-threaded subprocess worker for OOM-safe IFC auditing."""
  os.environ["OPENBLAS_NUM_THREADS"] = "1"
  os.environ["OMP_NUM_THREADS"] = "1"
  os.environ["MALLOC_ARENA_MAX"] = "2"
  os.environ["MPLBACKEND"] = "Agg"

  import ifcopenshell  # pylint: disable=g-import-not-at-top
  import ifcopenshell.geom  # pylint: disable=g-import-not-at-top
  import ifcopenshell.util.unit  # pylint: disable=g-import-not-at-top
  import ifcopenshell.validate  # pylint: disable=g-import-not-at-top
  from rtree import index as rtree_index  # pylint: disable=g-import-not-at-top

  issues: list[str] = []
  warnings: list[str] = []
  info: list[str] = []

  try:
    model = ifcopenshell.open(ifc_path)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    out_q.put({"ok": False, "issues": [f"FAIL: ifcopenshell.open failed: {exc}"], "warnings": [], "info": []})
    return

  schema = model.schema
  products = list(model.by_type("IfcProduct"))
  info.append(f"IFC schema={schema} | products={len(products)}")

  # 1. Schema / buildingSMART validation
  val_logger = ifcopenshell.validate.json_logger()
  try:
    ifcopenshell.validate.validate(model, val_logger, express_rules=False)
    val_errs = val_logger.statements
    if val_errs:
      sample = [str(e.get("message", e))[:140] for e in val_errs[:8]]
      issues.append(
          f"FAIL: IFC schema validation found {len(val_errs)} issue(s): "
          + " | ".join(sample)
      )
  except Exception as exc:  # pylint: disable=broad-exception-caught
    warnings.append(f"WARN: ifcopenshell.validate raised {exc}")

  # 2. Units & Spatial containment
  try:
    unit_scale = ifcopenshell.util.unit.calculate_unit_scale(model)
    info.append(f"IFC length unit scale to meters = {unit_scale:g}")
  except Exception:  # pylint: disable=broad-exception-caught
    unit_scale = 1.0
    warnings.append("WARN: missing or unreadable IfcUnitAssignment")

  sites = model.by_type("IfcSite")
  buildings = model.by_type("IfcBuilding")
  storeys = model.by_type("IfcBuildingStorey")
  info.append(
      f"Spatial tree: sites={len(sites)}, buildings={len(buildings)},"
      f" storeys={len(storeys)}"
  )
  if not buildings and products:
    warnings.append("WARN: IFC has no IfcBuilding spatial container")

  # 3. Single-threaded OOM-safe geometry tessellation + R-tree 3D AABB broadphase
  settings = ifcopenshell.geom.settings()
  settings.set("use-world-coords", False)
  settings.set("permissive-shape-reuse", True)
  settings.set("no-wire-intersection-check", True)
  settings.set("mesher-linear-deflection", 0.05)

  aabbs: list[dict[str, Any]] = []
  geom_failures = 0
  try:
    iterator = ifcopenshell.geom.iterator(settings, model, num_threads=1)
    if iterator.initialize():
      while True:
        shape = iterator.get()
        try:
          elem = model.by_id(shape.id)
          etype = elem.is_a()
          if etype not in ("IfcSpace", "IfcOpeningElement", "IfcSite"):
            verts = np.asarray(shape.geometry.verts, dtype=np.float64).reshape(-1, 3)
            if len(verts) > 0:
              # Apply 4x3 world transformation matrix from shape.transformation.matrix
              mat = np.asarray(shape.transformation.matrix, dtype=np.float64)
              if mat.size == 16:
                m4 = mat.reshape(4, 4, order="F")
                ones = np.ones((len(verts), 1), dtype=np.float64)
                world_v = (m4 @ np.hstack([verts, ones]).T).T[:, :3]
              elif mat.size == 12:
                m34 = mat.reshape(3, 4, order="F")
                ones = np.ones((len(verts), 1), dtype=np.float64)
                world_v = (m34 @ np.hstack([verts, ones]).T).T
              else:
                world_v = verts
              mn = world_v.min(axis=0)
              mx = world_v.max(axis=0)
              aabbs.append({
                  "id": shape.id,
                  "guid": getattr(elem, "GlobalId", str(shape.id)),
                  "type": etype,
                  "object_type": getattr(elem, "ObjectType", "") or "",
                  "name": getattr(elem, "Name", "") or "",
                  "min": mn.tolist(),
                  "max": mx.tolist(),
              })
        except Exception:  # pylint: disable=broad-exception-caught
          geom_failures += 1
        if not iterator.next():
          break
  except Exception as exc:  # pylint: disable=broad-exception-caught
    warnings.append(f"WARN: IFC geometry iterator error: {exc}")

  info.append(
      f"Tessellated {len(aabbs)} geometric element(s)"
      + (f" ({geom_failures} failed)" if geom_failures else "")
  )

  # Global bounding box sanity check (catches mm-vs-m 1000x coordinate scale bugs!)
  if aabbs:
    gmin = np.min([a["min"] for a in aabbs], axis=0)
    gmax = np.max([a["max"] for a in aabbs], axis=0)
    span = gmax - gmin
    info.append(
        f"World bbox (m): min=({gmin[0]:.2f},{gmin[1]:.2f},{gmin[2]:.2f})"
        f" max=({gmax[0]:.2f},{gmax[1]:.2f},{gmax[2]:.2f})"
        f" span=({span[0]:.2f}x{span[1]:.2f}x{span[2]:.2f}m)"
    )
    if float(np.max(span)) > 5000.0:
      warnings.append(
          f"WARN: suspiciously huge model span ({np.max(span):.1f} m) — check"
          " mm vs m unit scaling!"
      )
    # Per-class Z-elevation band summary (catches headroom / datum / soffit errors)
    z_bands: dict[str, list[float]] = {}
    z_counts: dict[str, int] = collections.Counter()
    for a in aabbs:
      cls_key = f"{a['type']}/{a['object_type']}" if a.get("object_type") else a["type"]
      z_counts[cls_key] += 1
      z0, z1 = float(a["min"][2]), float(a["max"][2])
      if cls_key not in z_bands:
        z_bands[cls_key] = [z0, z1]
      else:
        z_bands[cls_key][0] = min(z_bands[cls_key][0], z0)
        z_bands[cls_key][1] = max(z_bands[cls_key][1], z1)
    band_parts = [
        f"{k}({z_counts[k]}):Z=[{z_bands[k][0]:.3f},{z_bands[k][1]:.3f}]m"
        for k in sorted(z_bands)[:16]
    ]
    info.append("Z-elevation bands: " + "; ".join(band_parts))

  # 4. R-tree 3D AABB broadphase + exact overlap & clearance check
  # Exclude tiny touching tolerance (1 mm) for connected same-system MEP fittings
  eps = 0.001
  hard_clashes: list[str] = []
  clearance_clashes: list[str] = []
  mep_types = (
      "IfcFlowSegment", "IfcFlowFitting", "IfcPipeSegment", "IfcPipeFitting",
      "IfcCableCarrierSegment", "IfcCableCarrierFitting", "IfcDuctSegment",
      "IfcDuctFitting", "IfcDistributionElement", "IfcFlowTerminal",
  )

  if len(aabbs) >= 2:
    prop = rtree_index.Property()
    prop.dimension = 3
    idx3d = rtree_index.Index(properties=prop)
    for i, item in enumerate(aabbs):
      mn, mx = item["min"], item["max"]
      idx3d.insert(i, (mn[0], mn[1], mn[2], mx[0], mx[1], mx[2]))

    pad = max(0.0, float(clearance_m))
    for i, a in enumerate(aabbs):
      amn, amx = a["min"], a["max"]
      qbox = (
          amn[0] - pad, amn[1] - pad, amn[2] - pad,
          amx[0] + pad, amx[1] + pad, amx[2] + pad,
      )
      for j in idx3d.intersection(qbox):
        if j <= i:
          continue
        b = aabbs[j]
        bmn, bmx = b["min"], b["max"]
        # Exact AABB penetration per axis
        ox = min(amx[0], bmx[0]) - max(amn[0], bmn[0])
        oy = min(amx[1], bmx[1]) - max(amn[1], bmn[1])
        oz = min(amx[2], bmx[2]) - max(amn[2], bmn[2])
        if ox > eps and oy > eps and oz > eps:
          # Ignore small junction overlap (<25mm) between two adjacent fittings/segments
          # of identical type unless they deeply interpenetrate
          min_pen = min(ox, oy, oz)
          if a["type"] == b["type"] and a.get("object_type") == b.get("object_type") and min_pen < 0.025:
            continue
          hard_clashes.append(
              f"{a['type']}({a['name'] or a['id']}) x"
              f" {b['type']}({b['name'] or b['id']})"
              f" overlap=({ox*1000:.0f},{oy*1000:.0f},{oz*1000:.0f})mm"
          )
        elif pad > 0.0:
          dx = max(0.0, max(amn[0] - bmx[0], bmn[0] - amx[0]))
          dy = max(0.0, max(amn[1] - bmx[1], bmn[1] - amx[1]))
          dz = max(0.0, max(amn[2] - bmx[2], bmn[2] - amx[2]))
          dist = math.sqrt(dx * dx + dy * dy + dz * dz)
          if dist < pad and a["type"] != b["type"]:
            clearance_clashes.append(
                f"{a['type']}({a['name'] or a['id']}) ~"
                f" {b['type']}({b['name'] or b['id']}) dist={dist*1000:.0f}mm"
            )

    # 5. Per-service MEP connectivity & cross-service minimum separation check
    mep_items = [a for a in aabbs if any(t in a["type"] for t in mep_types)]
    if len(mep_items) >= 2:
      by_svc: dict[str, list[dict[str, Any]]] = {}
      for it in mep_items:
        svc = it.get("object_type") or it["type"]
        by_svc.setdefault(svc, []).append(it)
      tol = 0.015  # 15mm same-service connection tolerance
      svc_summaries = []
      for svc, items in sorted(by_svc.items()):
        g = nx.Graph()
        for k in range(len(items)):
          g.add_node(k)
        prop_m = rtree_index.Property()
        prop_m.dimension = 3
        midx = rtree_index.Index(properties=prop_m)
        for k, it in enumerate(items):
          mn, mx = it["min"], it["max"]
          midx.insert(k, (mn[0] - tol, mn[1] - tol, mn[2] - tol, mx[0] + tol, mx[1] + tol, mx[2] + tol))
        for k, it in enumerate(items):
          mn, mx = it["min"], it["max"]
          for m in midx.intersection((mn[0], mn[1], mn[2], mx[0], mx[1], mx[2])):
            if m > k:
              g.add_edge(k, m)
        comps = list(nx.connected_components(g))
        iso = sum(1 for c in comps if len(c) == 1)
        svc_summaries.append(f"{svc}({len(items)} parts, {len(comps)} comp)")
        if len(comps) > 1 and len(items) >= 3:
          warnings.append(
              f"WARN: MEP service {svc} has {len(comps)} disconnected"
              f" component(s) ({iso} isolated)"
          )
      info.append("Per-service MEP connectivity: " + "; ".join(svc_summaries))

      # Exact cross-service minimum separation (catches tight crossings like 13mm tray-vs-busway!)
      svc_names = sorted(by_svc.keys())
      if len(svc_names) >= 2:
        pair_msgs = []
        for si in range(len(svc_names)):
          for sj in range(si + 1, len(svc_names)):
            s1, s2 = svc_names[si], svc_names[sj]
            best = None
            for a in by_svc[s1]:
              amn, amx = a["min"], a["max"]
              for b in by_svc[s2]:
                bmn, bmx = b["min"], b["max"]
                dx = max(0.0, max(amn[0] - bmx[0], bmn[0] - amx[0]))
                dy = max(0.0, max(amn[1] - bmx[1], bmn[1] - amx[1]))
                dz = max(0.0, max(amn[2] - bmx[2], bmn[2] - amx[2]))
                d3 = math.sqrt(dx * dx + dy * dy + dz * dz)
                max_axis = max(dx, dy, dz)
                if best is None or max_axis < best[0]:
                  best = (max_axis, d3, dx, dy, dz, a["name"] or a["id"], b["name"] or b["id"])
            if best is not None:
              max_ax, d3, dx, dy, dz, na, nb = best
              pair_msgs.append(
                  f"{s1}<->{s2}: min_max_axis={max_ax*1000:.0f}mm"
                  f" (dx={dx*1000:.0f},dy={dy*1000:.0f},dz={dz*1000:.0f}mm)"
              )
              if max_ax < 0.300:
                warnings.append(
                    f"WARN: tight cross-service separation {s1}({na}) vs"
                    f" {s2}({nb}): dx={dx*1000:.0f}mm, dy={dy*1000:.0f}mm,"
                    f" dz={dz*1000:.0f}mm (max-axis={max_ax*1000:.0f}mm < 300mm)"
                )
        info.append("Cross-service min separation: " + "; ".join(pair_msgs))

  if hard_clashes:
    issues.append(
        f"FAIL: {len(hard_clashes)} 3D AABB hard clash(es) detected (sample): "
        + "; ".join(hard_clashes[:10])
    )
  else:
    info.append("3D AABB hard clashes: 0")
  if clearance_clashes:
    warnings.append(
        f"WARN: {len(clearance_clashes)} clearance violation(s) (<{clearance_m*1000:.0f}mm): "
        + "; ".join(clearance_clashes[:8])
    )

  # 5b. Generic 2D linear/curve network extraction (IFC curve products + JSON
  # polyline property sets) and interior-crossing checks against solid footprints.
  linear_paths: list[dict[str, Any]] = []
  try:
    import json as _json  # pylint: disable=g-import-not-at-top
    import ifcopenshell.util.placement as _ifc_place  # pylint: disable=g-import-not-at-top
    from shapely.geometry import LineString as _LineString, box as _sbox  # pylint: disable=g-import-not-at-top

    solid_ids = {a["id"] for a in aabbs}
    # Check non-solid IFC products carrying IfcPolyline / IfcIndexedPolyCurve
    for prod in model.by_type("IfcProduct"):
      if prod.id() in solid_ids:
        continue
      rep = getattr(prod, "Representation", None)
      if not rep or not getattr(rep, "Representations", None):
        continue
      mat4 = None
      if getattr(prod, "ObjectPlacement", None) is not None:
        try:
          mat4 = _ifc_place.get_local_placement(prod.ObjectPlacement)
        except Exception:  # pylint: disable=broad-exception-caught
          mat4 = None
      for sr in rep.Representations:
        for it in (sr.Items or []):
          pts_2d: list[tuple[float, float]] = []
          if it.is_a("IfcPolyline") and getattr(it, "Points", None):
            for cp in it.Points:
              c = list(cp.Coordinates)
              if len(c) >= 2:
                pts_2d.append((float(c[0]), float(c[1])))
          elif it.is_a("IfcIndexedPolyCurve") and getattr(it, "Points", None):
            cl = getattr(it.Points, "CoordList", None) or []
            for c in cl:
              if len(c) >= 2:
                pts_2d.append((float(c[0]), float(c[1])))
          if len(pts_2d) >= 2:
            world_pts = []
            for x, y in pts_2d:
              if mat4 is not None:
                v = mat4 @ np.array([x, y, 0.0, 1.0], dtype=np.float64)
                world_pts.append((float(v[0]) * unit_scale, float(v[1]) * unit_scale))
              else:
                world_pts.append((x * unit_scale, y * unit_scale))
            linear_paths.append({
                "id": getattr(prod, "Name", None) or f"{prod.is_a()}#{prod.id()}",
                "kind": prod.is_a(),
                "width_m": 0.0,
                "pts": world_pts,
            })

    # Also inspect structured JSON coordinate arrays stored in IfcPropertySingleValue
    def _extract_json_lines(obj: Any) -> None:
      if isinstance(obj, dict):
        for k in ("geom", "coords", "points", "polyline", "path"):
          v = obj.get(k)
          if (
              isinstance(v, list)
              and len(v) >= 2
              and all(
                  isinstance(p, (list, tuple))
                  and len(p) >= 2
                  and isinstance(p[0], (int, float))
                  and isinstance(p[1], (int, float))
                  for p in v
              )
          ):
            linear_paths.append({
                "id": str(obj.get("id") or obj.get("name") or f"path_{len(linear_paths)}"),
                "kind": str(obj.get("type") or obj.get("kind") or "network"),
                "width_m": float(obj.get("width_m") or obj.get("width") or 0.0),
                "pts": [(float(p[0]), float(p[1])) for p in v],
            })
            return
        for val in obj.values():
          _extract_json_lines(val)
      elif isinstance(obj, list):
        for item in obj:
          _extract_json_lines(item)

    for pv in model.by_type("IfcPropertySingleValue"):
      nv = getattr(pv, "NominalValue", None)
      raw_val = getattr(nv, "wrappedValue", None) if nv is not None else None
      if isinstance(raw_val, str) and "{" in raw_val and "[" in raw_val and len(raw_val) <= 2_000_000:
        try:
          parsed = _json.loads(raw_val)
          _extract_json_lines(parsed)
        except Exception:  # pylint: disable=broad-exception-caught
          pass

    # Check linear paths crossing interior of solid footprints (buildings/solids)
    path_crossings: list[str] = []
    if linear_paths and aabbs:
      solid_boxes = []
      for a in aabbs:
        mn, mx = a["min"], a["max"]
        if (mx[0] - mn[0]) > 0.5 and (mx[1] - mn[1]) > 0.5:
          # Shrink by 0.15m so endpoint connections to building edges do not false-alarm
          inset = min(0.15, (mx[0] - mn[0]) * 0.1, (mx[1] - mn[1]) * 0.1)
          solid_boxes.append(
              (a, _sbox(mn[0] + inset, mn[1] + inset, mx[0] - inset, mx[1] - inset))
          )
      for lp in linear_paths:
        try:
          line = _LineString(lp["pts"])
          if not line.is_valid or line.length < 1e-3:
            continue
          w = float(lp.get("width_m") or 0.0)
          geom = line.buffer(w / 2.0, cap_style=2) if w > 0.0 else line
          for a, poly in solid_boxes:
            if geom.intersects(poly):
              inter = geom.intersection(poly)
              # Report real interior crossing (not microscopic endpoint graze)
              crossed = (inter.area > 0.25) if w > 0.0 else (inter.length > 0.25)
              if crossed:
                path_crossings.append(
                    f"{lp['kind']}({lp['id']}) crosses {a['type']}({a['name'] or a['id']})"
                )
        except Exception:  # pylint: disable=broad-exception-caught
          continue
      info.append(f"2D linear paths/networks checked: {len(linear_paths)}")
      if path_crossings:
        issues.append(
            f"FAIL: {len(path_crossings)} linear path crossing(s) through solid"
            " footprint(s): " + "; ".join(path_crossings[:12])
        )
      else:
        info.append("2D linear path-vs-solid crossings: 0")
  except Exception as exc:  # pylint: disable=broad-exception-caught
    warnings.append(f"WARN: IFC linear path check skipped ({exc})")

  # 6. Optional crisp 2D Plan (XY) + Elevation (XZ) verification PNG render
  rendered = False
  if render_png_path and aabbs:
    try:
      import matplotlib.pyplot as plt  # pylint: disable=g-import-not-at-top
      from matplotlib.patches import Rectangle  # pylint: disable=g-import-not-at-top

      fig, (ax_xy, ax_xz) = plt.subplots(1, 2, figsize=(14, 6), dpi=130)
      palette = {
          "IfcColumn": "#444444",
          "IfcBeam": "#666666",
          "IfcWall": "#888888",
          "IfcSlab": "#CCCCCC",
          "IfcBuilding": "#4c78a8",
          "IfcPipeSegment": "#1f77b4",
          "IfcCableCarrierSegment": "#ff7f0e",
          "IfcDuctSegment": "#2ca02c",
      }
      label_solids = len(aabbs) <= 40
      for a in aabbs[:2000]:
        mn, mx = a["min"], a["max"]
        color = palette.get(a["type"], "#9467bd")
        alpha = 0.25 if a["type"] in ("IfcSlab", "IfcWall") else 0.55
        w_x = max(mx[0] - mn[0], 0.05)
        w_y = max(mx[1] - mn[1], 0.05)
        w_z = max(mx[2] - mn[2], 0.05)
        ax_xy.add_patch(
            Rectangle((mn[0], mn[1]), w_x, w_y,
                      facecolor=color, edgecolor="black", linewidth=0.6, alpha=alpha)
        )
        if label_solids and a.get("name"):
          ax_xy.text(
              (mn[0] + mx[0]) / 2.0,
              (mn[1] + mx[1]) / 2.0,
              str(a["name"])[:16],
              ha="center",
              va="center",
              fontsize=7,
              fontweight="bold",
              color="black",
          )
        ax_xz.add_patch(
            Rectangle((mn[0], mn[2]), w_x, w_z,
                      facecolor=color, edgecolor="black", linewidth=0.4, alpha=alpha)
        )
      for lp in linear_paths[:100]:
        xs = [p[0] for p in lp["pts"]]
        ys = [p[1] for p in lp["pts"]]
        is_road = "road" in str(lp.get("kind", "")).lower() or float(lp.get("width_m") or 0) >= 2.0
        ax_xy.plot(
            xs,
            ys,
            color="#d62728" if is_road else "#2ca02c",
            linewidth=2.2 if is_road else 1.2,
            linestyle="-" if is_road else "--",
            alpha=0.85,
        )
        mid = len(xs) // 2
        ax_xy.text(
            xs[mid],
            ys[mid],
            str(lp["id"])[:14],
            fontsize=6,
            color="#8b0000" if is_road else "#006400",
        )
      ax_xy.autoscale()
      ax_xy.set_aspect("equal", adjustable="datalim")
      ax_xy.set_title("IFC Plan View (X-Y, meters)")
      ax_xy.set_xlabel("X (m)")
      ax_xy.set_ylabel("Y (m)")
      ax_xy.grid(True, alpha=0.3)

      ax_xz.autoscale()
      ax_xz.set_title("IFC Elevation View (X-Z, meters)")
      ax_xz.set_xlabel("X (m)")
      ax_xz.set_ylabel("Z (m)")
      ax_xz.grid(True, alpha=0.3)

      fig.tight_layout()
      fig.savefig(render_png_path, bbox_inches="tight")
      plt.close(fig)
      rendered = os.path.isfile(render_png_path)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      warnings.append(f"WARN: IFC 2D render failed: {exc}")

  out_q.put({
      "ok": not issues,
      "issues": issues,
      "warnings": warnings,
      "info": info,
      "hard_clashes": len(hard_clashes),
      "clearance_clashes": len(clearance_clashes),
      "elements": len(aabbs),
      "rendered": rendered,
  })


def verify_ifc_bytes(
    data: bytes,
    *,
    clearance_m: float = 0.0,
    render_png: bool = False,
    timeout_sec: int = 90,
) -> dict[str, Any]:
  """Runs OOM-safe isolated subprocess IFC4 validation & 3D clash audit."""
  with tempfile.TemporaryDirectory(prefix="aegis-ifc-") as td:
    ifc_path = os.path.join(td, "model.ifc")
    png_path = os.path.join(td, "views.png") if render_png else None
    with open(ifc_path, "wb") as fh:
      fh.write(data)

    ctx = multiprocessing.get_context("spawn")
    out_q = ctx.Queue()
    proc = ctx.Process(
        target=_ifc_worker, args=(ifc_path, clearance_m, png_path, out_q)
    )
    proc.start()
    proc.join(timeout=timeout_sec)
    if proc.is_alive():
      proc.terminate()
      proc.join(timeout=5)
      if proc.is_alive():
        proc.kill()
      return {
          "ok": False,
          "issues": [f"FAIL: IFC verification timed out after {timeout_sec}s"],
          "warnings": [],
          "info": [],
          "png_bytes": None,
      }
    if out_q.empty():
      return {
          "ok": False,
          "issues": [
              f"FAIL: IFC verification subprocess exited ({proc.exitcode})"
              " without result (possible OOM on huge geometry)"
          ],
          "warnings": [],
          "info": [],
          "png_bytes": None,
      }
    res = out_q.get()
    png_bytes = None
    if png_path and res.get("rendered") and os.path.isfile(png_path):
      with open(png_path, "rb") as fh:
        png_bytes = fh.read()
    res["png_bytes"] = png_bytes
    return res


def verify_dxf_bytes(data: bytes) -> dict[str, Any]:
  """Audits a DXF drawing using `ezdxf` + `shapely` for layers, units, & geometry."""
  issues: list[str] = []
  warnings: list[str] = []
  info: list[str] = []
  try:
    text = data.decode("utf-8", errors="replace")
    doc = ezdxf.read(io.StringIO(text))
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return {
        "ok": False,
        "issues": [f"FAIL: invalid DXF ({exc})"],
        "warnings": [],
        "info": [],
    }

  msp = doc.modelspace()
  type_counts: dict[str, int] = collections.Counter()
  layer_counts: dict[str, int] = collections.Counter()
  invalid_polys = 0
  closed_polys = 0
  xs: list[float] = []
  ys: list[float] = []

  for ent in msp:
    etype = ent.dxftype()
    type_counts[etype] += 1
    layer_counts[ent.dxf.layer] += 1
    if etype == "LWPOLYLINE":
      pts = [(p[0], p[1]) for p in ent.get_points("xy")]
      for x, y in pts:
        xs.append(x)
        ys.append(y)
      if ent.closed and len(pts) >= 3:
        closed_polys += 1
        poly = Polygon(pts)
        if not poly.is_valid:
          invalid_polys += 1
    elif etype == "LINE":
      xs.extend([ent.dxf.start.x, ent.dxf.end.x])
      ys.extend([ent.dxf.start.y, ent.dxf.end.y])

  insunits = doc.header.get("$INSUNITS", "unset")
  info.append(
      f"DXF OK: version={doc.dxfversion}, $INSUNITS={insunits},"
      f" entities={sum(type_counts.values())}, layers={len(layer_counts)},"
      f" top_types={type_counts.most_common(6)}"
  )
  if xs and ys:
    info.append(
        f"DXF bbox: X=[{min(xs):.2f}, {max(xs):.2f}],"
        f" Y=[{min(ys):.2f}, {max(ys):.2f}]"
    )
  if closed_polys:
    info.append(f"Closed LWPOLYLINE polygons: {closed_polys}")
  if invalid_polys:
    warnings.append(
        f"WARN: {invalid_polys} self-intersecting / invalid closed DXF polygon(s)"
    )
  if sum(type_counts.values()) == 0:
    issues.append("FAIL: DXF modelspace has 0 entities")

  return {
      "ok": not issues,
      "issues": issues,
      "warnings": warnings,
      "info": info,
  }


def _box_intersects(
    a_min: tuple[float, float, float],
    a_max: tuple[float, float, float],
    b_min: tuple[float, float, float],
    b_max: tuple[float, float, float],
    eps: float = 1e-6,
) -> bool:
  return (
      a_min[0] < b_max[0] - eps
      and a_max[0] > b_min[0] + eps
      and a_min[1] < b_max[1] - eps
      and a_max[1] > b_min[1] + eps
      and a_min[2] < b_max[2] - eps
      and a_max[2] > b_min[2] + eps
  )


def _segment_box(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    half_xy: float,
    half_z: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
  return (
      (min(p0[0], p1[0]) - half_xy, min(p0[1], p1[1]) - half_xy, min(p0[2], p1[2]) - half_z),
      (max(p0[0], p1[0]) + half_xy, max(p0[1], p1[1]) + half_xy, max(p0[2], p1[2]) + half_z),
  )


def route_3d_mep(
    obstacles: list[dict[str, Any]],
    systems: list[dict[str, Any]],
    bounds: list[float],
    *,
    grid_step: float = 0.2,
    bend_penalty: float = 0.5,
    max_ripups: int = 2,
    max_expansions: int = 80_000,
) -> dict[str, Any]:
  """Domain-general 3D orthogonal clearance-inflated A* router.

  Routes MEP systems largest-cross-section first inside `bounds`, inflating
  obstacles by `(half_section + clearance)`, penalizing 90-degree bends,
  compressing collinear steps into clean orthogonal waypoints, and snapping
  terminals cleanly. Supports rip-up-and-reroute backtracking when a later
  system is blocked.

  Args:
    obstacles: List of `{"id": str, "min": [x,y,z], "max": [x,y,z]}`.
    systems: List of `{"id": str, "start": [x,y,z], "end": [x,y,z], "width":
      float, "height": float, "clearance": float, "z_range": [zmin, zmax]}`.
    bounds: Global routing volume `[xmin, ymin, zmin, xmax, ymax, zmax]`.
    grid_step: Orthogonal grid pitch (same length units as coordinates).
    bend_penalty: Extra cost added per 90-degree direction change.
    max_ripups: Max priority-swap retries if a system fails to route.
    max_expansions: Node expansion guard per A* solve.

  Returns:
    Dict with `ok`, `routes` (list of `{id, waypoints, length, bends}`),
    `unrouted` (list of system IDs), and `collisions` (verified 0 if ok).
  """
  xmin, ymin, zmin, xmax, ymax, zmax = [float(v) for v in bounds]
  step = max(float(grid_step), 1e-3)
  nx_g = max(1, int(round((xmax - xmin) / step)))
  ny_g = max(1, int(round((ymax - ymin) / step)))
  nz_g = max(1, int(round((zmax - zmin) / step)))

  static_obs = [
      (
          tuple(float(v) for v in o["min"]),
          tuple(float(v) for v in o["max"]),
      )
      for o in obstacles
  ]

  def to_grid(pt: list[float]) -> tuple[int, int, int]:
    return (
        max(0, min(nx_g, int(round((pt[0] - xmin) / step)))),
        max(0, min(ny_g, int(round((pt[1] - ymin) / step)))),
        max(0, min(nz_g, int(round((pt[2] - zmin) / step)))),
    )

  def to_world(g: tuple[int, int, int]) -> tuple[float, float, float]:
    return (xmin + g[0] * step, ymin + g[1] * step, zmin + g[2] * step)

  def compress_path(pts: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    if len(pts) <= 2:
      return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
      v1 = tuple(round(pts[i][k] - out[-1][k], 6) for k in range(3))
      v2 = tuple(round(pts[i + 1][k] - pts[i][k], 6) for k in range(3))
      n1 = math.sqrt(sum(c * c for c in v1))
      n2 = math.sqrt(sum(c * c for c in v2))
      if n1 < 1e-9 or n2 < 1e-9:
        continue
      dot = sum(v1[k] * v2[k] for k in range(3)) / (n1 * n2)
      if dot < 0.9999:
        out.append(pts[i])
    if pts[-1] != out[-1]:
      out.append(pts[-1])
    return out

  def solve_single(
      sys_spec: dict[str, Any],
      all_obs: list[tuple[tuple[float, float, float], tuple[float, float, float]]],
  ) -> list[tuple[float, float, float]] | None:
    w = float(sys_spec.get("width", 0.1))
    h = float(sys_spec.get("height", 0.1))
    clr = float(sys_spec.get("clearance", 0.05))
    hx = w / 2.0 + clr
    hz = h / 2.0 + clr
    zr = sys_spec.get("z_range")
    kz_min = 0 if not zr else max(0, int(math.floor((float(zr[0]) - zmin) / step)))
    kz_max = nz_g if not zr else min(nz_g, int(math.ceil((float(zr[1]) - zmin) / step)))

    s_world = tuple(float(v) for v in sys_spec["start"])
    e_world = tuple(float(v) for v in sys_spec["end"])
    sg = to_grid(list(s_world))
    eg = to_grid(list(e_world))
    # Allow z at exact start/end terminals even if slightly outside cruise band
    z_lo = min(kz_min, sg[2], eg[2])
    z_hi = max(kz_max, sg[2], eg[2])

    inflated = [
        ((mn[0] - hx, mn[1] - hx, mn[2] - hz), (mx[0] + hx, mx[1] + hx, mx[2] + hz))
        for mn, mx in all_obs
    ]

    def blocked(node: tuple[int, int, int]) -> bool:
      if node == sg or node == eg:
        return False
      x, y, z = to_world(node)
      for mn, mx in inflated:
        if mn[0] < x < mx[0] and mn[1] < y < mx[1] and mn[2] < z < mx[2]:
          return True
      return False

    dirs = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
    # State: (ix, iy, iz, last_dir_idx)
    start_state = (sg[0], sg[1], sg[2], -1)
    g_score: dict[tuple[int, int, int, int], float] = {start_state: 0.0}
    came_from: dict[tuple[int, int, int, int], tuple[int, int, int, int]] = {}

    def h_dist(n: tuple[int, int, int]) -> float:
      return (abs(n[0] - eg[0]) + abs(n[1] - eg[1]) + abs(n[2] - eg[2])) * step

    pq: list[tuple[float, float, tuple[int, int, int, int]]] = [
        (h_dist(sg), 0.0, start_state)
    ]
    expansions = 0
    goal_state = None

    while pq and expansions < max_expansions:
      _, cur_g, state = heapq.heappop(pq)
      if cur_g > g_score.get(state, float("inf")) + 1e-9:
        continue
      ix, iy, iz, prev_d = state
      if (ix, iy, iz) == eg:
        goal_state = state
        break
      expansions += 1
      for di, (dx, dy, dz) in enumerate(dirs):
        nx_, ny_, nz_ = ix + dx, iy + dy, iz + dz
        if not (0 <= nx_ <= nx_g and 0 <= ny_ <= ny_g and z_lo <= nz_ <= z_hi):
          continue
        nxt = (nx_, ny_, nz_)
        if blocked(nxt):
          continue
        # Slight penalty for cruising outside preferred z_range when not at terminals
        z_pen = 0.0 if (kz_min <= nz_ <= kz_max or nxt in (sg, eg)) else step * 2.0
        b_pen = bend_penalty if (prev_d != -1 and prev_d != di) else 0.0
        ng = cur_g + step + b_pen + z_pen
        nstate = (nx_, ny_, nz_, di)
        if ng < g_score.get(nstate, float("inf")) - 1e-9:
          g_score[nstate] = ng
          came_from[nstate] = state
          heapq.heappush(pq, (ng + h_dist(nxt), ng, nstate))

    if goal_state is None:
      return None

    grid_pts: list[tuple[int, int, int]] = []
    cur = goal_state
    while True:
      grid_pts.append((cur[0], cur[1], cur[2]))
      if cur == start_state:
        break
      cur = came_from[cur]
    grid_pts.reverse()
    world_pts = [to_world(p) for p in grid_pts]
    world_pts[0] = s_world
    world_pts[-1] = e_world
    return compress_path(world_pts)

  # Sort largest/most-rigid cross section first
  order = sorted(
      range(len(systems)),
      key=lambda i: -(
          float(systems[i].get("width", 0.1)) * float(systems[i].get("height", 0.1))
      ),
  )

  best_routes: list[dict[str, Any]] = []
  best_unrouted: list[str] = [s["id"] for s in systems]

  for attempt in range(max_ripups + 1):
    cur_obs = list(static_obs)
    routes: list[dict[str, Any]] = []
    unrouted: list[str] = []
    failed_idx: int | None = None

    for idx in order:
      sys_spec = systems[idx]
      pts = solve_single(sys_spec, cur_obs)
      if pts is None:
        unrouted.append(sys_spec["id"])
        if failed_idx is None:
          failed_idx = idx
        continue
      w = float(sys_spec.get("width", 0.1))
      h = float(sys_spec.get("height", 0.1))
      clr = float(sys_spec.get("clearance", 0.05))
      # Add routed segments as dynamic obstacles for remaining systems
      for p0, p1 in zip(pts, pts[1:]):
        cur_obs.append(_segment_box(p0, p1, w / 2.0 + clr * 0.5, h / 2.0 + clr * 0.5))
      length = sum(
          math.sqrt(sum((p1[k] - p0[k]) ** 2 for k in range(3)))
          for p0, p1 in zip(pts, pts[1:])
      )
      routes.append({
          "id": sys_spec["id"],
          "waypoints": [list(p) for p in pts],
          "length": round(length, 4),
          "bends": max(0, len(pts) - 2),
      })

    if len(unrouted) < len(best_unrouted) or attempt == 0:
      best_routes = routes
      best_unrouted = unrouted
    if not unrouted:
      break
    # Rip-up-and-reroute: promote first blocked system to the front of priority order
    if failed_idx is not None and failed_idx in order:
      order.remove(failed_idx)
      order.insert(0, failed_idx)

  # Self-certify routed segments against static obstacles
  collisions = 0
  for r in best_routes:
    spec = next(s for s in systems if s["id"] == r["id"])
    hx = float(spec.get("width", 0.1)) / 2.0
    hz = float(spec.get("height", 0.1)) / 2.0
    pts = [tuple(p) for p in r["waypoints"]]
    for p0, p1 in zip(pts, pts[1:]):
      sb_min, sb_max = _segment_box(p0, p1, hx, hz)
      for o_min, o_max in static_obs:
        if _box_intersects(sb_min, sb_max, o_min, o_max, eps=1e-3):
          collisions += 1

  return {
      "ok": not best_unrouted and collisions == 0,
      "routes": best_routes,
      "unrouted": best_unrouted,
      "collisions": collisions,
  }


def _extract_text_for_parity(filename: str, data: bytes) -> str:
  """Extracts readable text from common engineering deliverables."""
  ext = posixpath.splitext(filename)[1].lower()
  try:
    if ext == ".docx":
      doc = docx.Document(io.BytesIO(data))
      parts = [p.text for p in doc.paragraphs if p.text.strip()]
      for tbl in doc.tables:
        for row in tbl.rows:
          parts.append(" : ".join(c.text.strip() for c in row.cells if c.text.strip()))
      return "\n".join(parts)
    if ext == ".pdf":
      with pymupdf.open(stream=data, filetype="pdf") as doc:
        return "\n".join(page.get_text("text") for page in doc)
    if ext == ".xlsx":
      wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
      lines = []
      for sn in wb.sheetnames:
        ws = wb[sn]
        for row in ws.iter_rows(values_only=True):
          vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
          if len(vals) >= 2:
            lines.append(" : ".join(vals[:6]))
      return "\n".join(lines)
    if b"\x00" not in data[:4096]:
      return data.decode("utf-8", errors="replace")
  except Exception:  # pylint: disable=broad-exception-caught
    return ""
  return ""


def audit_numerical_parity(files_map: dict[str, bytes]) -> dict[str, Any]:
  """Compares labeled physical quantities across deliverables for discrepancies.

  Flags cross-file mismatches (>0.5%) on identically named labels and detects
  classic unit-conversion ratio errors (12x, 144x, 3.2808x, 25.4x, 1000x, √3x).
  """
  # Map normalized label -> list of (filename, value, unit)
  extracted: dict[str, list[tuple[str, float, str]]] = collections.defaultdict(list)
  for fname, data in files_map.items():
    text = _extract_text_for_parity(fname, data)
    for m in _QTY_LINE_RE.finditer(text):
      raw_label = re.sub(r"\s+", " ", m.group(1).strip().lower())
      if len(raw_label) < 4:
        continue
      try:
        val = float(m.group(2).replace(",", ""))
      except ValueError:
        continue
      unit = m.group(3)
      extracted[raw_label].append((fname, val, unit))

  mismatches: list[str] = []
  checked = 0
  for label, entries in extracted.items():
    by_file: dict[str, tuple[float, str]] = {}
    for fname, val, unit in entries:
      by_file.setdefault(fname, (val, unit))
    if len(by_file) < 2:
      continue
    checked += 1
    items = list(by_file.items())
    base_f, (base_v, base_u) = items[0]
    for other_f, (other_v, other_u) in items[1:]:
      if abs(base_v) < 1e-9 and abs(other_v) < 1e-9:
        continue
      rel = abs(base_v - other_v) / max(abs(base_v), abs(other_v), 1e-9)
      if rel <= 0.005:
        continue
      trap_note = ""
      if abs(base_v) > 1e-9 and abs(other_v) > 1e-9:
        ratio = max(abs(base_v), abs(other_v)) / min(abs(base_v), abs(other_v))
        for tname, tfactor in UNIT_RATIO_TRAPS:
          if abs(ratio - tfactor) / tfactor < 0.02:
            trap_note = f" [SUSPECTED UNIT TRAP: ~{tname}]"
            break
      mismatches.append(
          f"{label!r}: {base_f}={base_v:g} {base_u} vs"
          f" {other_f}={other_v:g} {other_u} ({rel*100:.1f}% diff){trap_note}"
      )

  return {
      "ok": not mismatches,
      "checked_shared_labels": checked,
      "mismatches": mismatches[:25],
  }
