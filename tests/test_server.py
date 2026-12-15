"""End-to-end verification tests for the ChatGPT Clone HTTP/SSE server."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class ServerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [sys.executable, "app.py", "--host", "127.0.0.1", "--port", str(cls.port)],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with DIRECT_OPENER.open(f"{cls.base}/api/health", timeout=1) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("Server failed to start within 10s")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def _req(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        with DIRECT_OPENER.open(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_pages_served(self) -> None:
        for path, needle in [
            ("/", "ChatGPT"),
            ("/static/css/chatgpt.css", "--bg-main"),
            ("/static/js/app.js", "toggleModelsPopover"),
            ("/static/js/markdown.js", "renderMarkdown"),
        ]:
            with DIRECT_OPENER.open(f"{self.base}{path}", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                text = resp.read().decode("utf-8")
                self.assertIn(needle, text)

    def test_models_and_connectors_and_settings(self) -> None:
        status, models = self._req("/api/models")
        self.assertEqual(status, 200)
        self.assertIn("providers", models)
        self.assertIn("models", models)
        self.assertGreaterEqual(len(models["providers"]), 4)

        status, conn = self._req("/api/connectors")
        self.assertEqual(status, 200)
        ids = {c["id"] for c in conn["connectors"]}
        self.assertTrue({"web_search", "files_rag", "sandbox_terminal", "browser_agent"}.issubset(ids))

        # Toggle web_search on then restore off
        st2, updated = self._req("/api/connectors/web_search", method="PATCH", body={"enabled": True})
        self.assertEqual(st2, 200)
        self.assertTrue(updated["enabled"])
        self._req("/api/connectors/web_search", method="PATCH", body={"enabled": False})

    def test_file_upload_chat_and_sse_demo_stream(self) -> None:
        # 1. Upload a sample document
        st_up, rec = self._req(
            "/api/files/upload",
            method="POST",
            body={
                "filename": "architecture_note.md",
                "mime_type": "text/markdown",
                "content": "RTX 5060 has 8 GB VRAM. Orchestrator uses Qwen3-8B Q4_K_M.",
            },
        )
        self.assertEqual(st_up, 201)
        file_id = rec["id"]

        # 2. Stream a chat using demo mode + files_rag connector
        req = urllib.request.Request(
            f"{self.base}/api/chat/stream",
            data=json.dumps(
                {
                    "prompt": "How much VRAM does RTX 5060 have?",
                    "model": "local-ui-preview",
                    "provider": "demo",
                    "connectors": ["files_rag"],
                    "file_ids": [file_id],
                    "temporary": False,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with DIRECT_OPENER.open(req, timeout=15) as resp:
            self.assertEqual(resp.status, 200)
            sse_raw = resp.read().decode("utf-8")

        self.assertIn("event: meta", sse_raw)
        self.assertIn("event: step", sse_raw)
        self.assertIn("event: content_delta", sse_raw)
        self.assertIn("event: done", sse_raw)

        # Extract chat_id from meta event and verify persistence + cleanup
        chat_id = None
        for block in sse_raw.split("\n\n"):
            if block.startswith("event: meta"):
                data_line = block.splitlines()[1][5:].strip()
                chat_id = json.loads(data_line)["chat_id"]
                break
        self.assertIsNotNone(chat_id)

        st_chat, chat_obj = self._req(f"/api/chats/{chat_id}")
        self.assertEqual(st_chat, 200)
        self.assertEqual(len(chat_obj["messages"]), 2)
        self.assertTrue(len(chat_obj["messages"][1]["citations"]) >= 1)

        # Clean up test records so workspace starts pristine
        self._req(f"/api/chats/{chat_id}", method="DELETE")
        self._req(f"/api/files/{file_id}", method="DELETE")

    def test_local_ollama_discovery_and_streaming(self) -> None:
        class MockOllamaHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/api/tags":
                    body = json.dumps({
                        "models": [{
                            "name": "qwen3:8b",
                            "size": 5200000000,
                            "details": {
                                "parameter_size": "8.2B",
                                "quantization_level": "Q4_K_M",
                                "family": "qwen3",
                            },
                        }]
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/api/ps":
                    body = json.dumps({
                        "models": [{"name": "qwen3:8b", "size_vram": 5100000000}]
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                if self.path == "/api/chat":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.end_headers()
                    chunks = [
                        {"message": {"role": "assistant", "content": "<think>Checking budget"}, "done": False},
                        {"message": {"role": "assistant", "content": "</think>Hello from qwen3:8b!"}, "done": False},
                        {"message": {"role": "assistant", "content": ""}, "done": True},
                    ]
                    for c in chunks:
                        self.wfile.write((json.dumps(c) + "\n").encode("utf-8"))
                    self.wfile.flush()
                else:
                    self.send_response(404)
                    self.end_headers()

        mock_port = _free_port()
        mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), MockOllamaHandler)
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()

        _, orig_settings = self._req("/api/settings")
        try:
            self._req("/api/settings", method="PATCH", body={"ollama_url": f"http://127.0.0.1:{mock_port}"})
            st, disc = self._req("/api/models")
            self.assertEqual(st, 200)
            qwen = [m for m in disc["models"] if m["name"] == "qwen3:8b"]
            self.assertEqual(len(qwen), 1)
            self.assertTrue(qwen[0]["loaded_in_vram"])
            self.assertEqual(qwen[0]["quantization"], "Q4_K_M")

            req = urllib.request.Request(
                f"{self.base}/api/chat/stream",
                data=json.dumps({
                    "prompt": "Say hello",
                    "model": "qwen3:8b",
                    "provider": "ollama",
                    "endpoint": f"http://127.0.0.1:{mock_port}",
                    "connectors": [],
                    "temporary": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with DIRECT_OPENER.open(req, timeout=10) as resp:
                sse = resp.read().decode("utf-8")
            thinking_parts = []
            content_parts = []
            for block in sse.split("\n\n"):
                lines = block.strip().splitlines()
                if len(lines) >= 2 and lines[0].startswith("event:") and lines[1].startswith("data:"):
                    ev = lines[0][6:].strip()
                    payload = json.loads(lines[1][5:].strip())
                    if ev == "thinking_delta":
                        thinking_parts.append(payload["delta"])
                    elif ev == "content_delta":
                        content_parts.append(payload["delta"])
            self.assertEqual("".join(thinking_parts), "Checking budget")
            self.assertEqual("".join(content_parts), "Hello from qwen3:8b!")
        finally:
            self._req("/api/settings", method="PATCH", body={"ollama_url": orig_settings.get("ollama_url", "http://127.0.0.1:11434")})
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_sandbox_connector_and_openai_compat_discovery(self) -> None:
        class MockLlamaCppHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({
                        "data": [{"id": "Qwen3-4B-Q4_K_M", "owned_by": "llamacpp"}]
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                if self.path == "/v1/chat/completions":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = [
                        {"choices": [{"delta": {"content": "Sandbox check passed."}}]},
                    ]
                    for c in chunks:
                        self.wfile.write(f"data: {json.dumps(c)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    self.send_response(404)
                    self.end_headers()

        mock_port = _free_port()
        mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), MockLlamaCppHandler)
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()

        _, orig_settings = self._req("/api/settings")
        try:
            self._req("/api/settings", method="PATCH", body={"llamacpp_url": f"http://127.0.0.1:{mock_port}"})
            st, disc = self._req("/api/models")
            self.assertEqual(st, 200)
            llama_models = [m for m in disc["models"] if m["provider"] == "llamacpp"]
            self.assertEqual(len(llama_models), 1)
            self.assertEqual(llama_models[0]["name"], "Qwen3-4B-Q4_K_M")

            req = urllib.request.Request(
                f"{self.base}/api/chat/stream",
                data=json.dumps({
                    "prompt": "/run python --version",
                    "model": "Qwen3-4B-Q4_K_M",
                    "provider": "llamacpp",
                    "endpoint": f"http://127.0.0.1:{mock_port}",
                    "connectors": ["sandbox_terminal"],
                    "temporary": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with DIRECT_OPENER.open(req, timeout=15) as resp:
                sse = resp.read().decode("utf-8")
            self.assertIn("Executed `python --version` (exit 0)", sse)
            content_parts = []
            for block in sse.split("\n\n"):
                lines = block.strip().splitlines()
                if len(lines) >= 2 and lines[0].startswith("event:") and lines[1].startswith("data:"):
                    if lines[0][6:].strip() == "content_delta":
                        content_parts.append(json.loads(lines[1][5:].strip())["delta"])
            self.assertEqual("".join(content_parts), "Sandbox check passed.")

            # Also verify interactive Permission Approval Gate for workspace-write command
            req_write = urllib.request.Request(
                f"{self.base}/api/chat/stream",
                data=json.dumps({
                    "prompt": "/run mkdir approved_dir_test",
                    "model": "Qwen3-4B-Q4_K_M",
                    "provider": "llamacpp",
                    "endpoint": f"http://127.0.0.1:{mock_port}",
                    "connectors": ["sandbox_terminal"],
                    "temporary": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with DIRECT_OPENER.open(req_write, timeout=15) as resp:
                seen_approval = False
                lines_acc: list[str] = []
                cur_event = ""
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    lines_acc.append(line)
                    if line.startswith("event:"):
                        cur_event = line[6:].strip()
                    elif line.startswith("data:") and cur_event == "approval_request":
                        payload = json.loads(line[5:].strip())
                        seen_approval = True
                        self.assertEqual(payload["tier"], "workspace-write")
                        self._req(f"/api/runs/{payload['run_id']}/approve", method="POST", body={"approved": True})
                sse_write = "\n".join(lines_acc)
            self.assertTrue(seen_approval)
            self.assertIn("Executed `mkdir approved_dir_test` (exit 0)", sse_write)
            test_dir = ROOT / "sandbox_workspace" / "approved_dir_test"
            if test_dir.exists():
                test_dir.rmdir()
        finally:
            self._req("/api/settings", method="PATCH", body={"llamacpp_url": orig_settings.get("llamacpp_url", "http://127.0.0.1:8080")})
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_xalgv_backend_full_integration(self) -> None:
        import base64

        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        received_runs: list[dict] = []

        class MockXalgvHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/api/models":
                    body = json.dumps({
                        "models": ["qwen3.5:9b", "qwen3:8b"],
                        "default_model": "qwen3.5:9b",
                        "suggested_model": "qwen3.5:9b",
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/api/artifact"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(tiny_png)))
                    self.end_headers()
                    self.wfile.write(tiny_png)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                received_runs.append(payload)
                if self.path == "/api/run":
                    body = json.dumps({
                        "run_id": "xalgv-test-001",
                        "status": "completed",
                        "summary": "Inspected screenshot via XALGV.",
                        "model": payload.get("model") or "qwen3.5:9b",
                        "task_verification": "passed",
                        "plan": ["Inspect uploaded image", "Summarize findings"],
                        "steps": [
                            {
                                "index": 1,
                                "type": "tool_call",
                                "tool": "image_question",
                                "success": True,
                                "output": "1x1 pixel image verified.",
                                "error": None,
                            }
                        ],
                        "artifacts": ["/workspace/evidence/mock_shot.png"],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        mock_port = _free_port()
        mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), MockXalgvHandler)
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()

        _, orig_settings = self._req("/api/settings")
        try:
            self._req("/api/settings", method="PATCH", body={"xalgv_url": f"http://127.0.0.1:{mock_port}"})

            # 1. XALGV status + workspace + runs endpoints
            st_x, x_stat = self._req("/api/xalgv/status")
            self.assertEqual(st_x, 200)
            self.assertTrue(x_stat["repo_found"])
            self.assertTrue(x_stat["ui"]["online"])

            st_ws, x_ws = self._req("/api/xalgv/workspace")
            self.assertEqual(st_ws, 200)
            self.assertIn("files", x_ws)

            st_runs, x_runs = self._req("/api/xalgv/runs")
            self.assertEqual(st_runs, 200)
            self.assertIn("runs", x_runs)

            # 2. Models endpoint exposes XALGV models
            st_m, m_data = self._req("/api/models")
            self.assertEqual(st_m, 200)
            self.assertTrue(m_data["xalgv_online"])
            names = {m["name"] for m in m_data["models"]}
            self.assertIn("qwen3.5:9b", names)

            # 3. Upload a PNG image and run through XALGV via /api/chat/stream
            st_up, file_rec = self._req(
                "/api/files/upload",
                method="POST",
                body={
                    "filename": "shot.png",
                    "mime_type": "image/png",
                    "content_base64": base64.b64encode(tiny_png).decode("ascii"),
                },
            )
            self.assertEqual(st_up, 201)
            fid = file_rec["id"]

            req = urllib.request.Request(
                f"{self.base}/api/chat/stream",
                data=json.dumps({
                    "prompt": "Describe the attached image.",
                    "model": "qwen3.5:9b",
                    "provider": "xalgv",
                    "execution_mode": "xalgv",
                    "connectors": ["vision"],
                    "file_ids": [fid],
                    "temporary": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with DIRECT_OPENER.open(req, timeout=15) as resp:
                sse = resp.read().decode("utf-8")

            self.assertEqual(len(received_runs), 1)
            self.assertIsNotNone(received_runs[0]["image_base64"])
            self.assertIn("Inspected screenshot via XALGV.", sse)
            self.assertIn("/api/xalgv/artifact?path=", sse)
            self.assertIn('"task_verification": "passed"', sse)

            # 4. Artifact proxy serves image cleanly
            with DIRECT_OPENER.open(f"{self.base}/api/xalgv/artifact?path=/workspace/evidence/mock_shot.png", timeout=5) as aresp:
                self.assertEqual(aresp.status, 200)
                self.assertEqual(aresp.read(), tiny_png)

            self._req(f"/api/files/{fid}", method="DELETE")
        finally:
            self._req("/api/settings", method="PATCH", body={"xalgv_url": orig_settings.get("xalgv_url", "http://127.0.0.1:7860")})
            mock_srv.shutdown()
            mock_srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
