"""tasks.yaml：参数校验与 argv 构建。不启动子进程，只验证拼出来的命令。"""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path

from lite_rag import tasks as tasks_mod


def make_task(**raw) -> tasks_mod.TaskDef:
    data = {
        "tasks": [
            {
                "id": "demo",
                "label": "演示",
                "stage": "prepare",
                "command": ["scripts/demo.py"],
                **raw,
            }
        ]
    }
    return tasks_mod.parse_tasks(data).get("demo")


class ArgvTests(unittest.TestCase):
    def test_codes_repeat_appends_flag_per_value(self) -> None:
        task = make_task(
            params={"codes": {"label": "代码", "type": "codes", "flag": "--code", "repeat": True}}
        )
        argv = tasks_mod.build_argv(task, {"codes": "600519,000001"})
        self.assertEqual(
            argv,
            [sys.executable, "scripts/demo.py", "--code", "600519", "--code", "000001"],
        )

    def test_codes_joined_when_not_repeated(self) -> None:
        task = make_task(params={"codes": {"label": "代码", "type": "codes", "flag": "--stock"}})
        argv = tasks_mod.build_argv(task, {"codes": "600519，000001"})
        self.assertEqual(argv[-2:], ["--stock", "600519,000001"])

    def test_bool_only_appends_when_true(self) -> None:
        task = make_task(
            params={"dump": {"label": "导出", "type": "bool", "flag": "--dump-segments"}}
        )
        self.assertNotIn("--dump-segments", tasks_mod.build_argv(task, {"dump": False}))
        self.assertIn("--dump-segments", tasks_mod.build_argv(task, {"dump": True}))

    def test_positional_params_come_last(self) -> None:
        task = make_task(
            args=["--type", "annual"],
            params={"target": {"label": "目标", "type": "text"}},
        )
        argv = tasks_mod.build_argv(task, {"target": "600519"})
        self.assertEqual(argv[-3:], ["--type", "annual", "600519"])

    def test_file_path_is_passed_unchanged(self) -> None:
        task = make_task(
            params={
                "pdf": {
                    "label": "PDF",
                    "type": "file_path",
                    "flag": "--pdf",
                }
            }
        )
        argv = tasks_mod.build_argv(task, {"pdf": "corpus/example.pdf"})
        self.assertEqual(argv[-2:], ["--pdf", "corpus/example.pdf"])

    def test_unknown_param_is_rejected(self) -> None:
        task = make_task(params={"codes": {"label": "代码", "type": "codes", "flag": "--code"}})
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.build_argv(task, {"nope": "1"})

    def test_required_param_is_enforced(self) -> None:
        task = make_task(
            params={
                "codes": {
                    "label": "代码",
                    "type": "codes",
                    "flag": "--stock",
                    "required": True,
                }
            }
        )
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.build_argv(task, {})

    def test_int_range_and_enum_are_validated(self) -> None:
        task = make_task(
            params={
                "start": {"label": "起始", "type": "int", "flag": "--start", "min": 1900, "max": 2100},
                "mode": {"label": "模式", "type": "enum", "flag": "--mode", "values": ["a", "b"]},
            }
        )
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.build_argv(task, {"start": "1800"})
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.build_argv(task, {"mode": "c"})
        argv = tasks_mod.build_argv(task, {"start": "2024", "mode": "a"})
        self.assertEqual(argv[-4:], ["--start", "2024", "--mode", "a"])

    def test_script_must_point_into_scripts_or_tools(self) -> None:
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.parse_tasks(
                {"tasks": [{"id": "bad", "kind": "script", "command": ["../evil.py"]}]}
            )
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.parse_tasks({"tasks": [{"id": "bad", "command": ["main.py"]}]})

    def test_builtin_argv_is_the_builtin_name(self) -> None:
        task = tasks_mod.parse_tasks(
            {"tasks": [{"id": "ingest", "kind": "builtin", "builtin": "ingest"}]}
        ).get("ingest")
        self.assertEqual(tasks_mod.build_argv(task, {}), ["ingest"])


