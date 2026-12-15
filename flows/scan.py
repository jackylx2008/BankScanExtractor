"""银行流水批量识别工具。

用途：不打开工作台，按命名规则识别目标目录中的银行扫描 PDF，失败页可重跑。
配置文件：固定读取根目录 common.env、pdf.env、config.yaml。
参数：无必填或可选参数。
示例：python flows/scan.py
输出：项目 output/ 中的 JSONL 数据库、逐页处理记录和转账关联，日志写入 logs/。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flows.context import AppContext
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.modules.storage import Repository
from flows.workflows.scan import ScanWorkflow
from logging_config import configure_utf8_stdio, setup_logger


def main():
    configure_utf8_stdio()
    settings = load_settings(Path(__file__).resolve().parents[1])
    setup_logger(settings.app["log_level"], entry_name="scan")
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
