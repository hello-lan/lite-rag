"""对外查询接口页面的导航、协议数据和资源版本。"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path
from unittest import mock

import yaml
from fastapi.testclient import TestClient

from app.api import pages
from app.deps import AppState
from app.main import create_app
from lite_rag import schema as schema_mod
from lite_rag.config import load_config

ROOT = Path(__file__).resolve().parent.parent


class QueryApiPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(create_app(keep_model=False))

    def tearDown(self) -> None:
        self.client.close()

    def test_page_is_in_sidebar_and_legacy_topbar_link_is_removed(self) -> None:
        response = self.client.get("/query-api")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertIn('<body data-page="query-api">', response.text)
        self.assertIn('href="/query-api"', response.text)
        self.assertRegex(response.text, r'class="nav-item active" href="/query-api"')
        self.assertNotIn('class="topbar-link"', response.text)
        self.assertNotIn('href="/docs"', response.text)
        self.assertLess(response.text.index(">RAG 问答</a>"), response.text.index(">查询接口</a>"))

    def test_page_contains_only_query_contract_data(self) -> None:
        response = self.client.get("/query-api")
        matched = re.search(
            r'<script id="query-api-data" type="application/json">(.*?)</script>',
            response.text,
            re.S,
        )
        self.assertIsNotNone(matched)
        data = json.loads(matched.group(1))
        scopes = {item["name"]: item for item in data["scopes"]}
        self.assertEqual(
            set(scopes),
            {"financial_report", "investor_materials", "knowledge"},
        )
        self.assertEqual(scopes["financial_report"]["query_path"], "/financial_report/query")
        self.assertEqual(
            scopes["financial_report"]["retrieve_path"],
            "/financial_report/retrieve",
        )
        filing_filters = {item["name"] for item in scopes["financial_report"]["filters"]}
        self.assertEqual(
            filing_filters,
            {"doc_type", "stock_name", "stock_code", "period", "section", "entity"},
        )
        financial_hits = {item["name"] for item in scopes["financial_report"]["hit_fields"]}
        self.assertIn("chunk_text", financial_hits)
        self.assertIn("stock_code", financial_hits)
        self.assertEqual([item["value"] for item in data["modes"]], ["hybrid", "bm25", "vector"])
        self.assertFalse(data["models_stale"])

    def test_page_contains_debug_workbench_and_hashed_script(self) -> None:
        response = self.client.get("/query-api")
        for element_id in (
            "api-base-url",
            "api-scope-tabs",
            "api-operation-tabs",
            "api-request-field-rows",
            "api-debug-form",
            "api-filter-fields",
            "api-hit-fields",
            "api-request-preview",
            "api-response",
        ):
            self.assertIn(f'id="{element_id}"', response.text)
        self.assertIn("生成回答", response.text)
        self.assertIn("仅检索", response.text)
        matched = re.search(r"/static/js/query-api\.js\?v=([0-9a-f]+)", response.text)
        self.assertIsNotNone(matched)
        target = ROOT / "app/static/js/query-api.js"
        self.assertEqual(
            matched.group(1),
            hashlib.sha256(target.read_bytes()).hexdigest()[:16],
        )

    def test_existing_fastapi_docs_remain_reachable(self) -> None:
        response = self.client.get("/docs")
        self.assertEqual(response.status_code, 200)

    def test_contract_uses_startup_model_constraints(self) -> None:
        raw = yaml.safe_load((ROOT / "schema.yaml").read_text(encoding="utf-8"))
        raw["financial_report"]["types"]["new_type"] = "尚未重启的新类型"
        raw["financial_report"]["fields"]["stock_code"]["pattern"] = r"^\d{4}$"
        changed = schema_mod.parse_schema(raw)
        state = AppState(cfg=load_config())
        with mock.patch.object(pages.schema_mod, "load_schema", return_value=changed):
            data = pages.query_api_context(state)

        financial = next(item for item in data["scopes"] if item["name"] == "financial_report")
        by_name = {item["name"]: item for item in financial["filters"]}
        self.assertEqual([item["value"] for item in by_name["doc_type"]["choices"]], ["filing"])
        self.assertEqual(by_name["stock_code"]["pattern"], r"^\d{6}$")


if __name__ == "__main__":
    unittest.main()