class ProjectTasksTests(unittest.TestCase):
    """仓库里的 tasks.yaml 本身要能读、能拼出可执行命令。"""

    def setUp(self) -> None:
        # 显式只读 tasks.yaml，避免开发者本地的 tasks.local.yaml 影响断言。
        self.tasks = tasks_mod.load_tasks(path=tasks_mod.DEFAULT_TASKS_PATH)

    def test_expected_tasks_exist(self) -> None:
        self.assertEqual(
            list(self.tasks.ids),
            [
                "download_annual",
                "download_ir",
                "upload_pdf",
                "split_annual",
                "split_ir",
                "ingest",
                "reembed",
                "schema_apply",
            ],
        )

    def test_split_annual_command(self) -> None:
        argv = tasks_mod.build_argv(
            self.tasks.get("split_annual"), {"codes": ["600519"], "dump_segments": True}
        )
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1], "scripts/split_annual_reports.py")
        self.assertIn("--code", argv)
        self.assertIn("--dump-segments", argv)

    def test_ingest_requires_directory_and_knowledge_base(self) -> None:
        task = self.tasks.get("ingest")
        self.assertEqual(task.params["directory"].default, "corpus/03_splited")
        self.assertTrue(task.params["directory"].required)
        self.assertTrue(task.params["knowledge_base"].required)
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.normalize_values(task, {"directory": "corpus/03_splited"})
        values = tasks_mod.normalize_values(
            task,
            {
                "directory": "corpus/03_splited/annual_reports",
                "knowledge_base": "financial_report",
            },
        )
        self.assertEqual(values["knowledge_base"], "financial_report")
        self.assertEqual(values["mode"], "normal")

    def test_count_files_deduplicates_patterns(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "corpus" / "json" / "a.json"
            target.parent.mkdir(parents=True)
            target.write_text("{}", encoding="utf-8")
            self.assertEqual(
                tasks_mod.count_files(
                    ["corpus/**/*.json", "corpus/json/*.json"], root
                ),
                1,
            )


class LocalTasksTests(unittest.TestCase):
    """tasks.local.yaml：页面写入的任务叠加在 tasks.yaml 之上。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.local = Path(self._tmp.name) / "tasks.local.yaml"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def raw(self, **overrides):
        data = {
            "id": "demo",
            "stage": "prepare",
            "label": "演示",
            "command": ["scripts/split_annual_reports.py"],
            "params": {"code": {"label": "代码", "type": "codes", "flag": "--code", "repeat": True}},
            "inputs": [],
            "outputs": [],
        }
        data.update(overrides)
        return data

    def test_save_adds_local_task_and_builds_argv(self) -> None:
        saved = tasks_mod.save_local_task(self.raw(), local_path=self.local)
        self.assertEqual(saved.source, "local")
        self.assertEqual(saved.kind, "script")

        merged = tasks_mod.load_tasks(local_path=self.local)
        self.assertIn("demo", merged.ids)
        self.assertEqual(merged.get("demo").source, "local")
        argv = tasks_mod.build_argv(merged.get("demo"), {"code": "600519,000001"})
        self.assertEqual(argv[-4:], ["--code", "600519", "--code", "000001"])

    def test_local_file_is_written_atomically(self) -> None:
        tasks_mod.save_local_task(self.raw(), local_path=self.local)
        self.assertTrue(self.local.is_file())
        self.assertFalse(self.local.with_name(self.local.name + ".tmp").exists())
        self.assertIn("demo", self.local.read_text(encoding="utf-8"))

    def test_local_can_override_script_task(self) -> None:
        tasks_mod.save_local_task(self.raw(id="split_annual"), local_path=self.local)
        merged = tasks_mod.load_tasks(local_path=self.local)
        self.assertEqual(merged.get("split_annual").source, "local")

        tasks_mod.delete_local_task("split_annual", local_path=self.local)
        merged = tasks_mod.load_tasks(local_path=self.local)
        self.assertEqual(merged.get("split_annual").source, "config")

    def test_builtin_cannot_be_overridden(self) -> None:
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.save_local_task(self.raw(id="ingest"), local_path=self.local)

    def test_missing_script_is_rejected(self) -> None:
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.save_local_task(self.raw(command=["scripts/nope.py"]), local_path=self.local)
        self.assertFalse(self.local.is_file())

    def test_unknown_key_is_rejected(self) -> None:
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.save_local_task(self.raw(evil="rm"), local_path=self.local)

    def test_delete_unknown_local_task_is_rejected(self) -> None:
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.delete_local_task("demo", local_path=self.local)

    def test_delete_that_breaks_requires_is_rejected(self) -> None:
        tasks_mod.save_local_task(self.raw(id="demo_a"), local_path=self.local)
        tasks_mod.save_local_task(
            self.raw(id="demo_b", requires=["demo_a"]), local_path=self.local
        )
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.delete_local_task("demo_a", local_path=self.local)
        self.assertIn("demo_a", tasks_mod.load_tasks(local_path=self.local).ids)

    def test_delete_last_local_task_removes_file(self) -> None:
        tasks_mod.save_local_task(self.raw(), local_path=self.local)
        self.assertTrue(self.local.is_file())
        tasks_mod.delete_local_task("demo", local_path=self.local)
        self.assertFalse(self.local.is_file())

    def test_explicit_path_skips_local_layer(self) -> None:
        tasks_mod.save_local_task(self.raw(), local_path=self.local)
        base = tasks_mod.load_tasks(path=tasks_mod.DEFAULT_TASKS_PATH)
        self.assertNotIn("demo", base.ids)


class ScriptScanTests(unittest.TestCase):
    """argparse 静态扫描：只读 AST，不执行脚本。"""

    def scan(self, source: str):
        params: dict[str, dict] = {}
        warnings: list[str] = []
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
                tasks_mod._collect_call(node, params, warnings)
        return params, warnings

    def test_common_argparse_shapes(self) -> None:
        params, warnings = self.scan(
            """
parser.add_argument("--stock", required=True, help="股票代码")
parser.add_argument("--start", type=int)
parser.add_argument("--delay", type=float)
parser.add_argument("--dump", action="store_true")
parser.add_argument("--mode", choices=["a", "b"])
parser.add_argument("-c", "--code", action="append")
parser.add_argument("pdfs", nargs="*")
"""
        )
        self.assertEqual(params["stock"]["flag"], "--stock")
        self.assertTrue(params["stock"]["required"])
        self.assertEqual(params["stock"]["help"], "股票代码")
        self.assertEqual(params["start"]["type"], "int")
        self.assertEqual(params["delay"]["type"], "float")
        self.assertEqual(params["dump"]["type"], "bool")
        self.assertEqual(params["mode"]["type"], "enum")
        self.assertEqual(params["mode"]["values"], ["a", "b"])
        self.assertEqual(params["code"]["type"], "codes")
        self.assertTrue(params["code"]["repeat"])
        self.assertEqual(params["pdfs"]["flag"], "")
        self.assertTrue(any("nargs" in item for item in warnings))

    def test_help_flag_is_skipped(self) -> None:
        params, _ = self.scan('parser.add_argument("-h", "--help", help="帮助")')
        self.assertEqual(params, {})

    def test_dest_overrides_name(self) -> None:
        params, _ = self.scan('parser.add_argument("--type", dest="report_type")')
        self.assertIn("report_type", params)

    def test_path_type_prefills_file_path_with_ambiguity_warning(self) -> None:
        params, warnings = self.scan('parser.add_argument("--pdf", type=Path)')
        self.assertEqual(params["pdf"]["type"], "file_path")
        self.assertTrue(any("文件还是目录" in item for item in warnings))

        params, _ = self.scan('parser.add_argument("--pdf", type=pathlib.Path)')
        self.assertEqual(params["pdf"]["type"], "file_path")

    def test_project_script_and_guards(self) -> None:
        result = tasks_mod.inspect_script("scripts/split_annual_reports.py")
        names = {item["name"] for item in result["params"]}
        self.assertIn("code", names)
        self.assertTrue(any(item["path"].endswith("split_annual_reports.py") for item in tasks_mod.list_scripts()))
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.inspect_script("../main.py")
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.inspect_script("scripts/nope.py")


if __name__ == "__main__":
    unittest.main()
