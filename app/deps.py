"""服务运行时共享状态：配置、查询锁、任务管理器。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from app.services.jobs import JobManager
from lite_rag.meta import SCOPES


@dataclass
class AppState:
    cfg: dict
    query_lock: threading.Lock = field(default_factory=threading.Lock)
    jobs: JobManager = field(default_factory=JobManager)

    @property
    def scopes(self) -> tuple[str, ...]:
        return SCOPES
