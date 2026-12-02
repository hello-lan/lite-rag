"""任务配置接口：tasks.local.yaml 的增删改查、脚本列表与参数扫描。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.main import create_app
from lite_rag import tasks as tasks_mod


def payload(**overrides):
    data = {
        "id": "demo_scan",
        "label": "演示任务",
        "stage": "prepare",
        "description": "",
        "script": "scripts/split_annual_reports.py",
        "args": [],
        "params": [
            {
                "name": "code",
                "label": "股票代码",
                "type": "codes",
                "flag": "--code",
                "required": False,
                "repeat": True,
                "values": [],
            }
        ],
        "inputs": [],
        "outputs": [],
        "requires": [],
    }
    data.update(overrides)
    return data


class TaskApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.local = Path(self._tmp.name) / "tasks.local.yaml"
        self.patch = mock.patch.object(tasks_mod, "LOCAL_TASKS_PATH", str(self.local))
        self.patch.start()
        tasks_mod.reload_tasks()
        self.client = TestClient(create_app(keep_model=False))

    def tearDown(self) -> None:
        self.client.close()
        self.patch.stop()
        tasks_mod.reload_tasks()
        self._tmp.cleanup()

    def test_list_reports_source_and_editable(self) -> None:
        response = self.client.get("/api/tasks")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        by_id = {item["id"]: item for item in data["tasks"]}
        self.assertEqual(by_id["ingest"]["source"], "config")
        self.assertFalse(by_id["ingest"]["editable"])
        self.assertTrue(by_id["split_annual"]["editable"])
        self.assertIn("tasks.local.yaml", data["local_path"])

    def test_create_update_and_delete(self) -> None:
        created = self.client.post("/api/tasks", json=payload())
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["source"], "local")
        self.assertTrue(self.local.is_file())

        duplicate = self.client.post("/api/tasks", json=payload())
        self.assertEqual(duplicate.status_code, 400)

        updated = self.client.put("/api/tasks/demo_scan", json=payload(label="改过名字"))
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["label"], "改过名字")

        listed = self.client.get("/api/tasks").json()["tasks"]
        self.assertIn("demo_scan", [item["id"] for item in listed])

        deleted = self.client.delete("/api/tasks/demo_scan")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        listed = self.client.get("/api/tasks").json()["tasks"]
        self.assertNotIn("demo_scan", [item["id"] for item in listed])

    def test_cannot_delete_config_task(self) -> None:
        response = self.client.delete("/api/tasks/split_annual")
        self.assertEqual(response.status_code, 400)

    def test_put_id_mismatch_is_rejected(self) -> None:
        response = self.client.put("/api/tasks/other", json=payload())
        self.assertEqual(response.status_code, 400)

    def test_bad_script_is_rejected(self) -> None:
        response = self.client.post("/api/tasks", json=payload(script="scripts/nope.py"))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.local.is_file())

    def test_builtin_override_is_rejected(self) -> None:
        response = self.client.post(
            "/api/tasks",
            json=payload(id="ingest", script="scripts/split_annual_reports.py"),
        )
        self.assertEqual(response.status_code, 400)

    def test_scripts_list_and_inspect(self) -> None:
        scripts = self.client.get("/api/scripts")
        self.assertEqual(scripts.status_code, 200)
        paths = [item["path"] for item in scripts.json()["scripts"]]
        self.assertIn("scripts/split_annual_reports.py", paths)

        inspected = self.client.post(
            "/api/scripts/inspect", json={"script": "scripts/split_annual_reports.py"}
        )
        self.assertEqual(inspected.status_code, 200, inspected.text)
        names = {item["name"] for item in inspected.json()["params"]}
        self.assertIn("code", names)

    def test_inspect_outside_scripts_is_rejected(self) -> None:
        response = self.client.post("/api/scripts/inspect", json={"script": "../main.py"})
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
