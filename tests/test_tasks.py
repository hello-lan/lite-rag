"""tasks.yaml：参数校验与 argv 构建。不启动子进程，只验证拼出来的命令。"""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from workflow import tasks as tasks_mod
from workflow.runner import Job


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

    def test_directory_path_is_passed_unchanged(self) -> None:
        task = make_task(
            params={
                "source": {
                    "label": "源文件夹",
                    "type": "directory_path",
                    "flag": "--source",
                }
            }
        )
        argv = tasks_mod.build_argv(task, {"source": "corpus/annual_reports"})
        self.assertEqual(argv[-2:], ["--source", "corpus/annual_reports"])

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

    def test_standard_input_output_enables_file_worker(self) -> None:
        task = make_task(
            params={
                "input": {"label": "输入", "type": "path", "flag": "--input"},
                "output": {
                    "label": "输出",
                    "type": "directory_path",
                    "flag": "--output",
                },
            },
            input_extensions=["pdf", ".JSON"],
            dedupe_inputs=True,
        )
        self.assertTrue(task.file_worker)
        self.assertEqual(task.input_extensions, (".pdf", ".json"))
        self.assertTrue(task.dedupe_inputs)


class ProjectTasksTests(unittest.TestCase):
    """仓库里的 tasks.yaml 本身要能读、能拼出可执行命令。"""

    def setUp(self) -> None:
        # 显式只读 tasks.yaml，避免开发者本地的 tasks.local.yaml 影响断言。
        self.tasks = tasks_mod.load_tasks(path=tasks_mod.DEFAULT_TASKS_PATH)

    def test_expected_tasks_exist(self) -> None:
        self.assertEqual(
            list(self.tasks.ids),
            [
                "upload_pdf",
                "ingest",
                "reembed",
                "schema_apply",
            ],
        )

    def test_project_config_only_contains_builtin_tasks(self) -> None:
        builtins = {
            "upload_pdf": "upload",
            "ingest": "ingest",
            "reembed": "reembed",
            "schema_apply": "schema_apply",
        }
        self.assertEqual(
            {task_id: task.builtin for task_id, task in self.tasks.items.items()},
            builtins,
        )
        self.assertTrue(all(task.kind == "builtin" for task in self.tasks.items.values()))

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


class ProgressReportingTests(unittest.TestCase):
    def test_script_progress_line_sets_determinate_mode(self) -> None:
        job = Job("script")
        tasks_mod._handle_line("@@PROGRESS 0.35 正在处理 3/10", job)

        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 0.35)
        self.assertEqual(snapshot["progress_mode"], "determinate")
        self.assertEqual(snapshot["message"], "正在处理 3/10")
        self.assertEqual(snapshot["logs"], [])

    def test_builtin_ingest_wires_progress_callback(self) -> None:
        task = tasks_mod.load_tasks().get("ingest")
        job = Job("ingest")
        with mock.patch("lite_rag.ingest.ingest_split_documents") as ingest:
            tasks_mod.run_builtin(
                job,
                task,
                {
                    "directory": "corpus/03_splited",
                    "knowledge_base": "financial_report",
                    "mode": "normal",
                },
                {},
            )

        callback = ingest.call_args.kwargs["on_progress"]
        callback(0.5, "处理到一半")
        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 0.5)
        self.assertEqual(snapshot["progress_mode"], "determinate")
        self.assertEqual(snapshot["message"], "处理到一半")

    def test_builtin_reembed_wires_progress_callback(self) -> None:
        task = tasks_mod.load_tasks().get("reembed")
        job = Job("reembed")
        with mock.patch("lite_rag.ingest.reembed_vectors") as reembed:
            tasks_mod.run_builtin(job, task, {}, {})

        callback = reembed.call_args.kwargs["on_progress"]
        callback(0.75, "正在生成向量")
        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 0.75)
        self.assertEqual(snapshot["progress_mode"], "determinate")

    def test_builtin_schema_apply_reports_bm25_stage(self) -> None:
        task = tasks_mod.load_tasks().get("schema_apply")
        job = Job("schema_apply")
        cfg = {"_root": Path.cwd(), "paths": {"meta_db": "data/meta.db"}}
        loaded = SimpleNamespace(
            scopes={"financial_report": SimpleNamespace(fields={})},
            names=["financial_report"],
        )

        def rebuild(_conn, _cfg, *, on_progress):
            on_progress(0.5, "BM25 半程")
            return 4

        with (
            mock.patch("lite_rag.schema.apply_ddl", return_value=True),
            mock.patch("lite_rag.store.open_chroma", return_value=mock.sentinel.client),
            mock.patch("lite_rag.store.ensure_collections"),
            mock.patch("lite_rag.store.connect_db", return_value=mock.Mock()),
            mock.patch("lite_rag.store.rebuild_all_bm25", side_effect=rebuild),
            mock.patch("lite_rag.schema.reload_schema", return_value=loaded),
        ):
            result = tasks_mod.run_builtin(job, task, {}, cfg)

        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 0.98)
        self.assertEqual(snapshot["progress_mode"], "determinate")
        self.assertEqual(snapshot["message"], "正在重新加载知识库定义")
        self.assertEqual(result["scopes"], ["financial_report"])


class FileWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "source"
        self.output = self.root / "output"
        self.source.mkdir()
        self.task = make_task(
            params={
                "input": {"label": "输入", "type": "path", "flag": "--input", "required": True},
                "output": {
                    "label": "输出",
                    "type": "directory_path",
                    "flag": "--output",
                    "required": True,
                },
            },
            input_extensions=[".pdf"],
            dedupe_inputs=True,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _values(self) -> dict[str, str]:
        return {"input": str(self.source), "output": str(self.output)}

    def test_discovers_directory_files_and_skips_hidden_and_duplicates(self) -> None:
        (self.source / "a.pdf").write_bytes(b"same")
        (self.source / "b.pdf").write_bytes(b"same")
        (self.source / "c.txt").write_text("ignored", encoding="utf-8")
        hidden = self.source / ".hidden"
        hidden.mkdir()
        (hidden / "d.pdf").write_bytes(b"hidden")

        items, output, input_root = tasks_mod._discover_file_items(
            self.task, self._values(), {"_root": self.root}
        )

        self.assertEqual(output, self.output.resolve())
        self.assertEqual(input_root, self.source.resolve())
        self.assertEqual([item.path.name for item in items], ["a.pdf", "b.pdf"])
        self.assertEqual(items[0].skip_reason, "")
        self.assertIn("内容重复", items[1].skip_reason)

    def test_file_worker_counts_success_failure_and_skip(self) -> None:
        first = self.source / "a.pdf"
        second = self.source / "b.pdf"
        third = self.source / "c.pdf"
        for path in (first, second, third):
            path.write_bytes(path.name.encode("utf-8"))
        self.output.mkdir()
        (self.output / "existing.json").write_text("{}", encoding="utf-8")

        def fake_process(_job, argv, _cfg, _on_line):
            input_path = Path(argv[argv.index("--input") + 1])
            output_root = Path(argv[argv.index("--output") + 1])
            if input_path.name == "b.pdf":
                return 1
            if input_path.name == "c.pdf":
                return 0
            (output_root / f"{input_path.stem}.json").write_text(
                '{"ok": true}', encoding="utf-8"
            )
            return 0

        job = Job("demo")
        with mock.patch.object(tasks_mod, "_run_process", side_effect=fake_process):
            result = tasks_mod.run_file_worker(job, self.task, self._values(), {"_root": self.root})

        self.assertEqual(
            result,
            {
                "total": 3,
                "succeeded": 1,
                "failed": 1,
                "skipped": 1,
                "failures": [
                    {
                        "input": "b.pdf",
                        "message": "脚本执行异常",
                        "changed_outputs": [],
                    }
                ],
            },
        )
        snapshot = job.snapshot()
        self.assertEqual(snapshot["progress"], 1.0)
        self.assertEqual(snapshot["progress_mode"], "determinate")
        self.assertIn("共 3，成功 1，失败 1，跳过 1", snapshot["message"])

    def test_single_file_input_runs_once_and_empty_directory_completes(self) -> None:
        pdf = self.source / "only.pdf"
        pdf.write_bytes(b"pdf")
        job = Job("demo")

        def fake_process(_job, argv, _cfg, _on_line):
            output = Path(argv[argv.index("--output") + 1])
            (output / "result.json").write_text("{}", encoding="utf-8")
            return 0

        with mock.patch.object(tasks_mod, "_run_process", side_effect=fake_process) as run:
            result = tasks_mod.run_file_worker(
                job,
                self.task,
                {"input": str(pdf), "output": str(self.output)},
                {"_root": self.root},
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(run.call_count, 1)

        empty = self.root / "empty"
        empty.mkdir()
        empty_job = Job("demo")
        empty_result = tasks_mod.run_file_worker(
            empty_job,
            self.task,
            {"input": str(empty), "output": str(self.output)},
            {"_root": self.root},
        )
        self.assertEqual(empty_result["total"], 0)
        self.assertEqual(empty_job.snapshot()["message"], "未发现可处理文件")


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
        base = Path(self._tmp.name) / "tasks.yaml"
        base.write_text(
            "tasks:\n"
            "  - id: demo\n"
            "    command: [scripts/split_annual_reports.py]\n",
            encoding="utf-8",
        )
        with mock.patch.object(tasks_mod, "DEFAULT_TASKS_PATH", str(base)):
            tasks_mod.save_local_task(self.raw(), local_path=self.local)
            merged = tasks_mod.load_tasks(local_path=self.local)
            self.assertEqual(merged.get("demo").source, "local")

            tasks_mod.delete_local_task("demo", local_path=self.local)
            merged = tasks_mod.load_tasks(local_path=self.local)
            self.assertEqual(merged.get("demo").source, "config")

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
        self.assertIn("input", names)
        self.assertIn("output", names)
        types = {item["name"]: item["type"] for item in result["params"]}
        self.assertEqual(types["input"], "path")
        self.assertEqual(types["output"], "directory_path")
        self.assertTrue(any(item["path"].endswith("split_annual_reports.py") for item in tasks_mod.list_scripts()))
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.inspect_script("../main.py")
        with self.assertRaises(tasks_mod.TaskError):
            tasks_mod.inspect_script("scripts/nope.py")


if __name__ == "__main__":
    unittest.main()
