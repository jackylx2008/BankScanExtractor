"""银行扫描流水本地工作台。

用途：默认打开桌面启动窗口，通过启动和退出管理本地 HTML 工作台。
配置文件：common.env 提供通用设置及本地 AI；workspaces.json 保存资料库；pdf.env 兼容旧配置；config.yaml 提供应用默认值。
可选参数：--no-browser 直接运行后台服务，不显示启动窗口；--port 指定服务端口；--workspace 指定资料库。
示例：python bank-scan-extractor.py
输出：多资料库写入各输入目录的“归类后”；旧单目录配置仍写入 output/，运行日志位于 logs/。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from flows.context import AppContext
from flows.gui.server import create_server
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.modules.storage import Repository
from flows.workflows.scan import ScanWorkflow
from logging_config import configure_utf8_stdio, get_logger, setup_logger


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-browser", action="store_true", help="直接运行后台服务，不显示桌面启动窗口")
    parser.add_argument("--port", type=int, help="本地端口，0 自动分配")
    parser.add_argument("--workspace", help="资料库标识（由桌面启动器管理）")
    args = parser.parse_args()
    configure_utf8_stdio()
    root = Path(__file__).resolve().parent
    if args.no_browser:
        settings = load_settings(root, workspace=args.workspace) if args.workspace else load_settings(root)
    else:
        settings = load_settings(root, workspace=args.workspace, allow_empty=True)
    prefix = "bank_scan_extractor" if args.no_browser else "launcher"
    setup_logger(settings.app["log_level"], entry_name=f"{prefix}_{settings.workspace_id}")
    logger = get_logger(__name__)
    if not args.no_browser:
        try:
            from flows.gui.launcher import run_launcher
        except ImportError as exc:
            raise RuntimeError("桌面启动窗口需要 Python Tk 支持；无桌面环境请使用 --no-browser") from exc
        return run_launcher(settings, args.port)
    try:
        instance = InstanceLock(settings.output_dir)
    except InstanceAlreadyRunning:
        url = find_running_instance(settings.output_dir)
        if url:
            logger.info("工作台已在运行，复用已有服务：%s", url)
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
        logger.info("当前资料库：%s；数据目录：%s", settings.workspace_name, settings.output_dir)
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
