"""只读浏览：sqlite 分页、过滤、scope 校验；语料文件对照。用临时库，不碰真实索引。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import explorer
from lite_rag import schema as schema_mod
from lite_rag.meta import doc_meta_from_fields
from lite_rag.store import connect_db, init_meta_db, insert_chunks


def make_cfg(root: Path) -> dict:
    return {
        "_root": root,
        "paths": {
            "meta_db": "data/meta.db",
            "chroma_dir": "data/chroma",
            "raw_annual_dir": "corpus/01_raw/annual_reports",
            "split_annual_dir": "corpus/03_splited/annual_reports",
        },
    }


class ExplorerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        db_path = self.root / "data" / "meta.db"
        init_meta_db(db_path)
        conn = connect_db(db_path)
        try:
            filing = doc_meta_from_fields(
                {
                    "scope": "financial_report",
                    "doc_type": "filing",
                    "title": "分众传媒2023年年度报告",
                    "stock_name": "分众传媒",
                    "stock_code": "002027",
                    "period": "2023",
                }
            )
            insert_chunks(
                conn,
                source_doc_id="doc-filing",
                source_name="002027_2023年年度报告_2023.json",
                source_path="corpus/03_splited/annual_reports/002027/002027_2023.json",
                texts=["2023年毛利率为 65%", "公司主要风险是广告需求波动"],
                split_cfg="annual-outline-v4",
                embed_model_name="test",
                docs=[filing, filing],
            )
            knowledge = doc_meta_from_fields(
                {
                    "scope": "knowledge",
                    "doc_type": "investment_theory",
                    "title": "安全边际",
                    "year": 2018,
                    "figure": "唐朝",
                    "occasion": "article",
                }
            )
            insert_chunks(
                conn,
                source_doc_id="doc-knowledge",
                source_name="安全边际.md",
                source_path="corpus/03_splited/theory/安全边际.md",
                texts=["安全边际是价格与价值之间的差"],
                split_cfg="tangshufang-md-v1",
                embed_model_name="test",
                docs=[knowledge],
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_db_stats_counts(self) -> None:
        stats = explorer.db_stats(self.cfg)
        self.assertTrue(stats["ready"])
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["scopes"]["financial_report"]["chunks"], 2)
        self.assertEqual(stats["scopes"]["financial_report"]["docs"], 1)
        self.assertEqual(stats["scopes"]["financial_report"]["models"], ["test"])
        self.assertEqual(stats["scopes"]["knowledge"]["chunks"], 1)
        self.assertEqual(stats["scopes"]["investor_materials"]["chunks"], 0)

    def test_overview_adds_per_scope_vector_state(self) -> None:
        schema = schema_mod.load_schema()
        collections = [
            {
                "name": schema.scope("financial_report").collection,
                "count": 2,
                "doc_types": list(schema.scope("financial_report").doc_types),
                "configured": True,
            },
            {
                "name": schema.scope("knowledge").collection,
                "count": None,
                "doc_types": list(schema.scope("knowledge").doc_types),
                "configured": True,
            },
        ]
        with mock.patch.object(
            explorer, "chroma_collections", return_value={"collections": collections}
        ):
            data = explorer.overview(self.cfg)

        filing = data["db"]["scopes"]["financial_report"]
        self.assertEqual(filing["collection"], schema.scope("financial_report").collection)
        self.assertEqual(filing["vectors"], 2)
        self.assertFalse(filing["vector_unknown"])

        knowledge = data["db"]["scopes"]["knowledge"]
        self.assertIsNone(knowledge["vectors"])
        self.assertTrue(knowledge["vector_unknown"])

    def test_db_stats_without_db(self) -> None:
        cfg = make_cfg(self.root / "empty")
        self.assertFalse(explorer.db_stats(cfg)["ready"])

    def test_list_rows_pagination(self) -> None:
        first = explorer.list_rows(self.cfg, scope="financial_report", page=1, size=1)
        second = explorer.list_rows(self.cfg, scope="financial_report", page=2, size=1)
        self.assertEqual(first["total"], 2)
        self.assertEqual(first["pages"], 2)
        self.assertEqual(len(first["rows"]), 1)
        self.assertNotEqual(first["rows"][0]["id"], second["rows"][0]["id"])

    def test_list_rows_keyword_filter(self) -> None:
        data = explorer.list_rows(self.cfg, scope="financial_report", q="毛利率")
        self.assertEqual(data["total"], 1)
        self.assertIn("毛利率", data["rows"][0]["chunk_text"])

    def test_list_rows_stock_filter(self) -> None:
        data = explorer.list_rows(self.cfg, scope="financial_report", stock_code="002027")
        self.assertEqual(data["total"], 2)
        empty = explorer.list_rows(self.cfg, scope="financial_report", stock_code="600519")
        self.assertEqual(empty["total"], 0)

    def test_list_rows_rejects_unknown_scope(self) -> None:
        with self.assertRaises(explorer.ExplorerError):
            explorer.list_rows(self.cfg, scope="chunks")

    def test_list_docs_aggregates(self) -> None:
        data = explorer.list_docs(self.cfg, scope="financial_report")
        self.assertEqual(len(data["docs"]), 1)
        doc = data["docs"][0]
        self.assertEqual(doc["chunks"], 2)
        self.assertEqual(doc["stock_code"], "002027")

    def test_scope_chunks(self) -> None:
        counts = explorer.scope_chunks(self.cfg)
        self.assertEqual(counts["financial_report"], 2)
        self.assertEqual(counts["knowledge"], 1)

    def test_sources_marks_split_state(self) -> None:
        raw_dir = self.root / "corpus" / "01_raw" / "annual_reports" / "002027"
        raw_dir.mkdir(parents=True)
        pdf = raw_dir / "002027_2025年年度报告_2025.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        (raw_dir / "002027_2024年年度报告_2024.pdf").write_bytes(b"%PDF-1.4")
        split_dir = self.root / "corpus" / "03_splited" / "annual_reports" / "002027"
        split_dir.mkdir(parents=True)
        (split_dir / "002027_2025年年度报告_2025.json").write_text("{}", encoding="utf-8")

        data = explorer.sources(self.cfg)
        self.assertEqual(data["pdf_count"], 2)
        self.assertEqual(data["json_count"], 1)
        by_name = {item["filename"]: item for item in data["files"]}
        self.assertTrue(by_name["002027_2025年年度报告_2025.pdf"]["split_exists"])
        self.assertFalse(by_name["002027_2024年年度报告_2024.pdf"]["split_exists"])

    def test_chroma_items_rejects_unknown_collection(self) -> None:
        with self.assertRaises(explorer.ExplorerError):
            explorer.chroma_items(self.cfg, name="../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
