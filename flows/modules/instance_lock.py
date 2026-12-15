"""阻止多个进程同时写入同一个 JSONL 数据目录。"""
import os
import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class InstanceAlreadyRunning(RuntimeError):
    """数据目录已被另一进程持有。"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def find_running_instance(directory: Path, wait_seconds: float = 3) -> str | None:
    """只返回通过实例标识验证的本机地址，不信任陈旧的登记文件。"""
    deadline = time.monotonic() + wait_seconds
    opener = build_opener(ProxyHandler({}), NoRedirect())
    while True:
        try:
            record = json.loads((directory / ".workbench.instance.json").read_text(encoding="utf-8"))
            if not isinstance(record, dict) or not isinstance(record.get("url"), str) or not isinstance(record.get("instance_id"), str):
                return None
            url = record["url"]
            parsed = urlparse(url)
            if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                    or parsed.netloc != f"127.0.0.1:{parsed.port}" or parsed.path or parsed.query or parsed.fragment):
                return None
            with opener.open(url + "/instance", timeout=.5) as response:
                identity = json.load(response)
            if identity == {"app": "BankScanExtractor", "instance_id": record["instance_id"]}:
                return url
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(.1)


class InstanceLock:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.instance_id = secrets.token_urlsafe(24)
        self.stream = (directory / ".workbench.lock").open("a+b")
        self.stream.seek(0)
        self.stream.write(b"0")
        self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            raise InstanceAlreadyRunning("此数据目录已由另一个实例使用，请访问已启动的操作台") from exc

    def publish(self, url: str):
        """服务绑定端口后登记地址；登记中不包含 API 访问令牌。"""
        path = self.directory / ".workbench.instance.json"
        temp = path.with_name(path.name + ".tmp")
        try:
            temp.write_text(json.dumps({"url": url, "instance_id": self.instance_id, "pid": os.getpid()}), encoding="utf-8")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def close(self):
        if self.stream.closed:
            return
        try:
            path = self.directory / ".workbench.instance.json"
            if json.loads(path.read_text(encoding="utf-8")).get("instance_id") == self.instance_id:
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        self.stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.stream, fcntl.LOCK_UN)
        self.stream.close()
