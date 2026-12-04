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

"""Unit and end-to-end WebSocket protocol tests for Aegis-PLE."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import pathlib
import sys
import types
import unittest
import zipfile
from aiohttp import web
import docx
import pymupdf
import openai
import openpyxl
from PIL import Image
import websockets

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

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
  page1.draw_rect(pymupdf.Rect(50, 50, 300, 150), color=(0, 0, 1), width=2)
  page2 = doc.new_page(width=612, height=792)
  page2.insert_text((72, 72), "SHEET S-102: SHEAR WALL SCHEDULE")
  data = doc.tobytes()
  doc.close()
  return data


def make_sample_xlsx(with_error: bool = True) -> bytes:
  wb = openpyxl.Workbook()
  ws = wb.active
  ws.title = "Calcs"
  ws["A1"] = 10
  ws["A2"] = 20
  ws["A3"] = "=SUM(A1:A2)"  # uncached formula until LibreOffice saves it
  if with_error:
    ws["B1"] = "#DIV/0!"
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


class UnitTests(unittest.TestCase):

  def test_audit_xlsx_catches_errors_and_uncached(self) -> None:
    report = "\n".join(tools.audit_bytes("calc.xlsx", make_sample_xlsx(True)))
    self.assertIn("FAIL: Excel formula errors", report)
    self.assertIn("Calcs!B1=#DIV/0!", report)
    self.assertIn("WARN: 1/1 formula cell(s) have no cached", report)

  def test_audit_docx_catches_placeholders(self) -> None:
    report = "\n".join(
        tools.audit_bytes("memo.docx", make_sample_docx("Final value is TBD."))
    )
    self.assertIn("WARN: placeholder text", report)
    self.assertIn("TBD", report)

  def test_audit_zip_recurses_and_flags_bad_python(self) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
      zf.writestr("meta.json", '{"ok": true}')
      zf.writestr("broken.py", "def bad(:\n  pass\n")
    report = "\n".join(tools.audit_bytes("submission.zip", buf.getvalue()))
    self.assertIn("ZIP OK: 2 files", report)
    self.assertIn("[meta.json] JSON OK", report)
    self.assertIn("FAIL: Python SyntaxError", report)

  def test_audit_pdf_and_ifc(self) -> None:
    pdf_rep = "\n".join(tools.audit_bytes("plan.pdf", make_sample_pdf()))
    self.assertIn("PDF OK: 2 page(s)", pdf_rep)
    ifc_bad = "\n".join(tools.audit_bytes("model.ifc", b"ISO-10303-21;\n#1=A;"))
    self.assertIn("FAIL: IFC missing END-ISO-10303-21", ifc_bad)

  def test_encode_image_downscales(self) -> None:
    mime, b64, (w, h) = tools.encode_image_bytes(make_sample_png(2400, 1600), max_dim=1024)
    self.assertEqual(mime, "image/png")
    self.assertEqual((w, h), (1024, 682))
    self.assertGreater(len(b64), 100)

  def test_parse_page_spec(self) -> None:
    self.assertEqual(tools.parse_page_spec("1,3-5", 10), [0, 2, 3, 4])
    self.assertEqual(tools.parse_page_spec("1-10", 10), [0, 1, 2, 3])

  def test_resolve_effort_gateway_defaults(self) -> None:
    self.assertEqual(
        llm.resolve_effort("google-cloud/gemini-4-neon", "gemini-4-neon", "auto"),
        {},
    )
    self.assertEqual(
        llm.resolve_effort("anthropic/claude-opus-5-5", "claude-opus-5-5", "auto"),
        {"reasoning_effort": "max"},
    )
    self.assertEqual(
        llm.resolve_effort("google-cloud/gemini-4-neon", "gemini-4-neon", "medium"),
        {"reasoning_effort": "medium"},
    )

  def test_marked_claude_cache_breakpoints(self) -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "user", "content": [{"type": "text", "text": "img note"}]},
    ]
    out = llm.marked(msgs, cache_mark=True)
    self.assertEqual(out[0]["content"][0]["cache_control"], {"type": "ephemeral"})
    self.assertEqual(out[2]["content"][-1]["cache_control"], {"type": "ephemeral"})
    self.assertEqual(llm.marked(msgs, cache_mark=False), msgs)

  def test_reply_preserves_gemini_thought_signature(self) -> None:
    reply = llm.Reply()
    part = types.SimpleNamespace(
        index=0,
        id="call_1",
        type="function",
        function=types.SimpleNamespace(
            name="bash", arguments='{"command":"ls"}', model_extra={}
        ),
        model_extra={"extra_content": {"google": {"thought_signature": "SIG123"}}},
    )
    reply.add_call(part)
    msg = reply.message()
    self.assertEqual(
        msg["tool_calls"][0]["extra_content"]["google"]["thought_signature"],
        "SIG123",
    )

  def test_verifier_is_pass(self) -> None:
    self.assertTrue(verifier.is_pass("PASS"))
    self.assertTrue(verifier.is_pass("  **PASS.**  "))
    self.assertFalse(verifier.is_pass("1. [BLOCKER] Wrong shear value"))

  def test_evict_and_strip_images(self) -> None:
    msgs = [
        llm.make_image_message([tools.PendingImage(f"img{i}", "image/png", "AA==")])
        for i in range(8)
    ]
    evicted = llm.evict_excess_images(msgs, max_images=3)
    self.assertEqual(evicted, 5)
    self.assertTrue(llm.strip_all_images(msgs))
    self.assertFalse(llm.strip_all_images(msgs))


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
      cfg = harness.Config(enable_recon=True, enable_verifier=True)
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
              # Empty workspace recon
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
    self.assertEqual(call_idx, 2)  # Verifier cleanly skipped on trivial task

  async def test_verifier_fix_loop_vision_and_400_fallback(self) -> None:
    pdf_bytes = make_sample_pdf()
    requests_seen: list[dict] = []
    call_idx = 0

    async def mock_llm(request: web.Request) -> web.Response:
      nonlocal call_idx
      body = await request.json()
      requests_seen.append(body)
      call_idx += 1

      # 1. Worker calls render_pdf -> attaches image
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
                            "arguments": json.dumps({"path": "/app/plan.pdf", "pages": "1"}),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }])

      # 2. Simulate endpoint rejecting image_url with HTTP 400 -> harness strips images & retries!
      if call_idx == 2:
        has_img = any(
            isinstance(m.get("content"), list)
            and any(b.get("type") == "image_url" for b in m["content"])
            for m in body["messages"]
        )
        self.assertTrue(has_img)
        return web.json_response(
            {"error": {"message": "image_url is not supported by this model"}},
            status=400,
        )

      # 3. Retried worker turn after image strip -> writes initial draft
      if call_idx == 3:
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
                            "name": "write_file",
                            "arguments": json.dumps(
                                {"path": "/app/out.txt", "content": "draft TBD"}
                            ),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }])

      # 4. Worker finishes initial pass
      if call_idx == 4:
        return self._sse_response([{
            "id": "m4",
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": "Wrote /app/out.txt (draft)"},
                "finish_reason": "stop",
            }],
        }])

      # 5. Verifier Round 1 attempts write_file (blocked!) -> should only have read-only tools
      if call_idx == 5:
        tool_names = {t["function"]["name"] for t in body.get("tools") or []}
        self.assertNotIn("write_file", tool_names)
        self.assertIn("audit_deliverable", tool_names)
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
                                {"path": "/app/out.txt", "content": "20 GA deck verified."}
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
                "delta": {"role": "assistant", "content": "Fixed /app/out.txt: 20 GA deck."},
                "finish_reason": "stop",
            }],
        }])

      # 8. Verifier Round 2 replies PASS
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
            enable_verifier=True,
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
                      "file_count": 3,
                      "total_bytes": len(pdf_bytes),
                      "ext_counts": {".pdf": 3},
                      "files": [{"path": "/app/plan.pdf", "size": len(pdf_bytes), "ext": ".pdf"}],
                      "rev_hits": [],
                      "installed_pkgs": ["numpy"],
                      "installed_bins": ["python3"],
                  }),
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

    self.assertEqual(fs["/app/out.txt"], b"20 GA deck verified.")
    self.assertEqual(done_msg.get("final_message"), "Fixed /app/out.txt: 20 GA deck.")
    self.assertEqual(call_idx, 8)


if __name__ == "__main__":
  unittest.main()
