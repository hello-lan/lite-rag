"""后台任务队列：状态推进、日志捕获、取消、失败。用假任务，不碰索引。"""

from __future__ import annotations

import logging
import time
import unittest

from app.services.jobs import Job, JobManager


def wait_for(manager: JobManager, predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class JobManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = JobManager()
        self.rag_log = logging.getLogger("rag")
        self._old_level = self.rag_log.level
        self.rag_log.setLevel(logging.INFO)

    def tearDown(self) -> None:
        self.rag_log.setLevel(self._old_level)
        self.manager.wait_idle(5)

    def test_progress_starts_indeterminate_and_becomes_determinate(self) -> None:
        job = Job("demo")
        self.assertEqual(job.snapshot()["progress_mode"], "indeterminate")

        job.set_progress(0.42, "处理中")
        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 0.42)
        self.assertEqual(snapshot["progress_mode"], "determinate")

        job.set_indeterminate("等待下一步")
        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress_mode"], "indeterminate")
        self.assertEqual(snapshot["message"], "等待下一步")

    def test_success_captures_stdout_and_logging(self) -> None:
        def task(job, params):
            print("任务 stdout")
            logging.getLogger("rag").info("任务 logging")
            job.set_progress(0.5, "半程")
            return {"ok": True, "input": params["value"]}

        job = self.manager.submit("demo", task, {"value": 7})
        self.assertTrue(self.manager.wait_idle(5))

        snapshot = job.snapshot()
        self.assertEqual(snapshot["status"], "succeeded")
        self.assertEqual(snapshot["result"], {"ok": True, "input": 7})
        self.assertEqual(snapshot["progress"], 1.0)
        self.assertEqual(snapshot["progress_mode"], "determinate")
        lines = [item["line"] for item in snapshot["logs"]]
        self.assertIn("任务 stdout", lines)
        self.assertIn("任务 logging", lines)

    def test_incremental_logs_with_since(self) -> None:
        def task(job, params):
            job.log("第一行")
            job.log("第二行")

        job = self.manager.submit("logs", task, {})
        self.assertTrue(self.manager.wait_idle(5))

        full = job.snapshot()
        self.assertEqual([item["line"] for item in full["logs"]], ["第一行", "第二行"])
        first_seq = full["logs"][0]["seq"]
        tail = job.snapshot(since=first_seq)
        self.assertEqual([item["line"] for item in tail["logs"]], ["第二行"])

    def test_system_exit_marks_failed(self) -> None:
        def task(job, params):
            raise SystemExit("目录里没有 JSON")

        job = self.manager.submit("fail", task, {})
        self.assertTrue(self.manager.wait_idle(5))
        snapshot = job.snapshot()
        self.assertEqual(snapshot["status"], "failed")
        self.assertEqual(snapshot["error"], "目录里没有 JSON")

    def test_exception_marks_failed(self) -> None:
        def task(job, params):
            raise RuntimeError("boom")

        job = self.manager.submit("fail", task, {})
        self.assertTrue(self.manager.wait_idle(5))
        snapshot = job.snapshot()
        self.assertEqual(snapshot["status"], "failed")
        self.assertIn("RuntimeError", snapshot["error"])

    def test_cancel_running_job(self) -> None:
        def task(job, params):
            for _ in range(2000):
                job.check_cancelled()
                time.sleep(0.005)
            return "done"

        job = self.manager.submit("slow", task, {})
        self.assertTrue(wait_for(self.manager, lambda: job.status == "running"))
        self.assertTrue(job.cancel())
        self.assertTrue(self.manager.wait_idle(5))
        self.assertEqual(job.snapshot()["status"], "cancelled")

    def test_jobs_run_serially(self) -> None:
        order: list[str] = []

        def make(name):
            def task(job, params):
                order.append(f"{name}-start")
                time.sleep(0.05)
                order.append(f"{name}-end")
                return name

            return task

        first = self.manager.submit("a", make("a"), {})
        second = self.manager.submit("b", make("b"), {})
        self.assertTrue(self.manager.wait_idle(5))
        self.assertEqual(first.snapshot()["status"], "succeeded")
        self.assertEqual(second.snapshot()["status"], "succeeded")
        self.assertEqual(order, ["a-start", "a-end", "b-start", "b-end"])

    def test_index_busy_flag(self) -> None:
        self.assertFalse(self.manager.index_busy)
        self.manager.set_index_busy(True)
        self.assertTrue(self.manager.index_busy)
        self.manager.set_index_busy(False)
        self.assertFalse(self.manager.index_busy)

    def test_index_busy_cleared_after_failure(self) -> None:
        def task(job, params):
            self.manager.set_index_busy(True)
            raise RuntimeError("写入失败")

        job = self.manager.submit("ingest", task, {})
        self.assertTrue(self.manager.wait_idle(5))
        self.assertEqual(job.snapshot()["status"], "failed")
        self.assertFalse(self.manager.index_busy)


if __name__ == "__main__":
    unittest.main()
