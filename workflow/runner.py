"""工作流任务队列：单工作线程串行执行，进度、日志、取消都在这里。

Web 与 CLI 共用。运行记录追加到 ``data/runs/index.jsonl``，服务重启后还能看到历史。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from common.config import resolve_path

LOG_LIMIT = 5000
_MAX_LINE = 4000

TaskFn = Callable[["Job", dict[str, Any]], Any]


class JobCancelled(Exception):
    """任务被用户取消。"""


class Job:
    def __init__(
        self,
        kind: str,
        params: dict[str, Any] | None = None,
        *,
        label: str = "",
        task_id: str = "",
    ) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.label = label or kind
        self.task_id = task_id or kind
        self.params = dict(params or {})
        self.status = "pending"
        self.progress = 0.0
        self.progress_mode = "indeterminate"
        self.message = ""
        self.result: Any = None
        self.error: str | None = None
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.cancel_event = threading.Event()
        self.fn: TaskFn | None = None
        self.index_busy = False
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

    def set_progress(
        self,
        value: float,
        message: str | None = None,
        *,
        determinate: bool = True,
    ) -> None:
        with self._lock:
            self.progress = max(0.0, min(1.0, float(value)))
            self.progress_mode = "determinate" if determinate else "indeterminate"
            if message is not None:
                self.message = message

    def set_indeterminate(self, message: str | None = None) -> None:
        with self._lock:
            self.progress_mode = "indeterminate"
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
                "task_id": self.task_id,
                "label": self.label,
                "params": self.params,
                "status": self.status,
                "progress": round(self.progress, 4),
                "progress_mode": self.progress_mode,
                "message": self.message,
                "result": self.result,
                "error": self.error,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "logs": logs,
                "next_seq": next_seq,
            }


class _JobStream:
    """把任务里 print 的内容按行折进任务日志。"""

    def __init__(self, job: Job) -> None:
        self.job = job
        self._buffer = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buffer += str(text)
        while "\n" in self._buffer:
            line, _, self._buffer = self._buffer.partition("\n")
            self.job.log(line)
        return len(text)

    def flush(self) -> None:
        if self._buffer.strip():
            self.job.log(self._buffer)
        self._buffer = ""

    def isatty(self) -> bool:
        return False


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


_CAPTURED_LOGGERS = (
    "rag",
    "split_annual_reports",
    "split_ir_activities",
    "split_tangshufang",
    "download_report",
    "common.agent",
)


def _message_of(exc: SystemExit) -> str:
    if isinstance(exc.code, str) and exc.code.strip():
        return exc.code.strip()
    return "任务失败"


class JobManager:
    """单工作线程的任务队列。任务函数签名是 fn(job, params)。"""

    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg or {}
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._index_busy = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="rag-job-worker", daemon=True)
        self._worker.start()

    # ---- 入库占用标记：导入期间查询接口返回 503 ----
    @property
    def index_busy(self) -> bool:
        return self._index_busy.is_set()

    def set_index_busy(self, busy: bool) -> None:
        if busy:
            self._index_busy.set()
        else:
            self._index_busy.clear()

    # ---- 提交与查询 ----
    def submit(
        self,
        kind: str,
        fn: TaskFn,
        params: dict[str, Any] | None = None,
        *,
        label: str = "",
        task_id: str = "",
        index_busy: bool = False,
    ) -> Job:
        job = Job(kind, params, label=label, task_id=task_id or kind)
        job.fn = fn
        job.index_busy = index_busy
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
        self._queue.put(job.id)
        return job

    def submit_task(self, task_id: str, values: dict[str, Any] | None = None) -> Job:
        """按 tasks.yaml 跑一条任务：脚本走子进程，内置动作在当前进程执行。"""
        from workflow.tasks import load_tasks, run_task

        task = load_tasks().get(task_id)
        index_busy = task.builtin in ("ingest", "reembed", "schema_apply")

        def _run(job: Job, params: dict[str, Any]) -> Any:
            return run_task(job, task_id, params.get("values") or {}, self.cfg)

        return self.submit(
            task_id,
            _run,
            {"values": dict(values or {})},
            label=task.label,
            task_id=task.id,
            index_busy=index_busy,
        )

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

    # ---- 运行记录 ----
    @property
    def history_path(self) -> Path | None:
        if not self.cfg:
            return None
        try:
            return resolve_path(self.cfg, "data/runs/index.jsonl")
        except Exception:  # noqa: BLE001
            return None

    def _append_history(self, job: Job) -> None:
        path = self.history_path
        if path is None:
            return
        snapshot = job.snapshot(since=None)
        record = {
            key: snapshot[key]
            for key in (
                "id",
                "kind",
                "task_id",
                "label",
                "status",
                "progress",
                "progress_mode",
                "message",
                "error",
                "created_at",
                "started_at",
                "finished_at",
            )
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            logging.getLogger("rag").debug("写入运行记录失败", exc_info=True)

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        path = self.history_path
        if path is None or not path.is_file():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return list(reversed(out))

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

        stream = _JobStream(job)
        if job.index_busy:
            self._index_busy.set()
        try:
            job.status = "running"
            job.started_at = time.time()
            job.set_indeterminate("开始执行")
            if job.fn is None:
                raise RuntimeError("任务函数缺失")
            with redirect_stdout(stream), redirect_stderr(stream):
                job.result = job.fn(job, job.params)
            stream.flush()
            job.check_cancelled()
            job.status = "succeeded"
            job.set_progress(1.0, job.message or "完成")
        except JobCancelled:
            job.status = "cancelled"
            job.message = "已取消"
        except SystemExit as exc:
            job.status = "failed"
            job.error = _message_of(exc)
            job.log(f"[错误] {job.error}")
        except BaseException as exc:  # noqa: BLE001 - 任何异常都要记录
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.log(f"[错误] {job.error}")
        finally:
            job.finished_at = time.time()
            try:
                stream.flush()
            except Exception:  # noqa: BLE001 - 日志刷新失败不影响任务结果
                pass
            for logger in attached:
                logger.removeHandler(handler)
            self._index_busy.clear()
            self._append_history(job)
            try:
                from workflow.status import invalidate

                invalidate()
            except Exception:  # noqa: BLE001 - 清缓存失败不影响任务结果
                pass


__all__ = ["Job", "JobCancelled", "JobManager"]
