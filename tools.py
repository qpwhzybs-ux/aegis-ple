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

"""Container, serve-side engineering, MCP, multimodal, and audit tools."""

from __future__ import annotations

import ast
import asyncio
import base64
import csv
import dataclasses
import io
import json
import os
import pathlib
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import zipfile
from typing import Any

import aegis_eng
import docx
import pdfplumber
from PIL import Image, ImageDraw
import pymupdf
import taskbridge

TOOL_RESULT_CHARS = 40_000
OFFLOAD_TRIGGER_CHARS = 32_000
OFFLOAD_HEAD_LINES = 100
OFFLOAD_TAIL_LINES = 80
MAX_TOOLS = 128
MAX_RENDER_PAGES = 4
MAX_IMAGE_BYTES = 1_500_000
MAX_DELIVERABLE_BYTES = 95 * (1 << 20)
SERVE_ROOT = str(pathlib.Path(__file__).resolve().parent)

IMAGE_MAGIC = {
    b"\x89PNG": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
    b"RIFF": "image/webp",
}

PLACEHOLDER_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX|PLACEHOLDER)\b|\[INSERT[^\]]*\]", re.IGNORECASE
)

MUTATING_MCP_RE = re.compile(
    r"(?:^|_|-)(?:create|write|edit|update|delete|remove|send|post|reply|"
    r"close|open|submit|set|put|patch|add|append|insert|move|rename|trash|"
    r"archive|approve|reject|assign|resolve|upload|save|modify|clear)(?:$|_|-)",
    re.IGNORECASE,
)

GRID_CELL_RE = re.compile(
    r"^\s*([A-D])([1-4])(?:\s*[-:]\s*([A-D])([1-4]))?\s*$", re.IGNORECASE
)


