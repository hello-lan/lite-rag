"""管理页面 HTML 与静态资源缓存版本。"""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


class PageCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(create_app(keep_model=False))

    def tearDown(self) -> None:
        self.client.close()

    def test_index_page_is_not_cached_and_assets_use_content_hash(self) -> None:
        response = self.client.get("/index-build")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["pragma"], "no-cache")

        matched = re.search(r"/static/js/tasks\.js\?v=([0-9a-f]+)", response.text)
        self.assertIsNotNone(matched)
        target = Path(__file__).resolve().parent.parent / "app/static/js/tasks.js"
        expected = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
        self.assertEqual(matched.group(1), expected)

        picker = re.search(
            r"/static/js/directory-picker\.js\?v=([0-9a-f]+)", response.text
        )
        self.assertIsNotNone(picker)
        picker_target = (
            Path(__file__).resolve().parent.parent
            / "app/static/js/directory-picker.js"
        )
        picker_expected = hashlib.sha256(picker_target.read_bytes()).hexdigest()[:16]
        self.assertEqual(picker.group(1), picker_expected)

        file_picker = re.search(
            r"/static/js/file-picker\.js\?v=([0-9a-f]+)", response.text
        )
        self.assertIsNotNone(file_picker)
        file_picker_target = (
            Path(__file__).resolve().parent.parent
            / "app/static/js/file-picker.js"
        )
        file_picker_expected = hashlib.sha256(
            file_picker_target.read_bytes()
        ).hexdigest()[:16]
        self.assertEqual(file_picker.group(1), file_picker_expected)

    def test_corpus_prepare_loads_file_picker(self) -> None:
        response = self.client.get("/corpus-prepare")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response.text, r"/static/js/file-picker\.js\?v=[0-9a-f]+")

    def test_corpus_task_config_uses_progressive_panel(self) -> None:
        response = self.client.get("/corpus-prepare")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response.text, r"/static/js/task-config\.js\?v=[0-9a-f]+")

        source = (
            Path(__file__).resolve().parent.parent
            / "app/static/js/task-config.js"
        ).read_text(encoding="utf-8")
        self.assertIn('data-role="param-summary"', source)
        self.assertIn('class="config-advanced"', source)
        self.assertIn("高级设置", source)
        self.assertIn("/api/scripts/inspect", source)
        self.assertIn('readonly aria-readonly="true"', source)
        self.assertLess(
            source.index("<span>命令行参数</span>"),
            source.index("<span>显示名</span>"),
        )
        self.assertNotIn("扫描参数并预填", source)

    def test_index_page_contains_guided_workbench(self) -> None:
        response = self.client.get("/index-build")
        self.assertEqual(response.status_code, 200)
        for element_id in (
            "import-workbench",
            "ingest-directory",
            "ingest-knowledge-base",
            "ingest-precheck",
            "ingest-run",
            "index-health",
            "scope-health-grid",
            "run-rows",
        ):
            self.assertIn(f'id="{element_id}"', response.text)
        self.assertIn("开始向量化", response.text)
        self.assertIn("知识库健康", response.text)

    def test_overview_page_contains_outcome_story(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        for element_id in (
            "overview-error",
            "outcome-title",
            "hero-metrics",
            "source-progress-track",
            "next-action-link",
            "scope-overview-grid",
            "workflow-stages",
            "recent-runs",
        ):
            self.assertIn(f'id="{element_id}"', response.text)
        self.assertIn("知识库建设成果", response.text)
        self.assertIn("源语料建设进度", response.text)
        self.assertNotIn("BM25 索引", response.text)

    def test_store_inspect_page_contains_trace_workbench(self) -> None:
        response = self.client.get("/store-inspect")
        self.assertEqual(response.status_code, 200)
        for element_id in (
            "inspect-scope",
            "inspect-q",
            "inspect-filters",
            "inspect-context",
            "panel-docs",
            "panel-chunks",
            "panel-vectors",
            "inspector",
            "inspector-body",
        ):
            self.assertIn(f'id="{element_id}"', response.text)
        self.assertIn("只读数据工作台", response.text)
        self.assertIn("筛选字段", response.text)
        self.assertIn("向量条目", response.text)

        matched = re.search(r"/static/js/store-inspect\.js\?v=([0-9a-f]+)", response.text)
        self.assertIsNotNone(matched)
        target = Path(__file__).resolve().parent.parent / "app/static/js/store-inspect.js"
        self.assertEqual(matched.group(1), hashlib.sha256(target.read_bytes()).hexdigest()[:16])


if __name__ == "__main__":
    unittest.main()
