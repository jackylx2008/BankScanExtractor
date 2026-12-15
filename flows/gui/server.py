"""仅绑定回环地址的本地页面/API 服务。"""
from __future__ import annotations

import json
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from flows.modules.pdf_source import page_count, render_page
from flows.workflows.scan import ScanWorkflow
from logging_config import get_logger

logger = get_logger(__name__)
ASSETS = Path(__file__).parent / "assets"


class LocalHTTPServer(ThreadingHTTPServer):
    # Windows 的 SO_REUSEADDR 可能让两个应用同时绑定同一端口，必须独占。
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def create_server(workflow: ScanWorkflow, port: int = 8765) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)
    repo = workflow.repo

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, data, mime="application/json; charset=utf-8", filename=None):
            if isinstance(data, (dict, list)):
                data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            elif isinstance(data, str):
                data = data.encode()
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            try:
                self.end_headers()
                self.wfile.write(data)
            except ConnectionError:
                pass

        def authorize(self, api: bool) -> bool:
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self.send(403, {"error": "无效的本地访问地址"})
                return False
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                self.send(403, {"error": "不允许跨站访问"})
                return False
            if api and not secrets.compare_digest(self.headers.get("X-Workbench-Token", ""), token):
                self.send(403, {"error": "请从本应用页面访问"})
                return False
            return True

        def do_GET(self):
            url = urlparse(self.path)
            if not self.authorize(url.path.startswith("/api/")):
                return
            try:
                query = parse_qs(url.query)
                if url.path in ("/", "/index.html"):
                    self.send(200, (ASSETS / "index.html").read_text(encoding="utf-8").replace("__API_TOKEN__", token), "text/html; charset=utf-8")
                elif url.path in ("/app.js", "/style.css"):
                    self.send(200, (ASSETS / url.path[1:]).read_bytes(), "text/javascript; charset=utf-8" if url.path.endswith(".js") else "text/css; charset=utf-8")
                elif url.path == "/api/status":
                    self.send(200, workflow.status())
                elif url.path == "/api/ai":
                    self.send(200, workflow.ai.status())
                elif url.path == "/api/data":
                    with repo.lock:
                        data = {"transactions": repo.of_type("transaction"), "pages": repo.of_type("page"),
                                "links": repo.links(), "processing": repo.of_type("file"),
                                "events": repo.of_type("event")[-50:], "corrections": repo.of_type("correction")[-100:],
                                "export_warning": repo.export_error}
                    data.update(workflow.inventory())
                    self.send(200, data)
                elif url.path == "/api/page":
                    path = workflow.source_path(query.get("file_id", [""])[0])
                    number = int(query.get("page", ["1"])[0])
                    if number < 1 or number > page_count(path):
                        raise ValueError("页码超出范围")
                    rotation = int(query.get("rotation", ["0"])[0])
                    self.send(200, render_page(path, number, 200, 3800, rotation), "image/png")
                elif url.path == "/api/download":
                    name = query.get("name", ["transactions"])[0]
                    if name not in ("transactions", "processing", "transfer_links", "corrections", "pages", "events"):
                        raise ValueError("无效的导出类型")
                    with repo.lock:
                        repo._export(strict=True)
                        content = (repo.directory / (name + ".jsonl")).read_bytes()
                    self.send(200, content, "application/x-ndjson; charset=utf-8", name + ".jsonl")
                else:
                    self.send(404, {"error": "地址不存在"})
            except (ValueError, KeyError) as exc:
                self.send(400, {"error": str(exc)})
            except Exception:
                logger.error("读取页面或数据失败")
                self.send(500, {"error": "读取失败，请检查原文件和输出目录是否可访问"})

        def do_POST(self):
            if not self.authorize(True):
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 100_000:
                    raise ValueError("请求过大")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("请求格式错误")
                if self.path == "/api/start":
                    workflow.start()
                elif self.path == "/api/stop":
                    workflow.stop()
                elif self.path == "/api/edit":
                    self.send(200, repo.edit(body["transaction_id"], body["changes"], int(body["revision"]), body.get("verified") is True))
                    return
                elif self.path == "/api/add":
                    file_id, number = body["file_id"], int(body["page_number"])
                    path = workflow.source_path(file_id)
                    file = next(f for f in workflow.inventory()["files"] if f["file_id"] == file_id)
                    if number < 1 or number > page_count(path):
                        raise ValueError("页码超出范围")
                    self.send(200, repo.add_manual(file, number))
                    return
                elif self.path == "/api/exclude":
                    self.send(200, repo.exclude(body["transaction_id"], int(body["revision"]), body.get("excluded") is True))
                    return
                elif self.path == "/api/link":
                    repo.decide_link(body["link_id"], body["status"])
                elif self.path == "/api/shutdown":
                    workflow.stop()
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                else:
                    self.send(404, {"error": "地址不存在"})
                    return
                self.send(200, {"ok": True})
            except (ValueError, KeyError, TypeError) as exc:
                self.send(400, {"error": str(exc)})
            except Exception:
                logger.error("本地操作保存失败")
                self.send(500, {"error": "操作失败，请检查输出目录的写入权限"})

    try:
        server = LocalHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        logger.warning("配置端口不可用，自动选择空闲端口")
        server = LocalHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    return server
