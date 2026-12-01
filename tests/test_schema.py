"""schema.yaml 推导与 DDL 差异：加字段走 ADD COLUMN，删列/改类型必须显式 reset。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lite_rag import schema as schema_mod


def demo_schema(extra: bool = False):
    fields = {
        "chunk_text": {"label": "正文", "role": "embed"},
        "code": {"label": "代码", "role": "meta", "pattern": r"^\d{6}$"},
    }
    if extra:
        fields["year"] = {"label": "年份", "role": "meta", "type": "int", "min": 1900, "max": 2100}
    return schema_mod.parse_schema(
        {
            "demo": {
                "label": "演示语料",
                "types": {"doc": "文档"},
                "fields": fields,
            }
        }
    )


class SchemaGoldenTests(unittest.TestCase):
    """schema.yaml 推导出来的结构必须等于改造前的表结构，防止悄悄改索引语义。"""

    def setUp(self) -> None:
        self.schema = schema_mod.load_schema()

    def test_financial_report_columns(self) -> None:
        scope = self.schema.scope("financial_report")
        self.assertEqual(
            scope.sqlite_columns,
            (
                "id",
                "source_doc_id",
                "source_name",
                "source_path",
                "chunk_idx",
                "split_config",
                "embed_model_name",
                "created_at",
                "doc_type",
                "title",
                "chunk_text",
                "stock_name",
                "stock_code",
                "period",
                "section",
                "entity",
                "published_on",
            ),
        )
        self.assertEqual(scope.embed_field, "chunk_text")
        self.assertEqual(scope.table, "financial_report_chunks")
        self.assertEqual(scope.collection, "financial_report")
        self.assertEqual(scope.bm25, "data/financial_report_bm25.pkl")
        self.assertEqual(
            scope.chroma_fields, ("stock_name", "stock_code", "period", "section", "entity")
        )
        # doc_type 永远可筛选（读 sqlite），单类型语料不进 Chroma。
        self.assertEqual(scope.filter_fields, ("doc_type",) + scope.meta_fields)
        self.assertEqual(
            scope.index_columns,
            ("source_doc_id", "doc_type", "stock_name", "stock_code", "period", "section", "entity"),
        )

    def test_knowledge_chroma_includes_doc_type(self) -> None:
        scope = self.schema.scope("knowledge")
        # 多类型语料共用一个 collection，需要 doc_type 区分。
        self.assertEqual(
            scope.chroma_fields, ("doc_type", "year", "figure", "occasion")
        )
        self.assertNotIn("published_on", scope.filter_fields)
        self.assertIn("published_on", scope.sqlite_columns)

    def test_hit_fields_exclude_embed(self) -> None:
        scope = self.schema.scope("investor_materials")
        names = tuple(item.name for item in scope.extra_fields)
        self.assertNotIn("chunk_text", names)
        self.assertIn("stock_name", names)
        self.assertIn("year", names)

    def test_field_coercion(self) -> None:
        year = self.schema.scope("investor_materials").field("year")
        self.assertEqual(year.coerce("2024"), 2024)
        self.assertEqual(year.coerce(""), 0)
        with self.assertRaises(ValueError):
            year.coerce("1899")
        code = self.schema.scope("financial_report").field("stock_code")
        self.assertEqual(code.coerce("600519"), "600519")
        with self.assertRaises(ValueError):
            code.coerce("60051")
        section = self.schema.scope("financial_report").field("section")
        with self.assertRaises(ValueError):
            section.coerce("unknown")


class DdlPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "data" / "meta.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fresh_database_creates_tables(self) -> None:
        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            plan = schema_mod.plan_ddl(self.db)
        self.assertEqual([step.action for step in plan.steps], ["create"])
        self.assertFalse(plan.destructive)

    def test_added_field_becomes_alter_table(self) -> None:
        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            schema_mod.apply_ddl(self.db)
        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            plan = schema_mod.plan_ddl(self.db)
        self.assertFalse(plan, "刚应用过的结构不应该有差异")

        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO demo_chunks (source_doc_id, source_name, source_path, chunk_idx,"
                " split_config, embed_model_name, chunk_text, code)"
                " VALUES ('d1', 'a.json', 'a.json', 0, 'cfg', 'm', '正文', '600519')"
            )
            conn.commit()
        finally:
            conn.close()

        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema(extra=True)):
            plan = schema_mod.plan_ddl(self.db)
            self.assertEqual([step.action for step in plan.changes], ["add"])
            self.assertEqual(plan.changes[0].column, "year")
            self.assertFalse(plan.destructive)
            rebuilt = schema_mod.apply_ddl(self.db)
        self.assertFalse(rebuilt)

        conn = sqlite3.connect(self.db)
        try:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(demo_chunks)")]
            self.assertIn("year", columns)
            row = conn.execute("SELECT chunk_text, code, year FROM demo_chunks").fetchone()
            self.assertEqual(row, ("正文", "600519", 0))
        finally:
            conn.close()

    def test_extra_column_requires_reset(self) -> None:
        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            schema_mod.apply_ddl(self.db)
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("ALTER TABLE demo_chunks ADD COLUMN legacy TEXT")
            conn.commit()
        finally:
            conn.close()

        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            plan = schema_mod.plan_ddl(self.db)
            self.assertTrue(plan.destructive)
            self.assertTrue(any("多了列" in step.detail for step in plan.changes))
            with self.assertRaises(SystemExit):
                schema_mod.apply_ddl(self.db)
            self.assertTrue(schema_mod.apply_ddl(self.db, reset=True))

    def test_legacy_table_forces_reset(self) -> None:
        self.db.parent.mkdir(parents=True)
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("CREATE TABLE chunks (id INTEGER)")
            conn.commit()
        finally:
            conn.close()
        with mock.patch.object(schema_mod, "load_schema", return_value=demo_schema()):
            plan = schema_mod.plan_ddl(self.db)
        self.assertTrue(plan.destructive)


if __name__ == "__main__":
    unittest.main()
