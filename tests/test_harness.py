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

"""Comprehensive unit and end-to-end WebSocket protocol tests for Aegis-PLE v2."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
import zipfile

from aiohttp import web
import docx
import ezdxf
from google.genai import types as gtypes
import ifcopenshell
import ifcopenshell.api
import openai
import openpyxl
from PIL import Image
import pint
import pymupdf
import websockets

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import aegis_eng
import harness
import llm
import recon
import taskbridge
import tools
import verifier


def make_sample_pdf() -> bytes:
  doc = pymupdf.open()
  page1 = doc.new_page(width=612, height=792)
  page1.insert_text((72, 72), "STRUCTURAL SHEET S-101: ROOF DECK 20 GA")
  page1.insert_text((420, 680), "TITLE: ROOF PLAN REV B")
  page1.draw_rect(pymupdf.Rect(50, 50, 300, 150), color=(0, 0, 1), width=2)
  page2 = doc.new_page(width=612, height=792)
  page2.insert_text((72, 72), "SHEET S-102: SHEAR WALL SCHEDULE")
  data = doc.tobytes()
  doc.close()
  return data


def make_sample_xlsx(with_error: bool = True, with_cycle: bool = False) -> bytes:
  wb = openpyxl.Workbook()
  ws = wb.active
  ws.title = "Calcs"
  ws["A1"] = 10
  ws["A2"] = 20
  ws["A3"] = "=SUM(A1:A2)"
  ws["A4"] = "=A3*3"
  if with_error:
    ws["B1"] = "#DIV/0!"
  if with_cycle:
    ws["C1"] = "=C2+1"
    ws["C2"] = "=C1+1"
  buf = io.BytesIO()
  wb.save(buf)
  return buf.getvalue()


def make_sample_docx(text: str) -> bytes:
  d = docx.Document()
  d.add_paragraph(text)
  buf = io.BytesIO()
  d.save(buf)
  return buf.getvalue()


def make_sample_png(w: int = 2400, h: int = 1600) -> bytes:
  img = Image.new("RGB", (w, h), color=(40, 120, 200))
  buf = io.BytesIO()
  img.save(buf, format="PNG")
  return buf.getvalue()


def make_sample_ifc(colliding: bool = False) -> bytes:
  """Builds a valid minimal IFC4 file with two 3D extruded boxes."""
  model = ifcopenshell.api.run("project.create_file", version="IFC4")
  project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Test")
  ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "METERS"})
  ctx = ifcopenshell.api.run("context.add_context", model, context_type="Model")
  body = ifcopenshell.api.run(
      "context.add_context",
      model,
      context_type="Model",
      context_identifier="Body",
      target_view="MODEL_VIEW",
      parent=ctx,
  )
  site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
  bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Bldg")
  storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="L1")
  ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
  ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[bldg])
  ifcopenshell.api.run("aggregate.assign_object", model, relating_object=bldg, products=[storey])

  def add_box(ifc_class: str, name: str, x: float, y: float, z: float, sx: float, sy: float, sz: float):
    elem = ifcopenshell.api.run("root.create_entity", model, ifc_class=ifc_class, name=name)
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, products=[elem])
    pts = [(0.0, 0.0), (sx, 0.0), (sx, sy), (0.0, sy)]
    rep = ifcopenshell.api.run(
        "geometry.add_profile_representation",
        model,
        context=body,
        profile=model.create_entity(
            "IfcArbitraryClosedProfileDef",
            ProfileType="AREA",
            OuterCurve=model.create_entity(
                "IfcPolyline",
                Points=[model.create_entity("IfcCartesianPoint", Coordinates=p) for p in pts + [pts[0]]],
            ),
        ),
        depth=sz,
    )
    ifcopenshell.api.run("geometry.assign_representation", model, product=elem, representation=rep)
    mat = [
        [1.0, 0.0, 0.0, x],
        [0.0, 1.0, 0.0, y],
        [0.0, 0.0, 1.0, z],
        [0.0, 0.0, 0.0, 1.0],
    ]
    ifcopenshell.api.run("geometry.edit_object_placement", model, product=elem, matrix=mat)

  add_box("IfcColumn", "Col1", 0.0, 0.0, 0.0, 0.5, 0.5, 4.0)
  if colliding:
    add_box("IfcPipeSegment", "Pipe1", 0.1, 0.1, 2.0, 2.0, 0.2, 0.2)
  else:
    add_box("IfcPipeSegment", "Pipe1", 2.0, 0.0, 2.0, 2.0, 0.2, 0.2)

  with tempfile.NamedTemporaryFile(suffix=".ifc", delete=False) as tf:
    p = tf.name
  try:
    model.write(p)
    return pathlib.Path(p).read_bytes()
  finally:
    os.unlink(p)


def make_sample_dxf() -> bytes:
  doc = ezdxf.new("R2010")
  doc.header["$INSUNITS"] = 6  # meters
  msp = doc.modelspace()
  msp.add_lwpolyline([(0, 0), (10, 0), (10, 8), (0, 8)], close=True)
  buf = io.StringIO()
  doc.write(buf)
  return buf.getvalue().encode("utf-8")


class UnitTests(unittest.TestCase):

  def test_rust_xlsx_recalc_and_6_invariants(self) -> None:
    raw = make_sample_xlsx(with_error=False, with_cycle=False)
    # Without recalc -> warns uncached
    r0 = aegis_eng.recalc_and_audit_xlsx_bytes(raw, recalculate=False)
    self.assertEqual(r0["stats"]["uncached"], 2)
    # With Rust recalc -> populates cached values = 30 and 90, 0 uncached!
    r1 = aegis_eng.recalc_and_audit_xlsx_bytes(raw, recalculate=True)
    self.assertTrue(r1["ok"])
    self.assertEqual(r1["stats"]["uncached"], 0)
    wb_v = openpyxl.load_workbook(io.BytesIO(r1["updated_bytes"]), data_only=True)
    self.assertEqual(wb_v["Calcs"]["A3"].value, 30)
    self.assertEqual(wb_v["Calcs"]["A4"].value, 90)

    # Error + circular reference detection
    bad = make_sample_xlsx(with_error=True, with_cycle=True)
    r2 = aegis_eng.recalc_and_audit_xlsx_bytes(bad, recalculate=False)
    self.assertFalse(r2["ok"])
    joined = "\n".join(r2["issues"])
    self.assertIn("#DIV/0!", joined)
    self.assertIn("circular formula reference", joined)

  def test_ifc_isolated_audit_clashes_and_render(self) -> None:
    clean_ifc = make_sample_ifc(colliding=False)
    res_ok = aegis_eng.verify_ifc_bytes(clean_ifc, render_png=True)
    self.assertTrue(res_ok["ok"], res_ok)
    self.assertEqual(res_ok["hard_clashes"], 0)
    self.assertIsNotNone(res_ok["png_bytes"])
    self.assertTrue(res_ok["png_bytes"].startswith(b"\x89PNG"))

    clash_ifc = make_sample_ifc(colliding=True)
    res_bad = aegis_eng.verify_ifc_bytes(clash_ifc, render_png=False)
    self.assertFalse(res_bad["ok"])
    self.assertGreaterEqual(res_bad["hard_clashes"], 1)

  def test_route_3d_mep_avoids_obstacles(self) -> None:
    obstacles = [
        {"id": "ColA", "min": [2.0, 1.5, 0.0], "max": [3.0, 2.5, 4.0]},
    ]
    systems = [
        {
            "id": "CHW_Supply",
            "start": [0.5, 2.0, 3.0],
            "end": [4.5, 2.0, 3.0],
            "width": 0.3,
            "height": 0.3,
            "clearance": 0.1,
            "z_range": [2.8, 3.4],
        },
        {
            "id": "Busway_A",
            "start": [0.5, 2.0, 2.4],
            "end": [4.5, 2.0, 2.4],
            "width": 0.25,
            "height": 0.15,
            "clearance": 0.1,
            "z_range": [2.2, 2.6],
        },
    ]
    res = aegis_eng.route_3d_mep(
        obstacles, systems, bounds=[0.0, 0.0, 0.0, 5.0, 4.0, 4.0], grid_step=0.25
    )
    self.assertTrue(res["ok"], res)
    self.assertEqual(res["collisions"], 0)
    self.assertEqual(len(res["routes"]), 2)
    self.assertEqual(res["unrouted"], [])

  def test_pint_engineering_ureg_and_dxf_and_parity(self) -> None:
    ureg = aegis_eng.make_ureg()
    shear = (15.0 * ureg.psf * 20.0 * ureg.ft).to(ureg.plf)
    self.assertAlmostEqual(shear.magnitude, 300.0, places=5)
    with self.assertRaises(pint.DimensionalityError):
      _ = (15.0 * ureg.psf) + (300.0 * ureg.plf)

    dxf_res = aegis_eng.verify_dxf_bytes(make_sample_dxf())
    self.assertTrue(dxf_res["ok"])
    self.assertIn("$INSUNITS=6", "\n".join(dxf_res["info"]))

    parity = aegis_eng.audit_numerical_parity({
        "calcs.txt": b"Total Diaphragm Shear: 1200 plf\n",
        "memo.docx": make_sample_docx("Total Diaphragm Shear: 100 plf"),
    })
    self.assertFalse(parity["ok"])
    self.assertIn("12x", "\n".join(parity["mismatches"]))

  def test_pdf_grid_index_and_audit(self) -> None:
    pdf_bytes = make_sample_pdf()
    idx_txt = tools.index_pdf_bytes("plan.pdf", pdf_bytes)
    self.assertIn("2 page(s)", idx_txt)
    self.assertIn("ROOF PLAN REV B", idx_txt)

    box = tools.parse_grid_cell("B2-C3")
    self.assertIsNotNone(box)
    self.assertLess(box[0], 0.25)
    self.assertGreater(box[2], 0.75)

    gridded = tools.overlay_4x4_grid(make_sample_png(600, 400))
    self.assertTrue(gridded.startswith(b"\x89PNG"))

    lines, _, _ = tools.audit_bytes("memo.docx", make_sample_docx("Final value is TBD."))
    self.assertIn("TBD", "\n".join(lines))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
      zf.writestr("meta.json", '{"ok": true}')
      zf.writestr("broken.py", "def bad(:\n  pass\n")
    zlines, _, _ = tools.audit_bytes("submission.zip", buf.getvalue())
    self.assertIn("FAIL: Python SyntaxError", "\n".join(zlines))

  def test_effort_and_native_gemini_conversion(self) -> None:
    self.assertIsNone(
        llm.resolve_native_thinking_level("google-cloud/gemini-4-neon", "gemini-4-neon", "auto")
    )
    self.assertEqual(
        llm.resolve_native_thinking_level("gemini/gemini-4-hydrogen", "gemini-4-hydrogen", "auto"),
        "HIGH",
    )
    self.assertEqual(
        llm.resolve_native_thinking_level("google-cloud/gemini-4-neon", "gemini-4-neon", "high"),
        "HIGH",
    )
    self.assertEqual(
        llm.resolve_effort("anthropic/claude-opus-5-5", "claude-opus-5-5", "auto"),
        {"reasoning_effort": "max"},
    )
    # Verbatim _native_parts thought_signature preservation
    sig_part = gtypes.Part(
        function_call=gtypes.FunctionCall(name="bash", args={"command": "ls"}),
        thought_signature=b"RAW_SIG_BYTES",
    )
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "RUN"},
        {"role": "assistant", "content": None, "_native_parts": [sig_part]},
        {"role": "tool", "tool_call_id": "c1", "_tool_name": "bash", "content": "ok"},
    ]
    sys_i, contents = llm.messages_to_gemini_contents(msgs)
    self.assertEqual(sys_i, "SYS")
    self.assertEqual(len(contents), 3)
    self.assertEqual(contents[1].parts[0].thought_signature, b"RAW_SIG_BYTES")
    self.assertEqual(contents[2].parts[0].function_response.name, "bash")

  def test_verifier_classifiers(self) -> None:
    self.assertTrue(verifier.is_pass("PASS"))
    self.assertTrue(verifier.is_pass("  **PASS.**  "))
    self.assertFalse(verifier.is_pass("1. [BLOCKER] Wrong shear value"))
    self.assertTrue(verifier.has_blocker("1. [BLOCKER] Clash detected"))
    self.assertFalse(verifier.has_blocker("1. [MAJOR] Clarify assumption"))


class EndToEndProtocolTests(unittest.IsolatedAsyncioTestCase):

  async def _start_mock_openai(self, handler):
    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/v1"

  @staticmethod
  def _sse_response(chunks: list[dict]) -> web.Response:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return web.Response(text=body, content_type="text/event-stream")

  async def test_smoke_trivial_task_and_usage(self) -> None:
    call_idx = 0

    async def mock_llm(request: web.Request) -> web.Response:
      nonlocal call_idx
      call_idx += 1
      await request.json()
      if call_idx == 1:
        return self._sse_response([
            {
                "id": "c1",
                "choices": [{
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "tool_calls": [{
                            "index": 0,
                            "id": "tc1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {"path": "/app/hello.txt", "content": "HELLO\n"}
                                ),
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }],
            },
            {
                "id": "c1",
                "choices": [],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        ])
      return self._sse_response([
          {
              "id": "c2",
              "choices": [{
                  "index": 0,
                  "delta": {"role": "assistant", "content": "done"},
                  "finish_reason": "stop",
              }],
          },
          {
              "id": "c2",
              "choices": [],
              "usage": {"prompt_tokens": 120, "completion_tokens": 5},
          },
      ])

    runner, base_url = await self._start_mock_openai(mock_llm)
    files_written: dict[str, bytes] = {}
    usages: list[dict] = []
    done_msg: dict = {}

    async def solve_with_mock(session: taskbridge.Session) -> str:
      client = openai.AsyncOpenAI(base_url=base_url, api_key="test", max_retries=0)
      cfg = harness.Config(enable_recon=True, enable_verifier=True, use_native_gemini=False)
      return await harness.AegisHarness(session, config=cfg, client=client).run()

    os.environ["MODEL_NAME"] = "gemini-4-neon"
    os.environ["MODEL_API"] = "google-cloud/gemini-4-neon"

    async def handle_ws(ws):
      task = json.loads(await ws.recv())
      session = taskbridge.Session(ws, task)
      reader = asyncio.create_task(session._read())
      try:
        answer = await solve_with_mock(session)
        await session.send({"type": "done", "final_message": answer})
      finally:
        reader.cancel()

    try:
      async with websockets.serve(handle_ws, "127.0.0.1", 0) as srv:
        ws_port = srv.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws:
          await ws.send(json.dumps({
              "type": "task",
              "protocol": 1,
              "session": "s1",
              "instruction": "Create hello.txt with HELLO. Do not create any other files.",
              "workdir": "/app",
              "limits": {"agent_timeout_sec": 600, "exec_timeout_sec": 60},
              "mcp_servers": [],
          }))
          async for raw in ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "exec":
              await ws.send(json.dumps({
                  "type": "result",
                  "id": msg["id"],
                  "ok": True,
                  "exit_code": 0,
                  "output": json.dumps({
                      "roots": ["/app"],
                      "file_count": 0,
                      "total_bytes": 0,
                      "ext_counts": {},
                      "files": [],
                      "rev_hits": [],
                      "installed_pkgs": ["numpy"],
                      "installed_bins": ["python3"],
                  }),
              }))
            elif kind == "write_file":
              files_written[msg["path"]] = base64.b64decode(msg["content_b64"])
              await ws.send(json.dumps({
                  "type": "result",
                  "id": msg["id"],
                  "ok": True,
                  "size": len(files_written[msg["path"]]),
              }))
            elif kind == "usage":
              usages.append(msg)
            elif kind == "done":
              done_msg = msg
              break
    finally:
      await runner.cleanup()

    self.assertEqual(files_written.get("/app/hello.txt"), b"HELLO\n")
    self.assertEqual(done_msg.get("final_message"), "done")
    self.assertEqual(len(usages), 2)
    self.assertEqual(call_idx, 2)

  async def test_blinded_verifier_serve_python_and_400_fallback(self) -> None:
    pdf_bytes = make_sample_pdf()
    requests_seen: list[dict] = []
    call_idx = 0

    async def mock_llm(request: web.Request) -> web.Response:
      nonlocal call_idx
      body = await request.json()
      requests_seen.append(body)
      call_idx += 1

      # 1. Worker calls render_pdf (with grid_cell) -> attaches image
      if call_idx == 1:
        return self._sse_response([{
            "id": "m1",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0,
                        "id": "t1",
                        "type": "function",
                        "function": {
                            "name": "render_pdf",
                            "arguments": json.dumps({
                                "path": "/app/plan.pdf",
                                "pages": "1",
                                "grid_cell": "A1",
                            }),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }])

      # 2. Simulate text-only endpoint rejecting image_url with HTTP 400
      if call_idx == 2:
        return web.json_response(
            {"error": {"message": "image_url is not supported by this model"}},
            status=400,
        )

      # 3. Worker runs serve_python to compute with pint and write /app/out.txt
      if call_idx == 3:
        code = (
            "import aegis_eng\n"
            "u = aegis_eng.make_ureg()\n"
            "val = (15 * u.psf * 20 * u.ft).to(u.plf).magnitude\n"
            "open('out.txt', 'w').write(f'draft TBD shear={val:.0f} plf')\n"
            "print('computed', val)\n"
        )
        return self._sse_response([{
            "id": "m3",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0,
                        "id": "t2",
                        "type": "function",
                        "function": {
                            "name": "serve_python",
                            "arguments": json.dumps({
                                "code": code,
                                "output_files": {"out.txt": "/app/out.txt"},
                            }),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }])

      # 4. Worker finishes initial pass with a secret rationalization token
      if call_idx == 4:
        return self._sse_response([{
            "id": "m4",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "content": "SECRET_WORKER_EXCUSE: Wrote /app/out.txt",
                },
                "finish_reason": "stop",
            }],
        }])

      # 5. Blinded Verifier Round 1: must NOT see SECRET_WORKER_EXCUSE or write_file!
      if call_idx == 5:
        tool_names = {t["function"]["name"] for t in body.get("tools") or []}
        self.assertNotIn("write_file", tool_names)
        self.assertIn("audit_deliverable", tool_names)
        self.assertIn("serve_python", tool_names)
        prompt_dump = json.dumps(body["messages"])
        self.assertNotIn("SECRET_WORKER_EXCUSE", prompt_dump)
        return self._sse_response([{
            "id": "m5",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "content": "1. [BLOCKER] /app/out.txt contains placeholder TBD.",
                },
                "finish_reason": "stop",
            }],
        }])

      # 6. Warm Worker fixes /app/out.txt
      if call_idx == 6:
        return self._sse_response([{
            "id": "m6",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0,
                        "id": "t3",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps(
                                {"path": "/app/out.txt", "content": "20 GA deck shear=300 plf verified."}
                            ),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }])

      # 7. Worker gives updated summary
      if call_idx == 7:
        return self._sse_response([{
            "id": "m7",
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": "Fixed /app/out.txt: 300 plf verified."},
                "finish_reason": "stop",
            }],
        }])

      # 8. Blinded Verifier Round 2 replies PASS
      return self._sse_response([{
          "id": "m8",
          "choices": [{
              "index": 0,
              "delta": {"role": "assistant", "content": "PASS"},
              "finish_reason": "stop",
          }],
      }])

    runner, base_url = await self._start_mock_openai(mock_llm)
    fs: dict[str, bytes] = {"/app/plan.pdf": pdf_bytes}
    done_msg: dict = {}

    async def handle_ws(ws):
      task = json.loads(await ws.recv())
      session = taskbridge.Session(ws, task)
      reader = asyncio.create_task(session._read())
      try:
        client = openai.AsyncOpenAI(base_url=base_url, api_key="test", max_retries=0)
        cfg = harness.Config(
            enable_recon=True,
            enable_vision=True,
            enable_audit=True,
            enable_serve_tools=True,
            enable_verifier=True,
            blind_verifier=True,
            use_native_gemini=False,
            max_verify_rounds=2,
        )
        answer = await harness.AegisHarness(session, config=cfg, client=client).run()
        await session.send({"type": "done", "final_message": answer})
      finally:
        reader.cancel()

    try:
      async with websockets.serve(handle_ws, "127.0.0.1", 0) as srv:
        ws_port = srv.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws:
          await ws.send(json.dumps({
              "type": "task",
              "protocol": 1,
              "session": "s2",
              "instruction": "Design roof deck from /app/plan.pdf and deliver /app/out.txt.",
              "workdir": "/app",
              "limits": {"agent_timeout_sec": 3600, "exec_timeout_sec": 60},
              "mcp_servers": [],
          }))
          exec_count = 0
          async for raw in ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "exec":
              exec_count += 1
              if exec_count == 1:
                payload = {
                    "roots": ["/app"],
                    "file_count": 3,
                    "total_bytes": len(pdf_bytes),
                    "ext_counts": {".pdf": 3},
                    "files": [{"path": "/app/plan.pdf", "size": len(pdf_bytes), "ext": ".pdf"}],
                    "rev_hits": [],
                    "installed_pkgs": ["numpy"],
                    "installed_bins": ["python3"],
                }
              else:
                payload = {
                    "modified": [["/app/out.txt", len(fs.get("/app/out.txt", b"")), False]],
                    "contract_exists": False,
                }
              await ws.send(json.dumps({
                  "type": "result",
                  "id": msg["id"],
                  "ok": True,
                  "exit_code": 0,
                  "output": json.dumps(payload),
              }))
            elif kind == "read_file":
              data = fs.get(msg["path"])
              if data is None:
                await ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": False, "error": "missing"}))
              else:
                await ws.send(json.dumps({
                    "type": "result",
                    "id": msg["id"],
                    "ok": True,
                    "size": len(data),
                    "truncated": False,
                    "content_b64": base64.b64encode(data).decode(),
                }))
            elif kind == "write_file":
              fs[msg["path"]] = base64.b64decode(msg["content_b64"])
              await ws.send(json.dumps({
                  "type": "result",
                  "id": msg["id"],
                  "ok": True,
                  "size": len(fs[msg["path"]]),
              }))
            elif kind == "done":
              done_msg = msg
              break
    finally:
      await runner.cleanup()

    self.assertEqual(fs["/app/out.txt"], b"20 GA deck shear=300 plf verified.")
    self.assertEqual(done_msg.get("final_message"), "Fixed /app/out.txt: 300 plf verified.")
    self.assertEqual(call_idx, 8)


if __name__ == "__main__":
  unittest.main()
