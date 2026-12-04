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

"""Container, MCP, multimodal visual inspection, and deliverable audit tools."""

from __future__ import annotations

import ast
import asyncio
import base64
import csv
import dataclasses
import io
import json
import posixpath
import re
import shlex
import zipfile
from typing import Any

import docx
import openpyxl
from PIL import Image
import pymupdf
import taskbridge

TOOL_RESULT_CHARS = 30_000
DIRECT_MCP_CHARS = 30_000
MAX_DIRECT_MCP_TOOLS = 40
MAX_TOOLS = 128
MAX_RENDER_PAGES = 4
MAX_IMAGE_BYTES = 1_500_000
MAX_DELIVERABLE_BYTES = 95 * (1 << 20)

IMAGE_MAGIC = {
    b"\x89PNG": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
    b"RIFF": "image/webp",
}

EXCEL_ERRORS = frozenset({
    "#REF!",
    "#DIV/0!",
    "#VALUE!",
    "#NAME?",
    "#N/A",
    "#NUM!",
    "#NULL!",
    "#GETTING_DATA",
})

PLACEHOLDER_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|XXX|PLACEHOLDER)\b|\[INSERT[^\]]*\]", re.IGNORECASE
)

MUTATING_MCP_RE = re.compile(
    r"(?:^|_|-)(?:create|write|edit|update|delete|remove|send|post|reply|"
    r"close|open|submit|set|put|patch|add|append|insert|move|rename|trash|"
    r"archive|approve|reject|assign|resolve|upload|save|modify|clear)(?:$|_|-)",
    re.IGNORECASE,
)


