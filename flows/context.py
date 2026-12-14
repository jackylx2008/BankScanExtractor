"""入口与工作流共享上下文。"""
from dataclasses import dataclass
from flows.modules.config_loader import Settings
from flows.modules.storage import Repository


@dataclass
class AppContext:
    settings: Settings
    repository: Repository
