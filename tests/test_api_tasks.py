"""任务配置接口：tasks.local.yaml 的增删改查、脚本列表与参数扫描。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.main import create_app
from workflow import tasks as tasks_mod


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
        self.assertEqual(by_id["upload_pdf"]["builtin"], "upload")
        self.assertFalse(by_id["upload_pdf"]["editable"])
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
        response = self.client.delete("/api/tasks/ingest")
        self.assertEqual(response.status_code, 400)

    def test_put_id_mismatch_is_rejected(self) -> None:
        response = self.client.put("/api/tasks/other", json=payload())
        self.assertEqual(response.status_code, 400)

    def test_bad_script_is_rejected(self) -> None:
        response = self.client.post("/api/tasks", json=payload(script="scripts/nope.py"))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.local.is_file())

    def test_file_path_param_round_trips(self) -> None:
        response = self.client.post(
            "/api/tasks",
            json=payload(
                params=[
                    {
                        "name": "pdf",
                        "label": "PDF 文件",
                        "type": "file_path",
                        "flag": "--pdf",
                        "required": True,
                        "repeat": False,
                        "values": [],
                        "default": "corpus/example.pdf",
                    }
                ]
            ),
        )
        self.assertEqual(response.status_code, 200, response.text)
        param = response.json()["params"][0]
        self.assertEqual(param["type"], "file_path")
        self.assertEqual(param["default"], "corpus/example.pdf")

    def test_directory_path_param_round_trips(self) -> None:
        response = self.client.post(
            "/api/tasks",
            json=payload(
                params=[
                    {
                        "name": "source",
                        "label": "源文件夹",
                        "type": "directory_path",
                        "flag": "--source",
                        "required": True,
                        "repeat": False,
                        "values": [],
                        "default": "corpus/01_raw/annual_reports",
                    }
                ]
            ),
        )
        self.assertEqual(response.status_code, 200, response.text)
        param = response.json()["params"][0]
        self.assertEqual(param["type"], "directory_path")
        self.assertEqual(param["default"], "corpus/01_raw/annual_reports")

    def test_file_worker_config_round_trips(self) -> None:
        response = self.client.post(
            "/api/tasks",
            json=payload(
                params=[
                    {
                        "name": "input",
                        "label": "输入",
                        "type": "path",
                        "flag": "--input",
                        "required": True,
                        "repeat": False,
                        "values": [],
                        "default": "corpus/01_raw/annual_reports",
                    },
                    {
                        "name": "output",
                        "label": "输出",
                        "type": "directory_path",
                        "flag": "--output",
                        "required": True,
                        "repeat": False,
                        "values": [],
                        "default": "corpus/03_splited/annual_reports",
                    },
                ],
                input_extensions=["pdf", ".JSON"],
                dedupe_inputs=True,
            ),
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["file_worker"])
        self.assertEqual(data["input_extensions"], [".pdf", ".json"])
        self.assertTrue(data["dedupe_inputs"])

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
        self.assertIn("input", names)
        self.assertIn("output", names)

    def test_inspect_outside_scripts_is_rejected(self) -> None:
        response = self.client.post("/api/scripts/inspect", json={"script": "../main.py"})
        self.assertEqual(response.status_code, 400)

    def test_ingest_precheck_returns_contract_without_writing(self) -> None:
        project = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(dir=project, prefix="ingest-check-") as tmp:
            directory = Path(tmp)
            payload_data = {
                "split": "test-v1",
                "meta": {
                    "scope": "knowledge",
                    "doc_type": "investment_theory",
                    "title": "测试",
                    "year": 2024,
                    "figure": "buffett",
                    "occasion": "letter",
                    "published_on": "2024-03-30",
                },
                "chunks": [{"text": "测试正文"}],
            }
            (directory / "one.json").write_text(
                json.dumps(payload_data, ensure_ascii=False), encoding="utf-8"
            )
            relative = directory.relative_to(project).as_posix()
            response = self.client.post(
                "/api/ingest/precheck",
                json={"directory": relative, "knowledge_base": "knowledge"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["file_count"], 1)
        self.assertEqual(data["contract"]["knowledge_base"], "knowledge")
        self.assertIn("example", data["contract"])

    def test_ingest_precheck_rejects_unknown_knowledge_base(self) -> None:
        response = self.client.post(
            "/api/ingest/precheck",
            json={"directory": "corpus/03_splited", "knowledge_base": "missing"},
        )
        self.assertEqual(response.status_code, 400)

    def test_ingest_directory_picker_lists_project_subdirectories(self) -> None:
        response = self.client.get(
            "/api/ingest/directories", params={"path": "corpus/03_splited"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["root"], "corpus/03_splited")
        self.assertEqual(data["path"], "corpus/03_splited")
        self.assertIsNone(data["parent"])
        self.assertIsInstance(data["json_count"], int)
        self.assertTrue(all(isinstance(item["json_count"], int) for item in data["entries"]))
        names = [item["name"] for item in data["entries"]]
        self.assertIn("annual_reports", names)
        self.assertEqual(names, sorted(names, key=str.casefold))

    def test_ingest_directory_picker_rejects_outside_path(self) -> None:
        response = self.client.get("/api/ingest/directories", params={"path": "../"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("项目根目录内", response.text)

    def test_ingest_directory_picker_does_not_expose_project_code_dirs(self) -> None:
        root_response = self.client.get("/api/ingest/directories")
        self.assertEqual(root_response.status_code, 200, root_response.text)
        self.assertEqual(
            root_response.json()["path"],
            "corpus/03_splited",
        )

        response = self.client.get("/api/ingest/directories", params={"path": "app"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("只能访问导入目录", response.text)

    def test_project_file_picker_lists_files_and_directories(self) -> None:
        response = self.client.get("/api/files")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["root"], ".")
        self.assertEqual(data["path"], ".")
        self.assertIsNone(data["parent"])
        entries = data["entries"]
        by_name = {item["name"]: item for item in entries}
        self.assertEqual(by_name["corpus"]["kind"], "directory")
        self.assertEqual(by_name["config.yaml"]["kind"], "file")
        self.assertNotIn(".env", by_name)
        kinds = [item["kind"] for item in entries]
        if "file" in kinds and "directory" in kinds:
            self.assertLess(kinds.index("directory"), kinds.index("file"))

    def test_project_file_picker_selects_existing_file(self) -> None:
        response = self.client.get("/api/files", params={"path": "config.yaml"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["path"], ".")
        self.assertEqual(data["selected"], "config.yaml")
        self.assertIn(
            "config.yaml",
            [item["path"] for item in data["entries"] if item["kind"] == "file"],
        )

    def test_project_file_picker_rejects_outside_and_hidden_paths(self) -> None:
        outside = self.client.get("/api/files", params={"path": "../"})
        self.assertEqual(outside.status_code, 400)
        self.assertIn("项目根目录", outside.text)

        hidden = self.client.get("/api/files", params={"path": ".env"})
        self.assertEqual(hidden.status_code, 400)


if __name__ == "__main__":
    unittest.main()
