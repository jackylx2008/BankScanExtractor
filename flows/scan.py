"""银行流水批量识别工具。

用途：不打开工作台，识别目标目录当前层或配置清单中的 PDF，失败页可重跑。
配置文件：读取根目录 common.env、workspaces.json、config.yaml，兼容旧版 pdf.env。
可选参数：--workspace 指定资料库标识，省略时采用默认资料库。
示例：python flows/scan.py --workspace example
输出：对应资料库“归类后”中的 JSONL 数据库；兼容旧配置的 output/，日志写入 logs/。
"""
from __future__ import annotations

import sys
import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flows.context import AppContext
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.modules.storage import Repository
from flows.workflows.scan import ScanWorkflow
from logging_config import configure_utf8_stdio, setup_logger


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", help="工作空间管理界面中的资料库标识")
    args = parser.parse_args()
    configure_utf8_stdio()
    root = Path(__file__).resolve().parents[1]
    settings = load_settings(root, workspace=args.workspace) if args.workspace else load_settings(root)
    setup_logger(settings.app["log_level"], entry_name=f"scan_{settings.workspace_id}")
    try:
        instance = InstanceLock(settings.output_dir)
    except InstanceAlreadyRunning:
        url = find_running_instance(settings.output_dir)
        print(f"数据目录正在使用，请通过已有工作台启动识别：{url}" if url else "数据目录正在使用，请先关闭现有工作台或批处理后重试。")
        return 1
    workflow = None
    try:
        repo = Repository(settings.output_dir, int(settings.scan["transfer_days"]), int(settings.scan.get("refund_window_days", 31)))
        workflow = ScanWorkflow(AppContext(settings, repo))
        workflow.run()
        status = workflow.status()
        print(status["message"])
        return 0 if status["phase"] == "done" else 1
    except KeyboardInterrupt:
        return 130
    finally:
        if workflow:
            workflow.close()
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
