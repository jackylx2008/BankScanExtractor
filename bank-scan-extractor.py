"""银行扫描流水本地工作台。

用途：启动本地 HTTP 工作台，人工启动识别、核对扫描页及修改流水。
配置文件：common.env 提供通用设置及本地 AI；pdf.env 指定目标目录；config.yaml 提供应用默认值。
可选参数：--no-browser 不自动打开浏览器；--port 指定本地服务端口（0 自动分配）。
示例：python bank-scan-extractor.py
输出：output/ 下的 JSONL 数据库与处理记录，logs/ 下的运行日志。
"""
from __future__ import annotations

import argparse
import threading
from pathlib import Path

from flows.context import AppContext
from flows.gui.browser_window import open_workbench
from flows.gui.server import create_server
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.modules.storage import Repository
from flows.workflows.scan import ScanWorkflow
from logging_config import configure_utf8_stdio, get_logger, setup_logger


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--port", type=int, help="本地端口，0 自动分配")
    args = parser.parse_args()
    configure_utf8_stdio()
    settings = load_settings(Path(__file__).resolve().parent)
    setup_logger(settings.app["log_level"], entry_name="bank_scan_extractor")
    logger = get_logger(__name__)
    try:
        instance = InstanceLock(settings.output_dir)
    except InstanceAlreadyRunning:
        url = find_running_instance(settings.output_dir)
        if url:
            logger.info("工作台已在运行，复用已有服务：%s", url)
            if not args.no_browser and settings.app.get("open_browser", True):
                open_workbench(url)
            return 0
        logger.warning("数据目录正在使用，但工作台地址尚不可用；请稍后重试或先关闭现有批处理/旧版工作台。")
        return 1
    workflow, server = None, None
    try:
        repo = Repository(settings.output_dir, int(settings.scan["transfer_days"]), int(settings.scan.get("refund_window_days", 31)))
        workflow = ScanWorkflow(AppContext(settings, repo))
        server = create_server(workflow, args.port if args.port is not None else int(settings.app["port"]), instance.instance_id)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        instance.publish(url)
        logger.info("工作台已就绪：%s", url)
        if not args.no_browser and settings.app.get("open_browser", True):
            threading.Thread(target=open_workbench, args=(url,), daemon=True).start()
        server.serve_forever(poll_interval=.3)
    except KeyboardInterrupt:
        logger.info("正在关闭工作台")
    finally:
        if server:
            server.server_close()
        if workflow:
            workflow.close()
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
