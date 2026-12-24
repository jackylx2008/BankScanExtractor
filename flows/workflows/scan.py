"""文件扫描、逐页识别、增量恢复与取消。"""
from __future__ import annotations

import copy
import threading

from flows.context import AppContext
from flows.modules.local_ai import Cancelled, LocalAI, RECOGNITION_VERSION, parse_response
from flows.modules.pdf_source import SCAN_INDEX, discover, page_count, render_page
from flows.modules.storage import atomic_json, now
from flows.modules.transactions import normalize
from logging_config import get_logger

logger = get_logger(__name__)


class ScanWorkflow:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.repo = ctx.repository
        self.ai = LocalAI(ctx.settings)
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.thread = None
        self.state = {"running": False, "phase": "idle", "message": "准备就绪", "completed": 0,
                      "total": 0, "current_file": "", "current_page": 0, "errors": 0, "skipped": 0}

    def status(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.state)

    def update(self, **kwargs) -> None:
        with self.lock:
            self.state.update(kwargs)

    def _directory(self) -> tuple[list[dict], list[str], dict, set[str]]:
        settings = self.ctx.settings
        files, ignored = discover(settings.input_dir, settings.scan.get("source_files"))
        known, reviewed = self._sync_index(files)
        return files, ignored, known, reviewed

    def _sync_index(self, files: list[dict]) -> tuple[dict, set[str]]:
        with self.repo.lock:
            known = {r["file_id"]: r for r in self.repo.of_type("file")}
            reviewed = self.repo.reviewed_file_ids()
            entries = []
            for file in files:
                key = file["file_id"]
                entries.append({"name": file["name"], "sha256": key,
                                "scanned": key in reviewed or known.get(key, {}).get("status") == "done",
                                "human_reviewed": key in reviewed})
            atomic_json(self.ctx.settings.input_dir / SCAN_INDEX, {"files": entries})
        return known, reviewed

    def inventory(self) -> dict:
        files, ignored, known, reviewed = self._directory()
        warning_pages = {(p["file_id"], p["page_number"]) for p in self.repo.of_type("page") if p.get("warnings")}
        warning_pages.update((r["file_id"], r["page_number"]) for r in self.repo.of_type("transaction") if r.get("warnings"))
        seen = set()
        items = []
        for file in files:
            duplicate = file["file_id"] in seen
            seen.add(file["file_id"])
            old = known.get(file["file_id"], {})
            checked = file["file_id"] in reviewed
            try:
                count = old.get("page_count") or page_count(file["path"])
                error = old.get("error", "")
            except Exception:
                count, error = 0, "PDF 无法打开或已加密"
            items.append({k: v for k, v in file.items() if k != "path"} | {
                "status": "duplicate" if duplicate else "done" if checked else old.get("status", "new"),
                "human_reviewed": checked, "scanned": checked or old.get("status") == "done",
                "page_count": count, "done_pages": count if checked else old.get("done_pages", 0), "error": error,
                "warning_pages": sum(key[0] == file["file_id"] for key in warning_pages)})
        return {"files": items, "ignored": ignored}

    def source_path(self, file_id: str):
        if len(file_id) != 64:
            raise KeyError("文件标识错误")
        # 只返回经过文件名筛选且内容 hash 仍匹配的当前输入，不能经 HTTP 访问任意路径。
        file = next((f for f in discover(self.ctx.settings.input_dir, self.ctx.settings.scan.get("source_files"))[0] if f["file_id"] == file_id), None)
        if file is None:
            raise KeyError("原 PDF 已移动或内容已改变")
        return file["path"]

    def start(self, file_id: str | None = None) -> None:
        if file_id is not None and (not isinstance(file_id, str) or len(file_id) != 64):
            raise ValueError("无效的 PDF 标识")
        with self.lock:
            if self.state["running"]:
                raise ValueError("识别任务正在运行")
            self.cancel.clear()
            self.state.update(running=True, phase="preparing", message="正在扫描目标目录", errors=0,
                              completed=0, total=0, skipped=0, current_file="", current_page=0)
            self.thread = threading.Thread(target=self.run, args=(file_id,), name="pdf-scan", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self.cancel.set()
        if self.status()["running"]:
            self.update(message="正在停止；当前 AI 请求返回后停止，已完成页已保存")

    def run(self, file_id: str | None = None) -> None:
        try:
            directory_files, ignored, known, reviewed = self._directory()
            files = directory_files
            if file_id is not None:
                files = [f for f in files if f["file_id"] == file_id]
                if not files:
                    raise ValueError("所选 PDF 已移动或内容已改变，请刷新文件列表")
            self.repo.event(action="scan_started", selected=len(files), ignored=ignored)
            seen, pending = set(), []
            skipped = 0
            for file in files:
                old = known.get(file["file_id"], {})
                if (file["file_id"] in seen or file["file_id"] in reviewed or old.get("merged_source")
                        or (old.get("status") == "done" and old.get("recognition_version") == RECOGNITION_VERSION)):
                    skipped += 1
                    self.repo.event(action="duplicate_skipped", file_id=file["file_id"], name=file["name"])
                    continue
                seen.add(file["file_id"])
                try:
                    file["page_count"] = page_count(file["path"])
                    pending.append(file)
                except Exception:
                    self.repo.upsert({"type": "file", **{k: v for k, v in file.items() if k != "path"},
                                      "status": "failed", "error": "PDF 无法打开或已加密", "at": now()}, "file_id")
                    self.update(errors=self.status()["errors"] + 1)
            protected = {(r["file_id"], r["page_number"]) for r in self.repo.of_type("transaction")
                         if r["revision"] > 0 or r["review_status"] != "pending" or r.get("objection_revision", 0) > 0 or r.get("explanation_revision", 0) > 0 or r.get("raw_record", {}).get("manual_entry")}
            done = {(p["file_id"], p["page_number"]) for p in self.repo.of_type("page") if p["status"] == "done"
                    and (p.get("recognition_version") == RECOGNITION_VERSION or (p["file_id"], p["page_number"]) in protected)}
            cached = {(p["file_id"], p["page_number"]): p.get("raw_response", "")
                      for p in self.repo.of_type("page") if p["status"] == "failed" and p.get("recognition_version") == RECOGNITION_VERSION}
            total = sum(f["page_count"] for f in pending)
            completed = sum((f["file_id"], p) in done for f in pending for p in range(1, f["page_count"] + 1))
            self.update(total=total, completed=completed, skipped=skipped)
            if pending and completed < total:
                self.update(phase="starting_ai", message="正在连接或启动本地视觉模型")
                self.ai.ensure_ready(self.cancel)
            for file in pending:
                if self.cancel.is_set():
                    raise Cancelled()
                record = {"type": "file", **{k: v for k, v in file.items() if k != "path"},
                          "status": "processing", "at": now(), "done_pages": 0, "error": "", "recognition_version": RECOGNITION_VERSION}
                self.repo.upsert(record, "file_id")
                for number in range(1, file["page_count"] + 1):
                    if self.cancel.is_set():
                        record.update(status="partial", at=now())
                        self.repo.upsert(record, "file_id")
                        raise Cancelled()
                    if (file["file_id"], number) in done:
                        record["done_pages"] += 1
                        continue
                    self.update(phase="recognizing", current_file=file["name"], current_page=number,
                                message=f"正在识别第 {number}/{file['page_count']} 页")
                    error = ""
                    error_raw = ""
                    for attempt in range(int(self.ctx.settings.scan.get("retries", 1)) + 1):
                        if self.cancel.is_set():
                            raise Cancelled()
                        try:
                            raw_text = cached.pop((file["file_id"], number), "")
                            data = None
                            if raw_text:
                                try:
                                    data = parse_response(raw_text)
                                except (ValueError, TypeError):
                                    pass
                            if data is None:
                                png = render_page(file["path"], number, int(self.ctx.settings.scan["dpi"]),
                                                  int(self.ctx.settings.scan["max_image_side"]))
                                data, raw_text = self.ai.recognize(png)
                            if self.cancel.is_set():
                                raise Cancelled()
                            rows = [normalize(raw, file, number, i + 1, float(self.ctx.settings.scan["confidence_threshold"]))
                                    for i, raw in enumerate(data["transactions"])]
                            for row in rows:
                                row["recognition_warnings"] += [str(w) for w in data.get("warnings", [])]
                                row["warnings"] = sorted(set(row["warnings"] + row["recognition_warnings"]))
                            self.repo.save_page(file["file_id"], number, rows, status="done", page_type=data["page_type"],
                                                declared_row_count=data["declared_row_count"], raw_response=raw_text,
                                                extracted_row_count=len(rows), warnings=data.get("warnings", []),
                                                recognition_version=RECOGNITION_VERSION)
                            record["done_pages"] += 1
                            self.update(completed=self.status()["completed"] + 1)
                            error = ""
                            break
                        except Cancelled:
                            raise
                        except Exception as exc:
                            error_raw = getattr(exc, "raw_response", "")
                            error = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else "本页解析或写入失败，请检查本地服务与输出目录"
                            logger.warning("页面识别失败：第 %s 页，尝试 %s，%s", number, attempt + 1, error)
                            if self.cancel.wait(1):
                                raise Cancelled()
                    if error:
                        self.repo.save_page(file["file_id"], number, [], status="failed", error=error, raw_response=error_raw,
                                            recognition_version=RECOGNITION_VERSION)
                        self.update(errors=self.status()["errors"] + 1)
                    self.repo.upsert(record, "file_id")
                record.update(status="done" if record["done_pages"] == file["page_count"] else "partial", at=now())
                self.repo.upsert(record, "file_id")
                self._sync_index(directory_files)
            errors = self.status()["errors"]
            self.update(phase="partial" if errors else "done", message="本次识别结束；失败页可点击重试" if errors else "识别完成，结果已保存，可开始核对")
            self.repo.event(action="scan_finished", errors=errors, completed=self.status()["completed"], skipped=skipped)
        except Cancelled:
            self.update(phase="cancelled", message="已停止，继续识别将从未完成页恢复")
            self.repo.event(action="scan_cancelled")
        except Exception as exc:
            message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else "处理失败，请检查配置、文件权限与本地 AI"
            self.update(phase="failed", message=message)
            try:
                self.repo.event(action="scan_failed", error=message)
            except OSError:
                logger.error("无法保存失败事件，请检查输出目录权限")
            logger.error("扫描工作流失败：%s（%s）", message, type(exc).__name__)
        finally:
            try:
                for record in self.repo.of_type("file"):
                    if record["status"] == "processing":
                        record.update(status="partial", at=now())
                        self.repo.upsert(record, "file_id")
                self._directory()
            except (OSError, ValueError):
                logger.error("无法更新文件处理状态或 PDF 清单；已保存页面将在下次启动时恢复")
            finally:
                self.update(running=False)

    def close(self) -> None:
        self.stop()
        # 先终止本应用启动的服务，解除可能正在等待的推理；不触碰用户预先启动的服务。
        self.ai.close()
        if self.thread:
            self.thread.join(timeout=float(self.ctx.settings.env.get("LLAMACPP_TIMEOUT_SEC", "180")) + 5)