@dataclasses.dataclass
class PendingImage:
  """Image queued to attach in a clean multimodal user follow-up message."""

  label: str
  mime: str
  b64: str


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters."""
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n"
      f"{text[-(limit - head):]}"
  )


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


def encode_image_bytes(
    raw: bytes, max_dim: int = 1536
) -> tuple[str, str, tuple[int, int]]:
  """Downscales and compresses raw image bytes to fit within `max_dim` and size cap.

  Args:
    raw: Raw image file bytes.
    max_dim: Maximum width or height in pixels.

  Returns:
    Tuple of `(mime_type, base64_data, (width, height))`.
  """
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


def audit_bytes(filename: str, data: bytes, depth: int = 0) -> list[str]:
  """Runs deterministic format-specific integrity and quality checks on bytes."""
  issues: list[str] = []
  info: list[str] = []
  ext = posixpath.splitext(filename)[1].lower()
  size = len(data)
  if size == 0:
    return [f"FAIL: {filename} is empty (0 bytes)"]
  if size > MAX_DELIVERABLE_BYTES:
    issues.append(
        f"FAIL: {filename} is {size / (1 << 20):.1f} MiB (exceeds 95 MiB limit)"
    )

  if ext == ".zip" and depth < 2:
    try:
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
                ".xlsx", ".docx", ".pdf", ".json", ".csv", ".py", ".ifc", ".dxf"
            ):
              sub = audit_bytes(zi.filename, zf.read(zi), depth=depth + 1)
              for line in sub:
                info.append(f"  [{zi.filename}] {line}")
        if len(infos) > 60:
          info.append(f"  ... ({len(infos) - 60} more zip entries)")
    except zipfile.BadZipFile as exc:
      issues.append(f"FAIL: invalid zip archive ({exc})")

  elif ext == ".xlsx":
    try:
      wb_f = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
      wb_v = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
      sheet_summaries = []
      err_cells: list[str] = []
      uncached = 0
      formula_count = 0
      for sname in wb_f.sheetnames:
        ws_f, ws_v = wb_f[sname], wb_v[sname]
        sheet_summaries.append(f"{sname}({ws_f.max_row}x{ws_f.max_column})")
        for row_f, row_v in zip(
            ws_f.iter_rows(values_only=False), ws_v.iter_rows(values_only=True)
        ):
          for cell_f, val_v in zip(row_f, row_v):
            val_f = cell_f.value
            if isinstance(val_f, str) and val_f.startswith("="):
              formula_count += 1
              if val_v is None:
                uncached += 1
            for val in (val_f, val_v):
              if isinstance(val, str) and val.strip() in EXCEL_ERRORS:
                err_cells.append(f"{sname}!{cell_f.coordinate}={val.strip()}")
      info.append(
          f"XLSX OK: {len(wb_f.sheetnames)} sheet(s): "
          + ", ".join(sheet_summaries)
          + f" | formulas={formula_count}"
      )
      if err_cells:
        issues.append(
            f"FAIL: Excel formula errors ({len(err_cells)}): "
            + ", ".join(err_cells[:20])
        )
      if uncached > 0:
        issues.append(
            f"WARN: {uncached}/{formula_count} formula cell(s) have no cached"
            " evaluated value (`data_only=True` sees None); recalculate with"
            " LibreOffice (`libreoffice --headless --convert-to xlsx`) or"
            " ensure cached values are saved."
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      issues.append(f"FAIL: invalid xlsx ({exc})")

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
    entities = data.count(b"\n#")
    schema = re.search(r"FILE_SCHEMA\s*\(\s*\(([^)]+)\)", head)
    info.append(
        f"IFC: ~{entities} entities, schema={schema.group(1) if schema else '?'}"
    )
    if "ISO-10303-21;" not in head:
      issues.append("FAIL: IFC missing ISO-10303-21 header")
    if "END-ISO-10303-21;" not in tail:
      issues.append("FAIL: IFC missing END-ISO-10303-21 footer (truncated?)")
    if entities < 5:
      issues.append(f"WARN: IFC has very few entities ({entities})")

  elif ext == ".dxf":
    text = data.decode("latin-1", errors="replace")
    has_eof = "EOF" in text[-256:]
    has_entities = "ENTITIES" in text
    info.append(
        f"DXF: {len(text.splitlines())} lines, ENTITIES={has_entities},"
        f" EOF={has_eof}"
    )
    if not has_entities or not has_eof:
      issues.append("FAIL: DXF missing ENTITIES section or EOF marker")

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

  return issues + info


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
  """Container, MCP, multimodal visual, and deterministic audit tools."""

  def __init__(
      self,
      session: taskbridge.Session,
      enable_vision: bool = True,
      enable_audit: bool = True,
      finish_margin_sec: float = 180.0,
  ):
    self.session = session
    self.enable_vision = enable_vision
    self.enable_audit = enable_audit
    self.finish_margin = finish_margin_sec
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.mcp_direct_funcs: list[dict[str, Any]] = []
    self.mcp_catalog_mode = False
    self.mcp_prompt_note = ""
    self.pending_images: list[PendingImage] = []
    self.vision_supported = enable_vision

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
    """Connects to the task's MCP servers and builds direct or lazy catalog."""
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
      self.mcp_prompt_note = ""
      return ""

    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if (
        len(functions) <= MAX_DIRECT_MCP_TOOLS
        and len(json.dumps(functions)) <= DIRECT_MCP_CHARS
    ):
      self.mcp_direct_funcs = functions
      self.mcp_catalog_mode = False
      return "direct"

    self.mcp_direct_funcs = []
    self.mcp_catalog_mode = True
    grouped: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      grouped.setdefault(server.name, []).append(name)
    return "\n".join(
        f"  - {srv} ({len(names)} tools): {', '.join(names)}"
        for srv, names in grouped.items()
    )

  def schemas(self, read_only: bool = False) -> list[dict[str, Any]]:
    """Returns OpenAI function-tool schemas for worker or read-only verifier."""
    tools = [
        tool_def(
            "bash",
            "Run a bash command in the task container and return exit code and"
            " output. Each call starts in workdir; only filesystem state"
            " persists."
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
              "view_image",
              "Visually inspect a PNG, JPEG, GIF, or WEBP image from the task"
              " container (e.g., drawings, schematics, plots, rendered pages).",
              ["path"],
              path={"type": "string"},
              max_dim={
                  "type": "integer",
                  "description": "Max image dimension in px (default 1536).",
              },
          ),
          tool_def(
              "render_pdf",
              "Render 1 to 4 pages of a PDF to PNG for direct visual"
              " inspection (plus extracted text). Use `crop` as normalized"
              " [x0, y0, x1, y1] in 0..1 to zoom into drawing callouts, notes,"
              " or schedules.",
              ["path"],
              path={"type": "string"},
              pages={
                  "type": "string",
                  "description": (
                      "1-based page spec, e.g. '1', '1-3', or '2,5' (max 4)."
                  ),
              },
              dpi={
                  "type": "integer",
                  "description": "Render DPI (72-300; default 150, 220 cropped).",
              },
              crop={
                  "type": "array",
                  "items": {"type": "number"},
                  "description": (
                      "Optional normalized crop box [x0, y0, x1, y1] in [0, 1]."
                  ),
              },
          ),
      ]
    if self.enable_audit:
      tools.append(
          tool_def(
              "audit_deliverable",
              "Deterministically audit a deliverable file (or .zip archive)"
              " for existence, symlink safety, size limit, Excel formula &"
              " cached-value errors, DOCX placeholders, PDF pages, JSON/CSV/"
              "Python/IFC/DXF validity.",
              ["path"],
              path={"type": "string"},
          )
      )
    if self.mcp:
      if self.mcp_direct_funcs and not read_only:
        tools += self.mcp_direct_funcs
      elif self.mcp_direct_funcs and read_only:
        tools += [
            f
            for f in self.mcp_direct_funcs
            if not MUTATING_MCP_RE.search(f["function"]["name"])
        ]
      else:
        tools += [
            tool_def(
                "mcp_find",
                "Search task MCP tools and display their full parameter"
                " schemas.",
                ["query"],
                query={"type": "string"},
            ),
            tool_def(
                "mcp_call",
                "Invoke a task MCP tool by exact name."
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

  def find_mcp(self, query: str) -> str:
    """Searches MCP tools by name/description and returns matching schemas."""
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item: tuple[str, tuple[MCPServer, dict[str, Any]]]) -> int:
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; check tool names in the system prompt"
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
    """Dispatches a single tool call and returns clipped text output."""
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
        return self.find_mcp(str(args.get("query", "")))

      if read_only and name in ("write_file", "edit_file"):
        return f"error: {name} is disabled in read-only verifier mode."

      handlers = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
          "render_pdf": self.render_pdf,
          "audit_deliverable": self.audit_deliverable,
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

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Runs `command` in the task container via bash."""
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    res = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    note = " (timed out)" if res.get("timed_out") else ""
    note += " (output truncated)" if res.get("truncated") else ""
    return (
        f"exit code {res['exit_code']}{note}\n"
        f"{res['output'] or '(no output)'}"
    )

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
          f"call render_pdf(path={full!r}) to view it"
          if full.lower().endswith(".pdf")
          else "inspect it with bash (python3, openpyxl, unzip -l, etc.)"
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
        PendingImage(label=f"Image {full} ({w}x{h})", mime=out_mime, b64=b64)
    )
    return (
        f"Attached image {full} ({out_mime}, {w}x{h} px) in the next visual"
        " inspection message."
    )

  async def render_pdf(
      self,
      path: str,
      pages: str = "1",
      dpi: int | None = None,
      crop: list[float] | None = None,
  ) -> str:
    """Renders 1–4 pages of a PDF (with optional zoom crop) for vision."""
    if not self.vision_supported:
      return "vision is unavailable on this model; extract PDF text via bash."
    full = self.resolve(path)
    eff_dpi = max(72, min(int(dpi or (220 if crop else 150)), 300))
    crop_box: tuple[float, float, float, float] | None = None
    if crop is not None:
      if not isinstance(crop, list) or len(crop) != 4:
        return "error: crop must be a 4-number list [x0, y0, x1, y1] in [0, 1]"
      x0, y0, x1, y1 = (max(0.0, min(1.0, float(v))) for v in crop)
      if x1 <= x0 or y1 <= y0:
        return "error: crop requires x1 > x0 and y1 > y0"
      crop_box = (x0, y0, x1, y1)

    # Try serve-side in-memory rendering first (zero container files, works on
    # any container image for PDFs up to 10 MB).
    res = await self.session.read_result(full)
    if not res.get("ok"):
      return f"error: could not read {full}: {res.get('error')}"
    if not res.get("truncated"):
      pdf_bytes = base64.b64decode(res.get("content_b64") or "")
      note_text, imgs = await asyncio.to_thread(
          self._render_pdf_bytes, full, pdf_bytes, pages, eff_dpi, crop_box
      )
      self.pending_images.extend(imgs)
      return note_text

    # Fallback for PDFs > 10 MB: render single page(s) inside task container to
    # /tmp/.ple_vis/ and pull PNG back via read_file.
    return await self._render_large_pdf_in_container(
        full, pages, eff_dpi, crop_box
    )

  def _render_pdf_bytes(
      self,
      full: str,
      pdf_bytes: bytes,
      pages: str,
      dpi: int,
      crop_box: tuple[float, float, float, float] | None,
  ) -> tuple[str, list[PendingImage]]:
    """Renders PDF bytes in memory using PyMuPDF inside the serve container."""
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
          + (f" crop={crop_box}" if crop_box else "")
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
        out_mime, b64, (w, h) = encode_image_bytes(
            pix.tobytes("png"), max_dim=1800
        )
        label = (
            f"{full} page {idx + 1}/{total}"
            + (f" crop={crop_box}" if crop_box else "")
            + f" ({w}x{h})"
        )
        imgs.append(PendingImage(label=label, mime=out_mime, b64=b64))
        extracted = (
            page.get_text("text", clip=clip_rect)
            if clip_rect
            else page.get_text("text")
        ).strip()
        if extracted:
          notes.append(f"--- Page {idx + 1} text ---\n{extracted[:1800]}")
        else:
          notes.append(f"--- Page {idx + 1} text --- (no embedded text; raster)")
    return "\n".join(notes), imgs

  async def _render_large_pdf_in_container(
      self,
      full: str,
      pages: str,
      dpi: int,
      crop_box: tuple[float, float, float, float] | None,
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
      return encode_image_bytes(data, max_dim=1800)

    out_mime, b64, (w, h) = await asyncio.to_thread(_crop_and_encode, raw)
    self.pending_images.append(
        PendingImage(
            label=f"{full} page {first_page} ({w}x{h})",
            mime=out_mime,
            b64=b64,
        )
    )
    return (
        f"Rendered large PDF {full} page {first_page} ({out_mime}, {w}x{h} px)."
    )

  async def audit_deliverable(self, path: str) -> str:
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
      report = await asyncio.to_thread(audit_bytes, full, data)
      return f"Audit {full} ({size} bytes):\n" + "\n".join(report)
    return (
        f"Audit {full}: regular file, {size / (1 << 20):.2f} MiB (>10 MB;"
        " verify internal contents via bash python3)."
    )
