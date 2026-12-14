"""银行扫描流水本地工作台。

用途：启动本地 HTTP 工作台，人工启动识别、核对扫描页及修改流水。
配置文件：common.env 提供通用设置及本地 AI；pdf.env 指定目标目录；config.yaml 提供应用默认值。
可选参数：--no-browser 不自动打开浏览器；--port 指定本地服务端口（0 自动分配）。
示例：python main.py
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
from flows.modules.instance_lock import InstanceLock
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
    instance = InstanceLock(settings.output_dir)
    workflow, server = None, None
    try:
        repo = Repository(settings.output_dir, int(settings.scan["transfer_days"]))
        workflow = ScanWorkflow(AppContext(settings, repo))
        server = create_server(workflow, args.port if args.port is not None else int(settings.app["port"]))
        url = f"http://127.0.0.1:{server.server_address[1]}"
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
    main()
