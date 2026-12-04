"""概览成果聚合与页面接口测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.main import create_app
from app.services import overview
from lite_rag.meta import doc_meta_from_fields
from lite_rag.store import connect_db, init_meta_db, insert_chunks


def make_cfg(root: Path) -> dict:
    return {
        "_root": root,
        "embedding": {"model_name": "test-model"},
        "paths": {
            "meta_db": "data/meta.db",
            "chroma_dir": "data/chroma",
            "split_dir": "corpus/03_splited",
            "raw_annual_dir": "corpus/01_raw/annual_reports",
            "split_annual_dir": "corpus/03_splited/annual_reports",
        },
    }


def workflow_payload() -> dict:
    return {
        "stages": [
            {
                "key": "schema",
                "label": "知识库定义",
                "status": "done",
                "metric": "3 个知识库",
                "detail": "结构一致",
                "href": "/knowledge-base",
            },
            {
                "key": "prepare",
                "label": "语料准备",
                "status": "done",
                "metric": "4 份 JSON",
                "detail": "切分完成",
                "href": "/corpus-prepare",
            },
        ],
        "next_step": {
            "key": "index",
            "label": "继续入库",
            "href": "/index-build",
            "reason": "还有 1 份 JSON 待入库",
        },
        "todo": [],
        "counts": {
            "codes": 2,
            "json": 4,
            "docs": 3,
            "chunks": 4,
            "pending_docs": 1,
            "split_missing": 0,
            "vector_chunks": 4,
        },
        "index": {
            "db_ready": True,
            "bm25_missing": [],
            "model_mismatch": False,
            "chroma_mismatch": False,
            "chroma_unknown": False,
        },
    }


class OverviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        self.db_path = self.root / "data" / "meta.db"
        init_meta_db(self.db_path)
        conn = connect_db(self.db_path)
        try:
            for code, period, chunks in (
                ("600519", "2023", ["一", "二"]),
                ("000001", "2024", ["三"]),
            ):
                meta = doc_meta_from_fields(
                    {
                        "scope": "financial_report",
                        "doc_type": "filing",
                        "title": f"{code} 年报",
                        "stock_name": code,
                        "stock_code": code,
                        "period": period,
                        "section": "mda",
                    }
                )
                insert_chunks(
                    conn,
                    source_doc_id=f"filing-{code}",
                    source_name=f"{code}.json",
                    source_path=f"corpus/03_splited/annual_reports/{code}.json",
                    texts=chunks,
                    split_cfg="test",
                    embed_model_name="test-model",
                    docs=[meta] * len(chunks),
                )
            knowledge = doc_meta_from_fields(
                {
                    "scope": "knowledge",
                    "doc_type": "investment_theory",
                    "title": "投资理论",
                    "year": 2020,
                    "figure": "buffett",
                    "occasion": "article",
                }
            )
            insert_chunks(
                conn,
                source_doc_id="knowledge-one",
                source_name="theory.json",
                source_path="corpus/03_splited/theory.json",
                texts=["长期投资"],
                split_cfg="test",
                embed_model_name="test-model",
                docs=[knowledge],
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_summary_preserves_empty_content_types_and_progress(self) -> None:
        with mock.patch.object(
            overview.status_mod, "status", return_value=workflow_payload()
        ):
            data = overview.summary(self.cfg, recent_runs=[])

        summary = data["summary"]
        self.assertEqual(summary["docs"], 3)
        self.assertEqual(summary["chunks"], 4)
        self.assertEqual(summary["content_types_filled"], 2)
        self.assertEqual(summary["content_types_total"], 7)
        self.assertEqual(summary["built_docs"], 3)
        self.assertEqual(summary["pending_docs"], 1)
        self.assertEqual(summary["build_percent"], 75)
        self.assertEqual(summary["stock_codes"], 2)
        self.assertEqual(summary["source_stock_codes"], 2)

        scopes = {item["scope"]: item for item in data["scopes"]}
        filing = scopes["financial_report"]
        self.assertEqual(filing["docs"], 2)
        self.assertEqual(filing["chunks"], 3)
        self.assertEqual(
            {item["label"]: item["value"] for item in filing["coverage"]},
            {"股票代码": 2, "报告期": 2},
        )
        investor = scopes["investor_materials"]
        self.assertEqual(len(investor["content_types"]), 4)
        self.assertTrue(all(item["docs"] == 0 for item in investor["content_types"]))
        knowledge = scopes["knowledge"]
        self.assertEqual(len(knowledge["content_types"]), 2)
        self.assertEqual(
            {item["value"]: item["docs"] for item in knowledge["content_types"]},
            {"investment_theory": 1, "beginner": 0},
        )

    def test_workflow_failure_keeps_database_outcome(self) -> None:
        with mock.patch.object(
            overview.status_mod, "status", side_effect=RuntimeError("tasks unavailable")
        ):
            data = overview.summary(self.cfg, recent_runs=[])

        self.assertIsNone(data["workflow"])
        self.assertEqual(data["summary"]["docs"], 3)
        self.assertEqual(data["summary"]["chunks"], 4)
        self.assertEqual(data["summary"]["json_total"], None)
        self.assertTrue(
            any(item["code"] == "workflow_unavailable" for item in data["warnings"])
        )

    def test_overview_api_returns_single_aggregate(self) -> None:
        app = create_app(keep_model=False)
        with (
            mock.patch.object(overview.status_mod, "status", return_value=workflow_payload()),
            TestClient(app) as client,
        ):
            app.state.rag.cfg = self.cfg
            response = client.get("/api/overview")

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["summary"]["docs"], 3)
        self.assertEqual(data["workflow"]["state"], "building")
        self.assertEqual(len(data["scopes"]), 3)


if __name__ == "__main__":
    unittest.main()
