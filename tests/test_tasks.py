"""tasks.yaml：参数校验与 argv 构建。不启动子进程，只验证拼出来的命令。"""

from __future__ import annotations

import sys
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
        self.tasks = tasks_mod.load_tasks()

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


if __name__ == "__main__":
    unittest.main()
