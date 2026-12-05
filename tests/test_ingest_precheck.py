"""导入目录与目标知识库的严格格式预检。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lite_rag import ingest, schema
from lite_rag.documents import load_split_file_checked


def make_cfg(root: Path) -> dict:
    return {
        "_root": root,
        "paths": {
            "split_dir": "corpus/03_splited",
            "meta_db": "data/meta.db",
            "chroma_dir": "data/chroma",
        },
        "embedding": {"model_name": "test-model"},
    }


def financial_meta(**overrides) -> dict:
    data = {
        "scope": "financial_report",
        "doc_type": "filing",
        "title": "示例年报",
        "stock_name": "示例公司",
        "stock_code": "000333",
        "period": "2024",
        "section": "profile",
        "published_on": "2024-03-30",
    }
    data.update(overrides)
    return data


def knowledge_meta(**overrides) -> dict:
    data = {
        "scope": "knowledge",
        "doc_type": "investment_theory",
        "title": "示例理论",
        "year": 2024,
        "figure": "buffett",
        "occasion": "letter",
        "published_on": "2024-03-30",
    }
    data.update(overrides)
    return data


class IngestPrecheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        self.directory = self.root / "corpus" / "03_splited" / "target"
        self.directory.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, meta: dict, chunks: list[dict], *, split: str = "v1") -> Path:
        data = {"split": split, "meta": meta, "chunks": chunks}
        path = self.directory / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_valid_file_passes_and_returns_contract(self) -> None:
        self.write("annual.json", financial_meta(), [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["file_count"], 1)
        self.assertEqual(report["chunk_count"], 1)
        self.assertEqual(report["contract"]["example"]["meta"]["stock_code"], "000333")
        self.assertEqual(
            report["contract"]["required_by_doc_type"][0]["conditional"][0]["field"],
            "entity",
        )

    def test_precheck_reports_file_progress(self) -> None:
        self.write("one.json", financial_meta(), [{"text": "正文"}])
        self.write("two.json", financial_meta(), [{"text": "正文"}])
        events: list[tuple[float, str]] = []
        report = ingest.check_split_directory(
            self.cfg,
            self.directory,
            "financial_report",
            on_progress=lambda ratio, message: events.append((ratio, message)),
        )

        self.assertTrue(report["ok"], report)
        self.assertEqual(events[0][0], 0.0)
        self.assertEqual(events[-1][0], 1.0)
        self.assertIn("1/2", events[0][1])
        self.assertIn("2/2", events[-1][1])

    def test_scope_mismatch_is_rejected(self) -> None:
        self.write("annual.json", financial_meta(), [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "knowledge")
        self.assertFalse(report["ok"])
        self.assertIn("目标知识库 knowledge 不一致", report["errors"][0]["message"])

    def test_missing_required_field_reports_chunk_location(self) -> None:
        meta = financial_meta()
        meta.pop("published_on")
        self.write("annual.json", meta, [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"][0]["loc"], "chunks[0]")
        self.assertIn("published_on", report["errors"][0]["message"])

    def test_conditional_entity_is_required_for_financial_sections(self) -> None:
        meta = financial_meta(section="financials")
        self.write("annual.json", meta, [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertIn("entity", report["errors"][0]["message"])

    def test_chunk_override_can_supply_conditional_field(self) -> None:
        meta = financial_meta(section="financials")
        self.write(
            "annual.json",
            meta,
            [{"text": "正文", "entity": "consolidated"}],
        )
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertTrue(report["ok"], report)

    def test_knowledge_type_conditional_fields(self) -> None:
        self.write("theory.json", knowledge_meta(), [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "knowledge")
        self.assertTrue(report["ok"], report)

        beginner = knowledge_meta(doc_type="beginner")
        beginner.pop("figure")
        beginner.pop("occasion")
        self.write("beginner.json", beginner, [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "knowledge")
        self.assertTrue(report["ok"], report)

    def test_investor_material_extra_known_field_is_warning(self) -> None:
        meta = {
            "scope": "investor_materials",
            "doc_type": "ir_activities",
            "title": "示例",
            "stock_name": "示例公司",
            "stock_code": "000333",
            "year": 2024,
            "published_on": "2024-03-30",
        }
        self.write("ir.json", meta, [{"text": "正文"}])
        report = ingest.check_split_directory(
            self.cfg, self.directory, "investor_materials"
        )
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["warnings"])
        self.assertIn("不属于 investor_materials", report["warnings"][0]["message"])

    def test_empty_required_value_is_rejected(self) -> None:
        meta = financial_meta(stock_name="")
        self.write("annual.json", meta, [{"text": "正文"}])
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertIn("stock_name", report["errors"][0]["message"])

    def test_strict_mode_requires_split_and_rejects_unknown_fields(self) -> None:
        path = self.directory / "annual.json"
        path.write_text(
            json.dumps(
                {
                    "meta": financial_meta(unknown_field="x"),
                    "chunks": [{"text": "正文"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertIn("split", report["errors"][0]["message"])

        self.write(
            "annual.json",
            financial_meta(unknown_field="x"),
            [{"text": "正文"}],
        )
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertIn("不认识的文首字段", report["errors"][0]["message"])

    def test_invalid_json_and_empty_directory_are_reported(self) -> None:
        (self.directory / "broken.json").write_text("{", encoding="utf-8")
        report = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(report["ok"])
        self.assertIn("JSON 无法解析", report["errors"][0]["message"])

        (self.directory / "broken.json").unlink()
        empty = ingest.check_split_directory(self.cfg, self.directory, "financial_report")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["errors"][0]["loc"], "directory")

    def test_directory_outside_project_is_rejected(self) -> None:
        project = self.root / "project"
        outside = self.root / "outside"
        project.mkdir()
        outside.mkdir()
        self.write("annual.json", financial_meta(), [{"text": "正文"}])
        with self.assertRaisesRegex(ValueError, "项目根目录内"):
            ingest.check_split_directory(make_cfg(project), outside, "financial_report")

    def test_target_aware_loader_returns_warnings(self) -> None:
        path = self.write(
            "investor.json",
            {
                "scope": "investor_materials",
                "doc_type": "news",
                "stock_name": "示例公司",
                "stock_code": "000333",
                "year": 2025,
                "published_on": "2025-01-01",
            },
            [{"text": "正文"}],
        )
        texts, docs, split, warnings = load_split_file_checked(
            path, expected_scope="investor_materials"
        )
        self.assertEqual(texts, ["正文"])
        self.assertEqual(docs[0].doc_type, "news")
        self.assertEqual(split, "v1")
        self.assertTrue(warnings)


class IngestSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        self.directory = self.root / "corpus" / "03_splited" / "target"
        self.directory.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_invalid_format_aborts_before_prune_or_database_access(self) -> None:
        meta = financial_meta()
        meta.pop("published_on")
        path = self.directory / "annual.json"
        path.write_text(
            json.dumps(
                {"split": "v1", "meta": meta, "chunks": [{"text": "正文"}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with mock.patch.object(ingest, "prune_missing") as prune:
            with self.assertRaises(SystemExit):
                ingest.ingest_split_documents(
                    self.cfg,
                    force=False,
                    check=False,
                    split_dir=self.directory,
                    knowledge_base="financial_report",
                )
        prune.assert_not_called()
        self.assertFalse((self.root / "data" / "meta.db").exists())

    def test_prune_missing_only_touches_target_scope(self) -> None:
        rows = [
            {
                "scope": "financial_report",
                "source_path": "financial.json",
                "source_doc_id": "financial",
                "source_name": "financial.json",
            },
            {
                "scope": "knowledge",
                "source_path": "knowledge.json",
                "source_doc_id": "knowledge",
                "source_name": "knowledge.json",
            },
        ]
        with mock.patch.object(ingest, "list_source_docs", return_value=rows):
            with mock.patch.object(ingest, "delete_doc") as delete:
                removed = ingest.prune_missing(
                    None,
                    None,
                    self.cfg,
                    live_ids=set(),
                    root=self.root,
                    only_scope="financial_report",
                )
        self.assertEqual(removed, 1)
        delete.assert_called_once()
        self.assertEqual(delete.call_args.args[3], "financial")

    def test_contract_covers_every_schema_doc_type(self) -> None:
        for scope in schema.load_schema().scopes:
            contract = ingest.ingest_contract(scope)
            covered = {item["doc_type"] for item in contract["required_by_doc_type"]}
            self.assertEqual(covered, set(schema.scope(scope).types))


if __name__ == "__main__":
    unittest.main()
