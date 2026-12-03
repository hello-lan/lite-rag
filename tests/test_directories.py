"""导入目录选择器的项目内目录枚举与边界测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import directories


def make_cfg(root: Path) -> dict:
    return {"_root": root, "paths": {"split_dir": "corpus/03_splited"}}


class DirectoryPickerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        self.corpus = self.root / "corpus"
        self.split = self.corpus / "03_splited"
        self.nested = self.split / "b_nested"
        self.other = self.split / "a_other"
        self.nested.mkdir(parents=True)
        self.other.mkdir()
        deep = self.nested / "deep"
        deep.mkdir()
        (self.nested / "empty").mkdir()
        (self.split / "root.json").write_text("{}", encoding="utf-8")
        (self.nested / "nested.json").write_text("{}", encoding="utf-8")
        (deep / "deep.json").write_text("{}", encoding="utf-8")
        (self.other / "other.JSON").write_text("{}", encoding="utf-8")
        (self.nested / "ignored.txt").write_text("not json", encoding="utf-8")
        (self.split / "not-a-directory.json").write_text("{}", encoding="utf-8")
        (self.split / ".hidden").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lists_visible_directories_and_returns_parent(self) -> None:
        result = directories.list_import_directories(self.cfg, "corpus/03_splited")
        self.assertEqual(result["root"], "corpus/03_splited")
        self.assertEqual(result["path"], "corpus/03_splited")
        self.assertIsNone(result["parent"])
        self.assertEqual(result["json_count"], 5)
        self.assertEqual(
            result["entries"],
            [
                {
                    "name": "a_other",
                    "path": "corpus/03_splited/a_other",
                    "json_count": 1,
                },
                {
                    "name": "b_nested",
                    "path": "corpus/03_splited/b_nested",
                    "json_count": 2,
                },
            ],
        )

    def test_defaults_to_import_root_and_has_no_parent(self) -> None:
        result = directories.list_import_directories(self.cfg)
        self.assertEqual(result["root"], "corpus/03_splited")
        self.assertEqual(result["path"], "corpus/03_splited")
        self.assertIsNone(result["parent"])
        self.assertEqual(result["json_count"], 5)
        self.assertEqual(
            result["entries"],
            [
                {
                    "name": "a_other",
                    "path": "corpus/03_splited/a_other",
                    "json_count": 1,
                },
                {
                    "name": "b_nested",
                    "path": "corpus/03_splited/b_nested",
                    "json_count": 2,
                },
            ],
        )

    def test_counts_json_recursively_for_current_directory(self) -> None:
        result = directories.list_import_directories(
            self.cfg, "corpus/03_splited/b_nested"
        )
        self.assertEqual(result["path"], "corpus/03_splited/b_nested")
        self.assertEqual(result["parent"], "corpus/03_splited")
        self.assertEqual(result["json_count"], 2)
        self.assertEqual(
            result["entries"],
            [
                {
                    "name": "deep",
                    "path": "corpus/03_splited/b_nested/deep",
                    "json_count": 1,
                },
                {
                    "name": "empty",
                    "path": "corpus/03_splited/b_nested/empty",
                    "json_count": 0,
                },
            ],
        )

    def test_rejects_outside_missing_and_file_paths(self) -> None:
        with self.assertRaisesRegex(ValueError, "项目根目录内"):
            directories.list_import_directories(self.cfg, "../")
        with self.assertRaisesRegex(ValueError, "不存在或无法访问"):
            directories.list_import_directories(self.cfg, "missing")
        with self.assertRaisesRegex(ValueError, "不是文件夹"):
            directories.list_import_directories(
                self.cfg, "corpus/03_splited/not-a-directory.json"
            )

    def test_rejects_project_directories_outside_import_root(self) -> None:
        (self.root / "app").mkdir()
        with self.assertRaisesRegex(ValueError, "只能访问导入目录"):
            directories.list_import_directories(self.cfg, "app")

    def test_rejects_directory_link_outside_project(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside"
        outside.mkdir()
        link = self.split / "outside-link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            outside.rmdir()
            self.skipTest("当前系统不允许创建目录符号链接")

        try:
            result = directories.list_import_directories(
                self.cfg, "corpus/03_splited"
            )
        finally:
            link.unlink()
            outside.rmdir()

        self.assertNotIn("outside-link", [item["name"] for item in result["entries"]])

    def test_wraps_unreadable_current_directory(self) -> None:
        with mock.patch.object(
            directories, "listed_children", side_effect=PermissionError("denied")
        ):
            with self.assertRaisesRegex(ValueError, "无法读取目录"):
                directories.list_import_directories(self.cfg, "corpus/03_splited")


if __name__ == "__main__":
    unittest.main()
