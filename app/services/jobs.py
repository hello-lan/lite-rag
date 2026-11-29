"""后台任务队列与任务状态。

下载、切分、导入都是耗时操作，统一放进一个单工作线程的队列里串行执行，
避免多个任务同时改动 sqlite / Chroma。任务状态、进度和日志都在内存里，
服务重启后清空。
"""

from __future__ import annotations

import contextlib
import io
import logging
import queue
import sys
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

LOG_LIMIT = 5000
_MAX_LINE = 4000

# 这些 logger 的输出会写进任务日志；其余 logger（如 uvicorn）不采集。
_CAPTURED_LOGGERS = (
    "rag",
    "split_annual_reports",
    "split_ir_activities",
    "split_tangshufang",
    "download_report",
    "common.agent",
)

TaskFn = Callable[["Job", dict[str, Any]], Any]


class JobCancelled(Exception):
    """任务被用户取消。"""


class Job:
    def __init__(self, kind: str, params: dict[str, Any] | None = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.params = dict(params or {})
        self.status = "pending"
        self.progress = 0.0
        self.message = ""
        self.result: Any = None
        self.error: str | None = None
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.cancel_event = threading.Event()
        self.fn: TaskFn | None = None
        self._logs: list[dict[str, Any]] = []
        self._seq = 0
        self._lock = threading.Lock()

    # ---- 供任务函数调用 ----
    def log(self, text: str) -> None:
        for raw in str(text).splitlines() or [""]:
            line = raw.rstrip()
            if not line:
                continue
            if len(line) > _MAX_LINE:
                line = line[:_MAX_LINE] + "…"
            with self._lock:
                self._seq += 1
                self._logs.append({"seq": self._seq, "line": line, "at": time.time()})
                if len(self._logs) > LOG_LIMIT:
                    del self._logs[: len(self._logs) - LOG_LIMIT]

    def set_progress(self, value: float, message: str | None = None) -> None:
        with self._lock:
            self.progress = max(0.0, min(1.0, float(value)))
            if message is not None:
                self.message = message

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise JobCancelled()

    # ---- 供接口读取 ----
    @property
    def finished(self) -> bool:
        return self.status in {"succeeded", "failed", "cancelled"}

    def cancel(self) -> bool:
        if self.finished:
            return False
        self.cancel_event.set()
        with self._lock:
            self.message = "正在取消…"
        return True

    def snapshot(self, since: int | None = None) -> dict[str, Any]:
        with self._lock:
            logs = [item for item in self._logs if since is None or item["seq"] > since]
            next_seq = self._logs[-1]["seq"] if self._logs else 0
            return {
                "id": self.id,
                "kind": self.kind,
                "params": self.params,
                "status": self.status,
                "progress": round(self.progress, 4),
                "message": self.message,
                "result": self.result,
                "error": self.error,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "logs": logs,
                "next_seq": next_seq,
            }


class _JobLogHandler(logging.Handler):
    """把 logging 记录写进任务日志。"""

    def __init__(self, job: Job) -> None:
        super().__init__(level=logging.INFO)
        self.job = job
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.job.log(self.format(record))
        except Exception:  # noqa: BLE001 - 日志失败不能影响任务
            pass


class _TeeStream(io.TextIOBase):
    """把 print 的内容同时写到原 stdout 和任务日志。"""

    def __init__(self, stream: Any, job: Job) -> None:
        self._stream = stream
        self._job = job
        self._buffer = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        try:
            self._stream.write(data)
        except Exception:  # noqa: BLE001
            pass
        self._buffer += data
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._job.log(line)
        return len(data)

    def flush(self) -> None:
        if self._buffer:
            self._job.log(self._buffer)
            self._buffer = ""
        try:
            self._stream.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self) -> bool:
        return False


class JobManager:
    """单工作线程的任务队列。任务函数签名是 fn(job, params)。"""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._index_busy = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="rag-job-worker", daemon=True)
        self._worker.start()

    # ---- 索引占用标记：导入期间查询接口返回 503 ----
    @property
    def index_busy(self) -> bool:
        return self._index_busy.is_set()

    def set_index_busy(self, busy: bool) -> None:
        if busy:
            self._index_busy.set()
        else:
            self._index_busy.clear()

    # ---- 提交与查询 ----
    def submit(self, kind: str, fn: TaskFn, params: dict[str, Any] | None = None) -> Job:
        job = Job(kind, params)
        job.fn = fn
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
        self._queue.put(job.id)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def jobs(self, limit: int = 100) -> list[Job]:
        with self._lock:
            ids = list(reversed(self._order[-limit:]))
        out = []
        for job_id in ids:
            job = self._jobs.get(job_id)
            if job is not None:
                out.append(job)
        return out

    def active(self) -> Job | None:
        for job in self.jobs(limit=20):
            if job.status in {"pending", "running"}:
                return job
        return None

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None:
            return False
        return job.cancel()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """测试用：等队列里没有未完成的任务。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not any(job.status in {"pending", "running"} for job in self.jobs()):
                return True
            time.sleep(0.02)
        return False

    # ---- 工作线程 ----
    def _loop(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None:
                return
            job = self.get(job_id)
            if job is None:
                continue
            try:
                self._run(job)
            except BaseException as exc:  # noqa: BLE001 - 工作线程不能因为单个任务退出
                job.status = "failed"
                job.error = f"任务执行器异常: {type(exc).__name__}: {exc}"
                job.finished_at = time.time()
                self._index_busy.clear()

    def _run(self, job: Job) -> None:
        handler = _JobLogHandler(job)
        attached: list[logging.Logger] = []
        for name in _CAPTURED_LOGGERS:
            logger = logging.getLogger(name)
            logger.addHandler(handler)
            attached.append(logger)

        tee = _TeeStream(_real_stdout(), job)
        try:
            job.status = "running"
            job.started_at = time.time()
            job.set_progress(0.0, "开始执行")
            with contextlib.redirect_stdout(tee):
                if job.fn is None:
                    raise RuntimeError("任务函数缺失")
                job.result = job.fn(job, job.params)
            job.status = "succeeded"
            job.set_progress(1.0, job.message or "完成")
        except JobCancelled:
            job.status = "cancelled"
            job.message = "已取消"
        except SystemExit as exc:
            job.status = "failed"
            job.error = _message_of(exc)
        except BaseException as exc:  # noqa: BLE001 - 任何异常都要记录
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.log(f"[错误] {job.error}")
        finally:
            job.finished_at = time.time()
            try:
                tee.flush()
            except Exception:  # noqa: BLE001
                pass
            for logger in attached:
                logger.removeHandler(handler)
            self._index_busy.clear()
            # 任务改变了语料或索引，让流水线状态下次请求重新扫描。
            try:
                from app.services.workflow import invalidate

                invalidate()
            except Exception:  # noqa: BLE001 - 清缓存失败不影响任务结果
                pass


def _real_stdout() -> Any:
    stream = sys.stdout
    while isinstance(stream, _TeeStream):
        stream = stream._stream  # noqa: SLF001
    return stream


def _message_of(exc: SystemExit) -> str:
    if isinstance(exc.code, str) and exc.code.strip():
        return exc.code.strip()
    return "任务失败"
