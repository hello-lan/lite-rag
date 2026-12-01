"""流水线状态聚合：采集 / 切分 / 入库 / 验证四个阶段的判定。用临时目录，不碰真实索引。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import workflow
from lite_rag import status as status_module
from lite_rag.documents import source_doc_id
from lite_rag.ingest import split_scan_dirs
from lite_rag.meta import doc_meta_from_fields
from lite_rag.store import connect_db, init_meta_db, insert_chunks


def make_cfg(root: Path, *, model_name: str = "models/bge-m3") -> dict:
    return {
        "_root": root,
        "embedding": {"model_name": model_name},
        "paths": {
            "split_dir": "corpus/03_splited",
            "meta_db": "data/meta.db",
            "chroma_dir": "data/chroma",
            "raw_annual_dir": "corpus/01_raw/annual_reports",
            "split_annual_dir": "corpus/03_splited/annual_reports",
            "segments_annual_dir": "corpus/02_processed/annual_reports",
        },
    }


class WorkflowStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        workflow.invalidate()

    def tearDown(self) -> None:
        workflow.invalidate()
        self._tmp.cleanup()

    # ---- 构造语料 ----
    def _write_pdf(self, code: str = "002027", year: int = 2025) -> Path:
        raw_dir = self.root / "corpus" / "01_raw" / "annual_reports" / code
        raw_dir.mkdir(parents=True, exist_ok=True)
        pdf = raw_dir / f"{code}_{year}年年度报告_{year}.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        return pdf

    def _write_json(self, code: str = "002027", year: int = 2025) -> Path:
        split_dir = self.root / "corpus" / "03_splited" / "annual_reports" / code
        split_dir.mkdir(parents=True, exist_ok=True)
        path = split_dir / f"{code}_{year}年年度报告_{year}.json"
        path.write_text("{}", encoding="utf-8")
        return path

    def _ingest(self, path: Path, *, embed_model: str = "models/bge-m3") -> str:
        db_path = self.root / "data" / "meta.db"
        init_meta_db(db_path)
        _, id_root = split_scan_dirs(self.cfg, str(self.root / "corpus" / "03_splited" / "annual_reports"))
        doc_id = source_doc_id(id_root, path)
        doc = doc_meta_from_fields(
            {
                "scope": "financial_report",
                "doc_type": "filing",
                "title": "分众传媒2025年年度报告",
                "stock_name": "分众传媒",
                "stock_code": "002027",
                "period": "2025",
            }
        )
        conn = connect_db(db_path)
        try:
            insert_chunks(
                conn,
                source_doc_id=doc_id,
                source_name=path.name,
                source_path=path.relative_to(self.root).as_posix(),
                texts=["2025年毛利率为 65%"],
                split_cfg="annual-outline-v4",
                embed_model_name=embed_model,
                docs=[doc],
            )
            conn.commit()
        finally:
            conn.close()
        return doc_id

    def _touch_bm25(self) -> None:
        from lite_rag.store import bm25_paths

        for path in bm25_paths(self.cfg).values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")

    # ---- 场景 ----
    def _stage(self, data: dict, key: str) -> dict:
        return next(item for item in data["stages"] if item["key"] == key)

    def _init_schema(self) -> None:
        """按 schema.yaml 建表，让“结构”阶段通过、后续场景专注于数据。"""
        init_meta_db(self.root / "data" / "meta.db")

    def test_stage_order_starts_with_schema(self) -> None:
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(
            [item["key"] for item in data["stages"]],
            ["schema", "prepare", "index", "verify"],
        )

    def test_empty_project_points_to_schema(self) -> None:
        data = workflow.status(self.cfg, use_cache=False)
        # 先建表（应用结构），再准备数据。
        self.assertEqual(data["next_step"]["key"], "schema")
        self.assertEqual(self._stage(data, "schema")["status"], "warn")
        self.assertEqual(self._stage(data, "prepare")["status"], "todo")
        self.assertEqual(data["counts"]["pdf"], 0)

    def test_empty_but_applied_schema_points_to_prepare(self) -> None:
        self._init_schema()
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["next_step"]["key"], "prepare")
        self.assertEqual(self._stage(data, "schema")["status"], "done")
        self.assertEqual(self._stage(data, "prepare")["status"], "todo")

    def test_pdf_without_json_points_to_split(self) -> None:
        self._init_schema()
        self._write_pdf()
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["counts"]["split_missing"], 1)
        self.assertEqual(data["next_step"]["key"], "prepare")
        self.assertEqual(self._stage(data, "prepare")["status"], "warn")
        self.assertTrue(any(item["title"].endswith("份原始文件待切分") for item in data["todo"]))

    def test_json_without_ingest_points_to_index(self) -> None:
        self._write_pdf()
        self._write_json()
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["counts"]["json"], 1)
        self.assertEqual(data["counts"]["pending_docs"], 1)
        # 还没有 meta.db，先应用结构（建表）才能导入。
        self.assertEqual(data["next_step"]["key"], "schema")
        self.assertEqual(self._stage(data, "schema")["status"], "warn")
        self.assertEqual(self._stage(data, "index")["status"], "warn")

    def test_json_with_schema_applied_points_to_index(self) -> None:
        self._init_schema()
        self._write_pdf()
        self._write_json()
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["next_step"]["key"], "index")
        self.assertEqual(self._stage(data, "schema")["status"], "done")

    def test_ingested_but_bm25_missing_is_an_error(self) -> None:
        self._write_pdf()
        path = self._write_json()
        self._ingest(path)
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["counts"]["ingested_docs"], 1)
        self.assertEqual(data["counts"]["pending_docs"], 0)
        self.assertEqual(data["next_step"]["key"], "index")
        self.assertTrue(data["index"]["bm25_missing"])
        self.assertEqual(self._stage(data, "verify")["status"], "warn")
        self.assertTrue(any(item["level"] == "err" for item in data["todo"]))
        self.assertIn("models/bge-m3", data["index"]["db_models"])

    def test_model_mismatch_is_reported(self) -> None:
        self._write_pdf()
        path = self._write_json()
        self._ingest(path, embed_model="old-model")
        self._touch_bm25()
        with mock.patch.object(status_module, "_vector_total", return_value=(1, 2, False)):
            data = workflow.status(self.cfg, use_cache=False)
        self.assertTrue(data["index"]["model_mismatch"])
        self.assertEqual(data["next_step"]["key"], "index")
        self.assertTrue(any("embedding 模型" in item["title"] for item in data["todo"]))

    def test_all_ready_points_to_verify(self) -> None:
        self._write_pdf()
        path = self._write_json()
        self._ingest(path)
        self._touch_bm25()
        with mock.patch.object(status_module, "_vector_total", return_value=(1, 2, False)):
            data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["next_step"]["key"], "verify")
        self.assertEqual([item["status"] for item in data["stages"]], ["done", "done", "done", "done"])
        self.assertEqual(data["todo"], [])
        self.assertFalse(data["index"]["chroma_mismatch"])

    def test_orphan_docs_are_counted(self) -> None:
        self._write_pdf()
        path = self._write_json()
        self._ingest(path)
        path.unlink()
        data = workflow.status(self.cfg, use_cache=False)
        self.assertEqual(data["counts"]["orphan_docs"], 1)
        # PDF 还在，所以下一步是先重新切分；孤儿文档随后在导入时清理。
        self.assertEqual(data["next_step"]["key"], "prepare")
        self.assertTrue(any("已不在 JSON 目录" in item["title"] for item in data["todo"]))

    def test_cache_returns_same_payload(self) -> None:
        first = workflow.status(self.cfg)
        self._write_pdf()
        cached = workflow.status(self.cfg)
        self.assertEqual(first["generated_at"], cached["generated_at"])
        workflow.invalidate()
        refreshed = workflow.status(self.cfg)
        self.assertIsNot(first, refreshed)
        self.assertEqual(refreshed["counts"]["pdf"], 1)


if __name__ == "__main__":
    unittest.main()