@dataclasses.dataclass
class PendingImage:
  """Image queued to attach in a clean multimodal user follow-up message."""

  label: str
  mime: str
  b64: str
  resolution: str = "MEDIUM"  # LOW | MEDIUM | HIGH


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters."""
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n"
      f"{text[-(limit - head):]}"
  )


def head_tail_preview(text: str, obs_path: str | None = None) -> str:
  """Returns deterministic head+tail preview preserving filenames & tracebacks."""
  lines = text.splitlines()
  total_lines = len(lines)
  total_bytes = len(text.encode("utf-8", "replace"))
  if total_lines > OFFLOAD_HEAD_LINES + OFFLOAD_TAIL_LINES + 10:
    kept_head = "\n".join(lines[:OFFLOAD_HEAD_LINES])
    kept_tail = "\n".join(lines[-OFFLOAD_TAIL_LINES:])
    skipped = total_lines - OFFLOAD_HEAD_LINES - OFFLOAD_TAIL_LINES
    loc = f" Full output saved to `{obs_path}` (inspect with `read_file` or `rg`)." if obs_path else ""
    body = (
        f"{kept_head}\n\n[... {skipped} middle lines omitted ({total_lines}"
        f" total lines, {total_bytes:,} bytes).{loc} ...]\n\n{kept_tail}"
    )
    return clip(body, TOOL_RESULT_CHARS)
  loc = f"\n[Full output ({total_bytes:,} bytes) saved to `{obs_path}`]" if obs_path else ""
  return clip(text, OFFLOAD_TRIGGER_CHARS) + loc


def tool_def(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary."""
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`."""
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def parse_page_spec(spec: str, page_count: int) -> list[int]:
  """Parses a 1-based page spec like '1', '1-3', or '1,4-5' into 0-based indices."""
  if page_count <= 0:
    return []
  indices: list[int] = []
  for part in str(spec or "1").split(","):
    part = part.strip()
    if not part:
      continue
    if "-" in part:
      a_s, b_s = part.split("-", 1)
      a, b = int(a_s.strip()), int(b_s.strip())
      if a > b:
        a, b = b, a
      for p in range(max(1, a), min(page_count, b) + 1):
        indices.append(p - 1)
    else:
      p = int(part)
      if 1 <= p <= page_count:
        indices.append(p - 1)
  seen: set[int] = set()
  unique: list[int] = []
  for idx in indices:
    if idx not in seen:
      seen.add(idx)
      unique.append(idx)
  return unique[:MAX_RENDER_PAGES]


def parse_grid_cell(cell_spec: str) -> tuple[float, float, float, float] | None:
  """Converts a 4x4 alphanumeric grid cell like 'C3' or 'B2-D4' to normalized bbox.

  Columns A-D span X in [0, 1] (0.25 each); rows 1-4 span Y in [0, 1] (0.25
  each). Adds a 3% overlap margin on each interior edge so callouts straddling a
  grid line are never sliced off.
  """
  m = GRID_CELL_RE.match(cell_spec or "")
  if not m:
    return None
  cols = {"A": 0, "B": 1, "C": 2, "D": 3}
  c1 = cols[m.group(1).upper()]
  r1 = int(m.group(2)) - 1
  c2 = cols[m.group(3).upper()] if m.group(3) else c1
  r2 = (int(m.group(4)) - 1) if m.group(4) else r1
  if c1 > c2:
    c1, c2 = c2, c1
  if r1 > r2:
    r1, r2 = r2, r1
  pad = 0.03
  return (
      max(0.0, c1 * 0.25 - pad),
      max(0.0, r1 * 0.25 - pad),
      min(1.0, (c2 + 1) * 0.25 + pad),
      min(1.0, (r2 + 1) * 0.25 + pad),
  )


def overlay_4x4_grid(img_bytes: bytes) -> bytes:
  """Draws a crisp 4x4 alphanumeric coordinate grid (A1-D4) onto a rendered PNG."""
  with Image.open(io.BytesIO(img_bytes)) as im:
    rgb = im.convert("RGB")
    w, h = rgb.size
    draw = ImageDraw.Draw(rgb)
    cols = ("A", "B", "C", "D")
    line_color = (220, 40, 40)
    bg_color = (255, 255, 235)
    for i in range(1, 4):
      x = int(round(w * i / 4.0))
      y = int(round(h * i / 4.0))
      draw.line([(x, 0), (x, h)], fill=line_color, width=2)
      draw.line([(0, y), (w, y)], fill=line_color, width=2)
    for ci, col in enumerate(cols):
      for ri in range(4):
        lx = int(round(w * (ci * 0.25) + 6))
        ly = int(round(h * (ri * 0.25) + 6))
        tag = f"{col}{ri + 1}"
        draw.rectangle([lx - 2, ly - 2, lx + 24, ly + 15], fill=bg_color, outline=line_color)
        draw.text((lx + 2, ly + 1), tag, fill=line_color)
    buf = io.BytesIO()
    rgb.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def encode_image_bytes(
    raw: bytes, max_dim: int = 1536
) -> tuple[str, str, tuple[int, int]]:
  """Downscales and compresses raw image bytes to fit within `max_dim` and size cap."""
  max_dim = max(256, min(int(max_dim), 2560))
  with Image.open(io.BytesIO(raw)) as img:
    if img.mode not in ("RGB", "RGBA", "L"):
      img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > max_dim:
      scale = max_dim / float(max(w, h))
      img = img.resize(
          (max(1, int(w * scale)), max(1, int(h * scale))),
          Image.Resampling.LANCZOS,
      )
      w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    out = buf.getvalue()
    mime = "image/png"
    if len(out) > MAX_IMAGE_BYTES:
      rgb = img.convert("RGB")
      for quality in (88, 78, 65):
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        out = buf.getvalue()
        mime = "image/jpeg"
        if len(out) <= MAX_IMAGE_BYTES:
          break
  return mime, base64.b64encode(out).decode("ascii"), (w, h)


def index_pdf_bytes(filename: str, pdf_bytes: bytes) -> str:
  """Zero-vision-token vector, title-block, and schedule table PDF indexer."""
  lines: list[str] = []
  with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
    total = len(doc)
    lines.append(f"PDF Index `{filename}`: {total} page(s)")
    for idx in range(min(total, 40)):
      page = doc[idx]
      r = page.rect
      w_in, h_in = r.width / 72.0, r.height / 72.0
      n_draw = len(page.get_drawings())
      n_img = len(page.get_images())
      full_txt = page.get_text("text").strip()
      kind = "VECTOR" if (n_draw > 20 or len(full_txt) > 80) else ("RASTER/SCANNED" if n_img > 0 else "MINIMAL")
      # Bottom-right title-block ROI (standard engineering drawing corner)
      tb_rect = pymupdf.Rect(
          r.x0 + 0.62 * r.width,
          r.y0 + 0.72 * r.height,
          r.x1,
          r.y1,
      )
      tb_text = re.sub(r"\s+", " ", page.get_text("text", clip=tb_rect).strip())
      head_text = re.sub(r"\s+", " ", full_txt[:140]) if not tb_text else ""
      snippet = tb_text[:200] if tb_text else head_text
      lines.append(
          f"  Page {idx + 1:2d}: {w_in:.1f}\"x{h_in:.1f}\" | {kind}"
          f" (vec={n_draw}, imgs={n_img}, chars={len(full_txt)})"
          + (f" | title_block={snippet!r}" if snippet else "")
      )
    if total > 40:
      lines.append(f"  ... ({total - 40} more pages)")

  # Extract schedule table previews with pdfplumber on first 12 pages
  try:
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdoc:
      tbl_notes: list[str] = []
      for idx, ppage in enumerate(pdoc.pages[:12]):
        tables = ppage.extract_tables() or []
        for ti, tbl in enumerate(tables[:3]):
          if not tbl:
            continue
          hdr = [str(c or "").strip().replace("\n", " ")[:32] for c in tbl[0][:8]]
          tbl_notes.append(
              f"  Page {idx + 1} Table {ti + 1}: {len(tbl)} rows x"
              f" {len(tbl[0])} cols | header={hdr}"
          )
      if tbl_notes:
        lines.append("Detected schedule tables:")
        lines.extend(tbl_notes[:18])
  except Exception:  # pylint: disable=broad-exception-caught
    pass
  return "\n".join(lines)


def audit_bytes(
    filename: str,
    data: bytes,
    depth: int = 0,
    *,
    recalc_xlsx: bool = False,
    ifc_clearance_m: float = 0.0,
    render_ifc: bool = False,
) -> tuple[list[str], bytes | None, bytes | None]:
  """Runs deterministic format-specific integrity & engineering checks on bytes.

  Returns:
    Tuple of `(report_lines, updated_xlsx_bytes_or_None, rendered_png_or_None)`.
  """
  issues: list[str] = []
  info: list[str] = []
  updated_bytes: bytes | None = None
  png_bytes: bytes | None = None
  ext = posixpath.splitext(filename)[1].lower()
  size = len(data)
  if size == 0:
    return [f"FAIL: {filename} is empty (0 bytes)"], None, None
  if size > MAX_DELIVERABLE_BYTES:
    issues.append(
        f"FAIL: {filename} is {size / (1 << 20):.1f} MiB (exceeds 95 MiB limit)"
    )

  if ext == ".zip" and depth < 2:
    try:
      repacked_members: dict[str, bytes] = {}
      parity_members: dict[str, bytes] = {}
      with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        bad = zf.testzip()
        if bad is not None:
          issues.append(f"FAIL: corrupt zip member {bad!r}")
        infos = [zi for zi in zf.infolist() if not zi.is_dir()]
        info.append(f"ZIP OK: {len(infos)} files")
        for zi in infos[:60]:
          if zi.file_size == 0:
            issues.append(f"WARN: empty zip member {zi.filename}")
          elif zi.file_size <= 8 * (1 << 20):
            inner_ext = posixpath.splitext(zi.filename)[1].lower()
            if inner_ext in (
                ".xlsx", ".docx", ".pdf", ".json", ".csv", ".py", ".ifc", ".dxf", ".md", ".txt"
            ):
              raw_member = zf.read(zi)
              sub_lines, sub_updated, sub_png = audit_bytes(
                  zi.filename,
                  raw_member,
                  recalc_xlsx=recalc_xlsx and inner_ext == ".xlsx",
                  ifc_clearance_m=ifc_clearance_m,
                  render_ifc=render_ifc and inner_ext == ".ifc",
                  depth=depth + 1,
              )
              if sub_updated is not None and inner_ext == ".xlsx":
                repacked_members[zi.filename] = sub_updated
                raw_member = sub_updated
              if sub_png is not None and png_bytes is None:
                png_bytes = sub_png
              if inner_ext in (".xlsx", ".docx", ".pdf", ".json", ".csv", ".md", ".txt"):
                parity_members[zi.filename] = raw_member
              for line in sub_lines:
                info.append(f"  [{zi.filename}] {line}")
        if len(infos) > 60:
          info.append(f"  ... ({len(infos) - 60} more zip entries)")
        if repacked_members:
          zbuf = io.BytesIO()
          with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for zi in zf.infolist():
              if zi.is_dir():
                zout.writestr(zi, b"")
              elif zi.filename in repacked_members:
                zout.writestr(zi.filename, repacked_members[zi.filename])
              else:
                zout.writestr(zi, zf.read(zi))
          updated_bytes = zbuf.getvalue()
          info.append(
              f"ZIP REPACKED: updated {len(repacked_members)} inner .xlsx"
              " file(s) with Rust-evaluated cached formula values."
          )
      if len(parity_members) >= 2:
        parity = aegis_eng.audit_numerical_parity(parity_members)
        if parity["mismatches"]:
          issues.append(
              f"WARN: inner ZIP cross-file parity found"
              f" {len(parity['mismatches'])} discrepancy(ies): "
              + "; ".join(parity["mismatches"][:6])
          )
    except zipfile.BadZipFile as exc:
      issues.append(f"FAIL: invalid zip archive ({exc})")

  elif ext == ".xlsx":
    res = aegis_eng.recalc_and_audit_xlsx_bytes(data, recalculate=recalc_xlsx)
    if recalc_xlsx and res.get("updated_bytes") and res["updated_bytes"] != data:
      updated_bytes = res["updated_bytes"]
    issues.extend(res.get("issues") or [])
    issues.extend(res.get("warnings") or [])
    info.extend(res.get("info") or [])

  elif ext == ".docx":
    try:
      document = docx.Document(io.BytesIO(data))
      para_texts = [p.text for p in document.paragraphs if p.text.strip()]
      table_texts = []
      for tbl in document.tables:
        for row in tbl.rows:
          table_texts.append(" | ".join(c.text.strip() for c in row.cells))
      full_text = "\n".join(para_texts + table_texts)
      words = len(full_text.split())
      info.append(
          f"DOCX OK: {len(para_texts)} paragraphs, {len(document.tables)}"
          f" tables, ~{words} words"
      )
      if words < 10:
        issues.append("WARN: DOCX has very little text (<10 words)")
      hits = PLACEHOLDER_RE.findall(full_text)
      if hits:
        issues.append(
            f"WARN: placeholder text found in DOCX: {sorted(set(hits))[:10]}"
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      issues.append(f"FAIL: invalid docx ({exc})")

  elif ext == ".pdf":
    try:
      with pymupdf.open(stream=data, filetype="pdf") as doc:
        blank_pages = []
        total_chars = 0
        for idx in range(len(doc)):
          page = doc[idx]
          txt = page.get_text("text").strip()
          total_chars += len(txt)
          if not txt and not page.get_images() and not page.get_drawings():
            blank_pages.append(idx + 1)
        info.append(
            f"PDF OK: {len(doc)} page(s), {total_chars} extracted text chars"
        )
        if blank_pages:
          issues.append(f"WARN: blank PDF page(s): {blank_pages[:10]}")
    except Exception as exc:  # pylint: disable=broad-exception-caught
      issues.append(f"FAIL: invalid pdf ({exc})")

  elif ext == ".json":
    try:
      obj = json.loads(data.decode("utf-8"))
      if isinstance(obj, dict):
        info.append(
            f"JSON OK: object with {len(obj)} keys: {list(obj.keys())[:15]}"
        )
      elif isinstance(obj, list):
        info.append(f"JSON OK: list with {len(obj)} items")
      else:
        info.append(f"JSON OK: {type(obj).__name__}")
    except Exception as exc:  # pylint: disable=broad-exception-caught
      issues.append(f"FAIL: invalid JSON ({exc})")

  elif ext == ".csv":
    try:
      text = data.decode("utf-8-sig", errors="replace")
      rows = list(csv.reader(io.StringIO(text)))
      widths = {len(r) for r in rows if r}
      header = rows[0][:12] if rows else []
      info.append(
          f"CSV OK: {len(rows)} rows, column widths={sorted(widths)},"
          f" header={header}"
      )
      if len(widths) > 1:
        issues.append(f"WARN: inconsistent CSV column widths: {sorted(widths)}")
      if PLACEHOLDER_RE.search(text):
        issues.append("WARN: placeholder text found in CSV")
    except Exception as exc:  # pylint: disable=broad-exception-caught
      issues.append(f"FAIL: invalid CSV ({exc})")

  elif ext == ".py":
    try:
      text = data.decode("utf-8")
      ast.parse(text)
      info.append(f"PY OK: syntax valid, {len(text.splitlines())} lines")
    except SyntaxError as exc:
      issues.append(f"FAIL: Python SyntaxError at line {exc.lineno}: {exc.msg}")
    except UnicodeDecodeError as exc:
      issues.append(f"FAIL: Python file not valid UTF-8 ({exc})")

  elif ext == ".ifc":
    head = data[:2048].decode("latin-1", errors="replace")
    tail = data[-2048:].decode("latin-1", errors="replace")
    if "ISO-10303-21;" not in head:
      issues.append("FAIL: IFC missing ISO-10303-21 header")
    if "END-ISO-10303-21;" not in tail:
      issues.append("FAIL: IFC missing END-ISO-10303-21 footer (truncated?)")
    if not issues:
      res = aegis_eng.verify_ifc_bytes(
          data, clearance_m=ifc_clearance_m, render_png=render_ifc
      )
      issues.extend(res.get("issues") or [])
      issues.extend(res.get("warnings") or [])
      info.extend(res.get("info") or [])
      png_bytes = res.get("png_bytes")

  elif ext == ".dxf":
    res = aegis_eng.verify_dxf_bytes(data)
    issues.extend(res.get("issues") or [])
    issues.extend(res.get("warnings") or [])
    info.extend(res.get("info") or [])

  else:
    if b"\x00" not in data[:4096]:
      text = data.decode("utf-8", errors="replace")
      info.append(f"TEXT OK: {size} bytes, {len(text.splitlines())} lines")
      hits = PLACEHOLDER_RE.findall(text)
      if hits:
        issues.append(
            f"WARN: placeholder text found: {sorted(set(hits))[:10]}"
        )
    else:
      info.append(f"BINARY OK: {size} bytes")

  return issues + info, updated_bytes, png_bytes


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="aegis-ple")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text."""
    result = await self.call_tool(name, arguments)
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[:TOOL_RESULT_CHARS])
      elif kind == "resource_link":
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class ToolSuite:
  """Container, serve-side engineering, MCP, multimodal, and audit tools."""

  def __init__(
      self,
      session: taskbridge.Session,
      enable_vision: bool = True,
      enable_audit: bool = True,
      enable_serve_tools: bool = True,
      finish_margin_sec: float = 180.0,
  ):
    self.session = session
    self.enable_vision = enable_vision
    self.enable_audit = enable_audit
    self.enable_serve_tools = enable_serve_tools
    self.finish_margin = finish_margin_sec
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.mcp_directory = ""
    self.pending_images: list[PendingImage] = []
    self.vision_supported = enable_vision
    self._obs_counter = 0

  def drain_images(self) -> list[PendingImage]:
    """Returns and clears queued multimodal images from the last tool round."""
    imgs = list(self.pending_images)
    self.pending_images.clear()
    return imgs

  def resolve(self, path: str) -> str:
    """Resolves `path` against `self.session.workdir`."""
    return posixpath.normpath(
        path
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

  async def connect_mcp(self) -> str:
    """Indexes task MCP servers before Turn 1 into a compact ~400-token directory.

    Always keeps tool schemas static (`mcp_find` + `mcp_call`) so top-level
    prefix caches stay byte-identical and 55K+ schema bloat is eliminated.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    if not self.mcp:
      self.mcp_directory = ""
      return ""

    grouped: dict[str, list[str]] = {}
    for name, (server, t) in self.mcp.items():
      short_desc = re.sub(r"\s+", " ", (t.get("description") or "").strip())[:60]
      entry = f"{name} ({short_desc})" if short_desc else name
      grouped.setdefault(server.name, []).append(entry)

    lines = [
        "## Task MCP Directory (Progressive Discovery — use `mcp_find` & `mcp_call`)",
        "Check correspondence/email/tracker servers FIRST for late addenda or"
        " required app actions. Use `mcp_find` to view parameter schemas, then"
        " `mcp_call` (zero-arg tools can be called directly with `arguments={}`)."
        " For reading/writing local PDFs/XLSX/DOCX files, prefer native"
        " Python/bash over MCP file tools.",
    ]
    for srv, entries in grouped.items():
      shown = entries[:25]
      lines.append(f"- **{srv}** ({len(entries)} tools): " + "; ".join(shown))
      if len(entries) > len(shown):
        lines.append(
            f"  ... (+{len(entries) - len(shown)} more on {srv}; search with"
            f" `mcp_find`)"
        )
    self.mcp_directory = "\n".join(lines)[:4000]
    return self.mcp_directory

  def schemas(self, read_only: bool = False) -> list[dict[str, Any]]:
    """Returns compact, byte-stable function-tool schemas."""
    tools = [
        tool_def(
            "bash",
            "Run a bash command in the task container and return exit code and"
            " output. Each call starts in workdir; only filesystem state"
            " persists. Bulky outputs (>32 KB) are saved to"
            " `/tmp/.ple_harness/obs/` with a head+tail preview."
            + (
                " READ-ONLY REVIEW MODE: do not modify project deliverables."
                if read_only
                else ""
            ),
            ["command"],
            command={"type": "string"},
            timeout_sec={
                "type": "integer",
                "description": "Timeout in seconds (default 120, max 600).",
            },
        ),
        tool_def(
            "read_file",
            "Read a UTF-8 text file with line numbers. Use offset and limit"
            " to page through long files.",
            ["path"],
            path={"type": "string"},
            offset={
                "type": "integer",
                "description": "1-based start line (default 1).",
            },
            limit={
                "type": "integer",
                "description": "Max lines to read (default 1500).",
            },
        ),
    ]
    if not read_only:
      tools += [
          tool_def(
              "write_file",
              "Create or overwrite a UTF-8 text file in the task container"
              " (parent directories created automatically).",
              ["path", "content"],
              path={"type": "string"},
              content={"type": "string"},
              append={
                  "type": "boolean",
                  "description": "Append instead of overwriting.",
              },
          ),
          tool_def(
              "edit_file",
              "Replace exact text in a UTF-8 file. old_text must match"
              " uniquely unless replace_all is true.",
              ["path", "old_text", "new_text"],
              path={"type": "string"},
              old_text={"type": "string"},
              new_text={"type": "string"},
              replace_all={"type": "boolean"},
          ),
      ]
    if self.enable_vision and self.vision_supported:
      tools += [
          tool_def(
              "index_pdf",
              "Zero-vision-token indexer for a PDF drawing set: returns page"
              " sizes, vector vs. raster sheet detection, bottom-right title-"
              "block text, and pdfplumber schedule table previews.",
              ["path"],
              path={"type": "string"},
          ),
          tool_def(
              "render_pdf",
              "Render 1-4 PDF pages to PNG for visual inspection plus"
              " co-registered vector text. Full sheets include a 4x4 A1-D4"
              " coordinate grid (`show_grid=true`). Zoom crystal-clear into"
              " details via `grid_cell` (e.g. 'C3' or 'B2-D4') OR normalized"
              " `crop` [x0, y0, x1, y1] at 250-300 DPI.",
              ["path"],
              path={"type": "string"},
              pages={
                  "type": "string",
                  "description": "1-based page spec, e.g. '1', '1-3', '2,5'.",
              },
              dpi={
                  "type": "integer",
                  "description": "DPI (72-300; default 130 overview, 260 zoomed).",
              },
              grid_cell={
                  "type": "string",
                  "description": "Optional 4x4 grid cell/range like 'C3' or 'B2-D4'.",
              },
              crop={
                  "type": "array",
                  "items": {"type": "number"},
                  "description": "Optional normalized crop box [x0, y0, x1, y1] in [0,1].",
              },
              show_grid={
                  "type": "boolean",
                  "description": "Overlay A1-D4 grid on uncropped overviews (default true).",
              },
          ),
          tool_def(
              "view_image",
              "Visually inspect a PNG, JPEG, GIF, or WEBP image from the task"
              " container (drawings, schematics, plots, rendered pages).",
              ["path"],
              path={"type": "string"},
              max_dim={
                  "type": "integer",
                  "description": "Max image dimension in px (default 1536).",
              },
          ),
      ]
    if self.enable_audit:
      tools.append(
          tool_def(
              "audit_deliverable",
              "Deterministically audit a deliverable file (or .zip archive)"
              " using Rust Excel formula recalculation (formualizer/wolfxl),"
              " 6-invariant workbook checks (errors, cycles, uncached None,"
              " hardcoded overrides, text-numbers), isolated IFC4/3D clash &"
              " MEP connectivity checks, DXF geometry checks, DOCX/PDF/JSON/"
              "CSV/PY checks, and optional cross-file numerical parity.",
              ["path"],
              path={"type": "string"},
              recalc_xlsx={
                  "type": "boolean",
                  "description": (
                      "If true on an .xlsx file (worker mode only), recalculate"
                      " all Excel formulas in Rust and write cached values back"
                      " to disk."
                  ),
              },
              ifc_clearance_m={
                  "type": "number",
                  "description": (
                      "Optional minimum clearance in meters for IFC soft-clash"
                      " checking (default 0)."
                  ),
              },
              render_ifc={
                  "type": "boolean",
                  "description": (
                      "If true on an .ifc file, attach 2D Plan (XY) and"
                      " Elevation (XZ) PNG verification renders."
                  ),
              },
              parity_paths={
                  "type": "array",
                  "items": {"type": "string"},
                  "description": (
                      "Optional additional deliverable paths to cross-check for"
                      " numerical/unit parity against `path`."
                  ),
              },
          )
      )
    if self.enable_serve_tools:
      tools.append(
          tool_def(
              "serve_python",
              "Run Python inside the serve container's pre-installed engineering"
              " environment: numpy, scipy, pandas, ortools (CP-SAT/MILP), pulp,"
              " pint, sympy, networkx, ifcopenshell, ifcclash, trimesh, rtree,"
              " shapely, ezdxf, formualizer, wolfxl, openpyxl, pymupdf,"
              " pdfplumber, matplotlib, python-docx, plus `import aegis_eng`"
              " (make_ureg(), route_3d_mep(), verify_ifc_bytes(),"
              " recalc_and_audit_xlsx_bytes()). Stages `input_paths` from task"
              " container into cwd, runs `code`, and copies `output_files` back"
              " to the task container."
              + (
                  " READ-ONLY REVIEW MODE: `output_files` writes are blocked."
                  if read_only
                  else ""
              ),
              ["code"],
              code={"type": "string"},
              input_paths={
                  "type": "array",
                  "items": {"type": "string"},
                  "description": (
                      "Task container file paths to stage into serve cwd"
                      " (accessible by basename or relative path)."
                  ),
              },
              output_files={
                  "type": "object",
                  "description": (
                      "Map of `{local_filename_in_serve_cwd:"
                      " task_container_dest_path}` to write back (binary-safe)."
                  ),
              },
              inspect_images={
                  "type": "array",
                  "items": {"type": "string"},
                  "description": (
                      "Optional local PNG/JPEG filenames written in serve cwd"
                      " to attach for visual inspection."
                  ),
              },
              timeout_sec={
                  "type": "integer",
                  "description": "Timeout in seconds (default 120, max 300).",
              },
          )
      )
    if self.mcp:
      tools += [
          tool_def(
              "mcp_find",
              "Search task MCP tools by keyword and return full parameter"
              " schemas (top 6 matches).",
              ["query"],
              query={"type": "string"},
              server={
                  "type": "string",
                  "description": "Optional MCP server name filter.",
              },
          ),
          tool_def(
              "mcp_call",
              "Invoke a task MCP tool by exact name from `mcp_find`."
              + (
                  " READ-ONLY REVIEW MODE: mutating tools are blocked."
                  if read_only
                  else ""
              ),
              ["tool", "arguments"],
              tool={"type": "string"},
              arguments={"type": "object"},
          ),
      ]
    return tools[:MAX_TOOLS]

  def find_mcp(self, query: str, server: str | None = None) -> str:
    """Searches MCP tools by name/description and returns matching schemas."""
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]
    srv_filter = (server or "").strip().lower()

    def score(item: tuple[str, tuple[MCPServer, dict[str, Any]]]) -> int:
      name, (srv, t) = item
      if srv_filter and srv.name.lower() != srv_filter:
        return -1
      text = f"{name} {t.get('description') or ''}".lower()
      if not words:
        return 1
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:6]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; check available servers in the MCP"
          " directory."
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)

  async def dispatch(
      self, name: str, args: dict[str, Any], read_only: bool = False
  ) -> str:
    """Dispatches a single tool call and returns bounded text output."""
    await self.session.log(f"{name} {json.dumps(args)[:350]}")
    try:
      if name == "mcp_call":
        mcp_name = str(args.get("tool", ""))
        mcp_args = args.get("arguments") or {}
        mcp_args = (
            json.loads(mcp_args) if isinstance(mcp_args, str) else mcp_args
        )
        if mcp_name not in self.mcp:
          return f"error: no MCP tool named {mcp_name!r}; use mcp_find"
        if read_only and MUTATING_MCP_RE.search(mcp_name):
          return (
              f"error: {mcp_name!r} is blocked in read-only verifier mode;"
              " report any needed MCP mutation as a [BLOCKER] gap instead."
          )
        server, t = self.mcp[mcp_name]
        return clip(await server.call(t["name"], mcp_args))

      if name in self.mcp:
        if read_only and MUTATING_MCP_RE.search(name):
          return f"error: {name!r} is blocked in read-only verifier mode."
        server, t = self.mcp[name]
        return clip(await server.call(t["name"], args))

      if name == "mcp_find":
        return self.find_mcp(
            str(args.get("query", "")), args.get("server")
        )

      if read_only and name in ("write_file", "edit_file"):
        return f"error: {name} is disabled in read-only verifier mode."

      if name == "bash":
        return await self.bash(
            str(args.get("command", "")),
            int(args.get("timeout_sec", 120) or 120),
            read_only=read_only,
        )
      if name == "audit_deliverable":
        return clip(
            await self.audit_deliverable(
                str(args.get("path", "")),
                recalc_xlsx=bool(args.get("recalc_xlsx", False)) and not read_only,
                ifc_clearance_m=float(args.get("ifc_clearance_m", 0.0) or 0.0),
                render_ifc=bool(args.get("render_ifc", False)),
                parity_paths=args.get("parity_paths"),
            )
        )
      if name == "serve_python":
        return await self.serve_python(
            str(args.get("code", "")),
            input_paths=args.get("input_paths"),
            output_files=None if read_only else args.get("output_files"),
            inspect_images=args.get("inspect_images"),
            timeout_sec=int(args.get("timeout_sec", 120) or 120),
            read_only=read_only,
        )

      handlers = {
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
          "index_pdf": self.index_pdf,
          "render_pdf": self.render_pdf,
      }
      fn = handlers.get(name)
      if fn is None:
        return f"error: unknown tool {name!r}"
      return clip(await fn(**args))
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        OSError,
    ) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  async def _offload_text(self, text: str, read_only: bool) -> str:
    """Offloads bulky (>12 KB) outputs at ingestion without mutating history."""
    if len(text) <= OFFLOAD_TRIGGER_CHARS:
      return text
    obs_path = None
    if not read_only:
      self._obs_counter += 1
      obs_path = f"/tmp/.ple_harness/obs/turn_{self._obs_counter:03d}.txt"
      try:
        await self.session.write_file(obs_path, text)
      except Exception:  # pylint: disable=broad-exception-caught
        obs_path = None
    return head_tail_preview(text, obs_path)

  async def bash(
      self, command: str, timeout_sec: int = 120, *, read_only: bool = False
  ) -> str:
    """Runs `command` in the task container via bash with ingestion offloading."""
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    res = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    note = " (timed out)" if res.get("timed_out") else ""
    note += " (output truncated)" if res.get("truncated") else ""
    raw = f"exit code {res['exit_code']}{note}\n{res['output'] or '(no output)'}"
    return await self._offload_text(raw, read_only=read_only)

  async def read_file(
      self, path: str, offset: int = 1, limit: int = 1500
  ) -> str:
    """Reads a UTF-8 text file with 1-based line numbers and paging."""
    full = self.resolve(path)
    data = await self.session.read_file(full)
    mime = next(
        (m for magic, m in IMAGE_MAGIC.items() if data.startswith(magic)), None
    )
    if mime and (mime != "image/webp" or data[8:12] == b"WEBP"):
      return (
          f"{full} is an image ({mime}, {len(data)} bytes); call"
          f" view_image(path={full!r}) to inspect it visually."
      )
    if b"\x00" in data[:8192]:
      hint = (
          f"call index_pdf(path={full!r}) or render_pdf(path={full!r})"
          if full.lower().endswith(".pdf")
          else "inspect with serve_python or bash (openpyxl, ifcopenshell, etc.)"
      )
      return f"{full} is a binary file ({len(data)} bytes); {hint}."
    lines = data.decode("utf-8", "replace").splitlines()
    if not lines:
      return f"{full} is empty"
    start = taskbridge.positive_int(offset, 1)
    if start > len(lines):
      return f"{full} has {len(lines)} line(s); offset {start} is past end"
    count = taskbridge.positive_int(limit, 1500)
    shown = lines[start - 1 : start - 1 + count]
    body = "\n".join(f"{n:6d}\t{line}" for n, line in enumerate(shown, start))
    more = (
        f"\n[lines {start}-{start + len(shown) - 1} of {len(lines)}]"
        if len(shown) < len(lines)
        else ""
    )
    return clip(body) + more

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends UTF-8 text to `path`."""
    full = self.resolve(path)
    size = await self.session.write_file(full, content, append=bool(append))
    return f"wrote {size} bytes to {full}"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces exact text in a UTF-8 file."""
    full = self.resolve(path)
    text = (await self.session.read_file(full)).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text not found in {full}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text appears {count} times in {full}; provide more"
          " context or set replace_all=true"
      )
    await self.session.write_file(
        full, text.replace(old_text, new_text, -1 if replace_all else 1)
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {full}"

  async def view_image(self, path: str, max_dim: int = 1536) -> str:
    """Loads an image from the task container and queues it for vision."""
    if not self.vision_supported:
      return "vision is unavailable on this model; inspect image with python3."
    full = self.resolve(path)
    data = await self.session.read_file(full)
    mime = next(
        (m for magic, m in IMAGE_MAGIC.items() if data.startswith(magic)), None
    )
    if not mime or (mime == "image/webp" and data[8:12] != b"WEBP"):
      return (
          f"error: {full} is not a recognized PNG/JPEG/GIF/WEBP image"
          f" ({len(data)} bytes)."
      )
    out_mime, b64, (w, h) = await asyncio.to_thread(
        encode_image_bytes, data, max_dim
    )
    self.pending_images.append(
        PendingImage(
            label=f"Image {full} ({w}x{h})",
            mime=out_mime,
            b64=b64,
            resolution="HIGH",
        )
    )
    return (
        f"Attached image {full} ({out_mime}, {w}x{h} px) in the next visual"
        " inspection message."
    )

  async def index_pdf(self, path: str) -> str:
    """Indexes a PDF's page sizes, vector/raster status, title blocks, & tables."""
    full = self.resolve(path)
    res = await self.session.read_result(full)
    if not res.get("ok"):
      return f"error: could not read {full}: {res.get('error')}"
    if res.get("truncated"):
      return (
          f"{full} exceeds 10 MB WebSocket limit; inspect page count via"
          f" `pdfinfo {shlex.quote(full)}` or render single pages with"
          " `render_pdf`."
      )
    pdf_bytes = base64.b64decode(res.get("content_b64") or "")
    return await asyncio.to_thread(index_pdf_bytes, full, pdf_bytes)

  async def render_pdf(
      self,
      path: str,
      pages: str = "1",
      dpi: int | None = None,
      crop: list[float] | None = None,
      grid_cell: str | None = None,
      show_grid: bool = True,
  ) -> str:
    """Renders 1-4 pages of a PDF (gridded overview or high-DPI zoom crop)."""
    if not self.vision_supported:
      return "vision is unavailable on this model; extract PDF text via bash."
    full = self.resolve(path)
    crop_box: tuple[float, float, float, float] | None = None
    if grid_cell:
      crop_box = parse_grid_cell(str(grid_cell))
      if crop_box is None:
        return (
            f"error: invalid grid_cell {grid_cell!r}; use A1-D4 or range like"
            " 'B2-D4'"
        )
    elif crop is not None:
      if not isinstance(crop, list) or len(crop) != 4:
        return "error: crop must be a 4-number list [x0, y0, x1, y1] in [0, 1]"
      x0, y0, x1, y1 = (max(0.0, min(1.0, float(v))) for v in crop)
      if x1 <= x0 or y1 <= y0:
        return "error: crop requires x1 > x0 and y1 > y0"
      crop_box = (x0, y0, x1, y1)

    is_zoomed = crop_box is not None
    eff_dpi = max(72, min(int(dpi or (260 if is_zoomed else 130)), 300))

    res = await self.session.read_result(full)
    if not res.get("ok"):
      return f"error: could not read {full}: {res.get('error')}"
    if not res.get("truncated"):
      pdf_bytes = base64.b64decode(res.get("content_b64") or "")
      note_text, imgs = await asyncio.to_thread(
          self._render_pdf_bytes,
          full,
          pdf_bytes,
          pages,
          eff_dpi,
          crop_box,
          bool(show_grid) and not is_zoomed,
      )
      self.pending_images.extend(imgs)
      return note_text

    return await self._render_large_pdf_in_container(
        full, pages, eff_dpi, crop_box, bool(show_grid) and not is_zoomed
    )

  def _render_pdf_bytes(
      self,
      full: str,
      pdf_bytes: bytes,
      pages: str,
      dpi: int,
      crop_box: tuple[float, float, float, float] | None,
      draw_grid: bool,
  ) -> tuple[str, list[PendingImage]]:
    """Renders PDF bytes in memory using PyMuPDF with optional 4x4 grid."""
    notes: list[str] = []
    imgs: list[PendingImage] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
      total = len(doc)
      indices = parse_page_spec(pages, total)
      if not indices:
        return (
            f"error: no valid pages in {pages!r} for {full} ({total} pages)",
            [],
        )
      notes.append(
          f"PDF {full}: {total} total page(s); rendering"
          f" {[i + 1 for i in indices]} at {dpi} DPI"
          + (f" crop={crop_box}" if crop_box else (" (4x4 A1-D4 grid)" if draw_grid else ""))
      )
      mat = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)
      for idx in indices:
        page = doc[idx]
        rect = page.rect
        clip_rect = None
        if crop_box:
          x0, y0, x1, y1 = crop_box
          clip_rect = pymupdf.Rect(
              rect.x0 + x0 * rect.width,
              rect.y0 + y0 * rect.height,
              rect.x0 + x1 * rect.width,
              rect.y0 + y1 * rect.height,
          )
        pix = page.get_pixmap(matrix=mat, clip=clip_rect, alpha=False)
        png_raw = pix.tobytes("png")
        if draw_grid:
          png_raw = overlay_4x4_grid(png_raw)
        out_mime, b64, (w, h) = encode_image_bytes(
            png_raw, max_dim=1800 if crop_box else 1500
        )
        label = (
            f"{full} page {idx + 1}/{total}"
            + (f" crop={crop_box}" if crop_box else " [A1-D4 overview]")
            + f" ({w}x{h})"
        )
        imgs.append(
            PendingImage(
                label=label,
                mime=out_mime,
                b64=b64,
                resolution="HIGH" if crop_box else "MEDIUM",
            )
        )
        # Co-registered vector text inside the exact rendered region
        if clip_rect:
          extracted = page.get_text("text", clip=clip_rect).strip()
        else:
          extracted = page.get_text("text").strip()
        if extracted:
          notes.append(
              f"--- Page {idx + 1} co-registered vector text ---\n"
              + extracted[:2400]
          )
        else:
          notes.append(
              f"--- Page {idx + 1} vector text --- (no embedded text; raster sheet)"
          )
    return "\n".join(notes), imgs

  async def _render_large_pdf_in_container(
      self,
      full: str,
      pages: str,
      dpi: int,
      crop_box: tuple[float, float, float, float] | None,
      draw_grid: bool,
  ) -> str:
    """Fallback renderer for PDFs >10 MB using container-side pdftoppm."""
    first_page = 1
    m = re.search(r"\d+", str(pages or "1"))
    if m:
      first_page = max(1, int(m.group(0)))
    out_prefix = "/tmp/.ple_vis/page"
    cmd = (
        "mkdir -p /tmp/.ple_vis && rm -f /tmp/.ple_vis/page*.png && "
        f"pdftoppm -png -r {dpi} -f {first_page} -l {first_page}"
        f" {shlex.quote(full)} {out_prefix} && ls -1 /tmp/.ple_vis/page*.png"
    )
    res = await self.session.exec(cmd, timeout_sec=90)
    if res.get("exit_code") != 0:
      return (
          f"error: {full} is >10 MB and pdftoppm failed"
          f" ({(res.get('output') or '')[:300]}); inspect with python3 in bash."
      )
    png_paths = [
        ln.strip()
        for ln in (res.get("output") or "").splitlines()
        if ln.strip().endswith(".png")
    ]
    if not png_paths:
      return f"error: no PNG generated for page {first_page} of {full}"
    raw = await self.session.read_file(png_paths[0])

    def _crop_and_encode(data: bytes) -> tuple[str, str, tuple[int, int]]:
      if crop_box:
        with Image.open(io.BytesIO(data)) as img:
          w, h = img.size
          x0, y0, x1, y1 = crop_box
          cropped = img.crop(
              (int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))
          )
          buf = io.BytesIO()
          cropped.save(buf, format="PNG")
          data = buf.getvalue()
      elif draw_grid:
        data = overlay_4x4_grid(data)
      return encode_image_bytes(data, max_dim=1800 if crop_box else 1500)

    out_mime, b64, (w, h) = await asyncio.to_thread(_crop_and_encode, raw)
    self.pending_images.append(
        PendingImage(
            label=f"{full} page {first_page} ({w}x{h})",
            mime=out_mime,
            b64=b64,
            resolution="HIGH" if crop_box else "MEDIUM",
        )
    )
    return (
        f"Rendered large PDF {full} page {first_page} ({out_mime}, {w}x{h} px)."
    )

  async def audit_deliverable(
      self,
      path: str,
      *,
      recalc_xlsx: bool = False,
      ifc_clearance_m: float = 0.0,
      render_ifc: bool = False,
      parity_paths: list[str] | None = None,
  ) -> str:
    """Deterministically audits a deliverable path or directory."""
    full = self.resolve(path)
    stat_cmd = (
        "python3 -c "
        + shlex.quote(
            "import json, os, sys; p = sys.argv[1]\n"
            "if not os.path.lexists(p): print(json.dumps({'exists': False}))\n"
            "else:\n"
            "  st = os.lstat(p); is_link = os.path.islink(p)\n"
            "  is_dir = os.path.isdir(p) and not is_link\n"
            "  entries = []\n"
            "  if is_dir:\n"
            "    for dp, _, fns in os.walk(p):\n"
            "      for fn in sorted(fns):\n"
            "        fp = os.path.join(dp, fn)\n"
            "        entries.append([fp, os.lstat(fp).st_size, os.path.islink(fp)])\n"
            "  print(json.dumps({'exists': True, 'is_link': is_link,"
            " 'is_dir': is_dir, 'size': st.st_size, 'entries': entries[:100]}))\n"
        )
        + " "
        + shlex.quote(full)
    )
    st_res = await self.session.exec(stat_cmd, timeout_sec=30)
    if st_res.get("exit_code") != 0:
      return f"error: could not stat {full}: {st_res.get('output')}"
    meta = json.loads((st_res.get("output") or "").strip())
    if not meta.get("exists"):
      return f"FAIL: deliverable does not exist at {full}"
    if meta.get("is_link"):
      return (
          f"FAIL: {full} is a symbolic link (PLE scores symlinks as 0; write a"
          " regular file)."
      )
    if meta.get("is_dir"):
      entries = meta.get("entries") or []
      links = [e[0] for e in entries if e[2]]
      empties = [e[0] for e in entries if e[1] == 0]
      lines = [f"DIR {full}: {len(entries)} file(s)"]
      if links:
        lines.append(f"FAIL: symlinks inside deliverable dir: {links[:10]}")
      if empties:
        lines.append(f"WARN: empty file(s): {empties[:10]}")
      for fp, sz, _ in entries[:40]:
        lines.append(f"  - {fp} ({sz} bytes)")
      return "\n".join(lines)

    size = int(meta.get("size") or 0)
    if size == 0:
      return f"FAIL: {full} is empty (0 bytes)"
    if size > MAX_DELIVERABLE_BYTES:
      return (
          f"FAIL: {full} is {size / (1 << 20):.1f} MiB (exceeds 95 MiB limit)"
      )
    if size <= 10_000_000:
      data = await self.session.read_file(full)
      report, updated_xlsx, png_bytes = await asyncio.to_thread(
          audit_bytes,
          full,
          data,
          recalc_xlsx=recalc_xlsx,
          ifc_clearance_m=ifc_clearance_m,
          render_ifc=render_ifc,
      )
      if updated_xlsx is not None:
        await self.session.write_file(full, updated_xlsx)
        report.append(
            f"RECALC WRITTEN BACK: {full} updated with Rust-evaluated cached"
            f" formula values ({len(updated_xlsx):,} bytes)"
        )
        data = updated_xlsx
      if png_bytes and self.vision_supported:
        out_mime, b64, (w, h) = await asyncio.to_thread(
            encode_image_bytes, png_bytes, 1600
        )
        self.pending_images.append(
            PendingImage(
                label=f"IFC 2D Verification Views for {full} ({w}x{h})",
                mime=out_mime,
                b64=b64,
                resolution="HIGH",
            )
        )
        report.append("Attached IFC 2D Plan/Elevation verification image.")

      # Optional cross-deliverable numerical parity check
      if parity_paths and isinstance(parity_paths, list):
        files_map: dict[str, bytes] = {posixpath.basename(full): data}
        for other in parity_paths[:8]:
          ofull = self.resolve(str(other))
          if ofull == full:
            continue
          ores = await self.session.read_result(ofull)
          if ores.get("ok") and not ores.get("truncated"):
            files_map[posixpath.basename(ofull)] = base64.b64decode(
                ores.get("content_b64") or ""
            )
        if len(files_map) >= 2:
          parity = await asyncio.to_thread(
              aegis_eng.audit_numerical_parity, files_map
          )
          if parity["mismatches"]:
            report.append(
                f"WARN: cross-deliverable numerical parity found"
                f" {len(parity['mismatches'])} discrepancy(ies):"
            )
            for mm in parity["mismatches"][:10]:
              report.append(f"  - {mm}")
          else:
            report.append(
                f"PARITY OK: {parity['checked_shared_labels']} shared metric(s)"
                " consistent across deliverables."
            )

      return f"Audit {full} ({size} bytes):\n" + "\n".join(report)
    return (
        f"Audit {full}: regular file, {size / (1 << 20):.2f} MiB (>10 MB;"
        " verify internal contents via bash python3)."
    )

  async def serve_python(
      self,
      code: str,
      *,
      input_paths: list[str] | None = None,
      output_files: dict[str, str] | None = None,
      inspect_images: list[str] | None = None,
      timeout_sec: int = 120,
      read_only: bool = False,
  ) -> str:
    """Executes Python inside `/opt/harness/venv` with staged task files."""
    eff_timeout = max(5, min(int(timeout_sec or 120), 300))
    left = self.session.time_left()
    if left is not None:
      eff_timeout = min(eff_timeout, max(5, int(left - self.finish_margin)))

    with tempfile.TemporaryDirectory(prefix="aegis-serve-py-") as td:
      td_real = os.path.realpath(td)
      staged: list[str] = []
      initial_files: dict[str, tuple[int, float]] = {}
      for inp in input_paths or []:
        inp_s = str(inp)
        full = self.resolve(inp_s)
        res = await self.session.read_result(full)
        if not res.get("ok"):
          return f"error: failed to stage input {full}: {res.get('error')}"
        if res.get("truncated"):
          return (
              f"error: input {full} exceeds 10 MB WebSocket frame limit; process"
              " it inside the task container with `bash`."
          )
        raw = base64.b64decode(res.get("content_b64") or "")
        # Stage at relative path (if safe relative) AND basename so either
        # `open("sub/file.ifc")` or `open("file.ifc")` works cleanly.
        rel_clean = posixpath.normpath(inp_s.lstrip("/"))
        written_targets: list[str] = []
        if rel_clean and not rel_clean.startswith("..") and "/" in rel_clean:
          rel_dst = os.path.realpath(os.path.join(td, rel_clean))
          if rel_dst.startswith(td_real + os.sep):
            os.makedirs(os.path.dirname(rel_dst), exist_ok=True)
            with open(rel_dst, "wb") as fh:
              fh.write(raw)
            written_targets.append(rel_clean)
        base = posixpath.basename(full) or "input.bin"
        dst = os.path.join(td, base)
        if os.path.exists(dst):
          stem, ext = os.path.splitext(base)
          dst = os.path.join(td, f"{stem}_{len(staged)}{ext}")
        with open(dst, "wb") as fh:
          fh.write(raw)
        written_targets.append(os.path.basename(dst))
        staged.append(written_targets[0])

      for dp, _, fns in os.walk(td):
        for fn in fns:
          fp = os.path.join(dp, fn)
          st = os.stat(fp)
          initial_files[os.path.relpath(fp, td)] = (st.st_size, st.st_mtime)

      script_path = os.path.join(td, "_aegis_script.py")
      with open(script_path, "w", encoding="utf-8") as fh:
        fh.write(code)

      env = {
          **os.environ,
          "PYTHONPATH": (
              f"{SERVE_ROOT}:{os.environ['PYTHONPATH']}"
              if os.environ.get("PYTHONPATH")
              else SERVE_ROOT
          ),
          "OPENBLAS_NUM_THREADS": "2",
          "OMP_NUM_THREADS": "2",
          "MALLOC_ARENA_MAX": "2",
          "MPLBACKEND": "Agg",
      }

      def _run() -> tuple[int, str, bool]:
        try:
          proc = subprocess.run(
              [sys.executable, script_path],
              cwd=td,
              env=env,
              capture_output=True,
              text=True,
              timeout=eff_timeout,
              check=False,
          )
          combined = proc.stdout
          if proc.stderr:
            combined = (combined + "\n" if combined else "") + proc.stderr
          return proc.returncode, combined, False
        except subprocess.TimeoutExpired as exc:
          out_s = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
          err_s = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
          return 124, f"{out_s}\n{err_s}\n[timed out after {eff_timeout}s]", True

      rc, output, timed_out = await asyncio.to_thread(_run)

      copied_locals: set[str] = set()
      written_notes: list[str] = []
      if not read_only and isinstance(output_files, dict) and rc == 0:
        for local_name, container_dest in output_files.items():
          local_path = os.path.realpath(os.path.join(td, str(local_name)))
          if not local_path.startswith(td_real + os.sep):
            written_notes.append(f"SKIP unsafe output path {local_name!r}")
            continue
          if not os.path.isfile(local_path) or os.path.islink(local_path):
            written_notes.append(f"WARN missing output {local_name!r}")
            continue
          with open(local_path, "rb") as fh:
            out_bytes = fh.read()
          if len(out_bytes) > MAX_DELIVERABLE_BYTES:
            written_notes.append(
                f"FAIL output {local_name!r} exceeds 95 MiB limit"
            )
            continue
          dest_full = self.resolve(str(container_dest))
          await self.session.write_file(dest_full, out_bytes)
          copied_locals.add(os.path.relpath(local_path, td))
          written_notes.append(
              f"wrote {dest_full} ({len(out_bytes):,} bytes)"
          )

      attached_imgs = 0
      if self.vision_supported and isinstance(inspect_images, list):
        for img_name in inspect_images[:4]:
          lp = os.path.realpath(os.path.join(td, str(img_name)))
          if (
              lp.startswith(td_real + os.sep)
              and os.path.isfile(lp)
              and not os.path.islink(lp)
          ):
            copied_locals.add(os.path.relpath(lp, td))
            with open(lp, "rb") as fh:
              raw_img = fh.read()
            out_mime, b64, (w, h) = await asyncio.to_thread(
                encode_image_bytes, raw_img, 1600
            )
            self.pending_images.append(
                PendingImage(
                    label=f"serve_python image {img_name} ({w}x{h})",
                    mime=out_mime,
                    b64=b64,
                    resolution="HIGH",
                )
            )
            attached_imgs += 1

      # Warn if the script created/modified files in scratch that were NOT
      # listed in `output_files` (prevents silent lost deliverables!).
      uncopied: list[str] = []
      if not read_only and rc == 0:
        for dp, _, fns in os.walk(td):
          for fn in sorted(fns):
            if fn == "_aegis_script.py" or "__pycache__" in dp:
              continue
            fp = os.path.join(dp, fn)
            relp = os.path.relpath(fp, td)
            if relp in copied_locals:
              continue
            st = os.stat(fp)
            prev = initial_files.get(relp)
            if prev is None or prev != (st.st_size, st.st_mtime):
              uncopied.append(relp)

    header = f"serve_python exit code {rc}" + (" (timed out)" if timed_out else "")
    if staged:
      header += f" | staged={staged}"
    if written_notes:
      header += "\nOutputs: " + "; ".join(written_notes)
    if uncopied:
      header += (
          "\nWARNING: file(s) created/modified in serve_python scratch were NOT"
          f" copied to the task container: {uncopied[:8]}. Pass"
          ' `output_files={"scratch_file": "container/dest/path"}` to persist'
          " deliverables!"
      )
    if (
        rc != 0
        and ("FileNotFoundError" in output or "No such file" in output or "no such file" in output)
        and ("/filesystem" in code or "/app" in code or not staged)
    ):
      header += (
          "\nHINT: `serve_python` runs inside the separate serve container"
          " (it cannot see `/filesystem` or `/app` directly). Run Python via"
          " `bash` when packages are installed in the task container, OR pass"
          " the file paths in `input_paths=[...]` and read them from `.`!"
      )
    if attached_imgs:
      header += f"\nAttached {attached_imgs} verification image(s)."
    raw_out = f"{header}\n{output.strip() or '(no output)'}"
    return await self._offload_text(raw_out, read_only=read_only)
