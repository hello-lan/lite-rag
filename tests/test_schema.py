"""schema.yaml 推导与 DDL 差异：加字段走 ADD COLUMN，删列/改类型必须显式 reset。"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from lite_rag import schema as schema_mod
from lite_rag import store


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


class ReloadTests(unittest.TestCase):
    """改完 schema.yaml 不重启服务也能拿到新结构。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = self.root / "schema.yaml"
        self._patch = mock.patch.object(schema_mod, "ROOT", self.root)
        self._patch.start()
        schema_mod._CACHE = None
        schema_mod._STAMP = None

    def tearDown(self) -> None:
        self._patch.stop()
        schema_mod._CACHE = None
        schema_mod._STAMP = None
        # 用真实的 schema.yaml 重新加载一次，让各模块的派生常量回到正常状态。
        schema_mod.load_schema()
        self._tmp.cleanup()

    def _write(self, scopes: list[str]) -> None:
        body = {
            name: {
                "label": name,
                # doc_type 全库唯一，每个语料给一个自己的。
                "types": {f"doc_{name}": "文档"},
                "fields": {"chunk_text": {"label": "正文", "role": "embed"}},
            }
            for name in scopes
        }
        self.path.write_text(yaml.safe_dump(body, allow_unicode=True), encoding="utf-8")
        # 显式改 mtime，避免连续写入落在同一时间戳上。
        stamp = self.path.stat()
        os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))

    def test_edited_file_is_picked_up_without_restart(self) -> None:
        self._write(["demo"])
        first = schema_mod.load_schema()
        self.assertEqual(first.names, ("demo",))
        self.assertIs(schema_mod.load_schema(), first, "没改动时应命中缓存")

        self._write(["demo", "extra"])
        second = schema_mod.load_schema()
        self.assertIsNot(second, first)
        self.assertEqual(second.names, ("demo", "extra"))

    def test_listeners_get_the_new_schema(self) -> None:
        seen: list[object] = []
        schema_mod.on_reload(seen.append)
        try:
            self._write(["demo"])
            loaded = schema_mod.load_schema()
        finally:
            schema_mod._LISTENERS.remove(seen.append)
        self.assertEqual(seen, [loaded])

    def test_store_table_map_follows_schema(self) -> None:
        self._write(["demo"])
        schema_mod.load_schema()
        self.assertEqual(store.CHUNK_TABLES.get("demo"), "demo_chunks")

        self._write(["other"])
        schema_mod.load_schema()
        self.assertNotIn("demo", store.CHUNK_TABLES)
        self.assertEqual(store.CHUNK_TABLES.get("other"), "other_chunks")

    def test_broken_yaml_keeps_old_cache(self) -> None:
        self._write(["demo"])
        first = schema_mod.load_schema()
        self.path.write_text("demo: [", encoding="utf-8")
        with self.assertRaises(schema_mod.SchemaError):
            schema_mod.load_schema()
        self.assertIs(schema_mod._CACHE, first)


if __name__ == "__main__":
    unittest.main()
