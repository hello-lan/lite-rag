"""服务运行时共享状态：配置、查询锁、任务管理器。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from lite_rag import meta as meta_mod
from lite_rag.runner import JobManager


@dataclass
class AppState:
    cfg: dict
    query_lock: threading.Lock = field(default_factory=threading.Lock)
    jobs: JobManager = field(init=False)

    def __post_init__(self) -> None:
        self.jobs = JobManager(self.cfg)

    @property
    def scopes(self) -> tuple[str, ...]:
        # 读 meta 模块的当前值：schema.yaml 改动后（不重启）也能立刻反映。
        return meta_mod.SCOPES
