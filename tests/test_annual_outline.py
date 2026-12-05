"""年报多源目录定位与中间产物回归测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from scripts.split_annual_reports import (
    CHUNK_SIZE,
    LayoutLine,
    OutlineError,
    OutlineNode,
    Segment,
    SPLIT_ID,
    build_chunks,
    extract_toc_entries,
    find_title_pos,
    guess_heading_depth,
    looks_like_heading,
    refine_outline_with_llm,
    split_pdf,
    title_similarity,
)


def _write_pdf(path: Path, pages: list[list[tuple[str, float]]], toc: list | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for items in pages:
        page = doc.new_page(width=595, height=842)
        for index, (text, size) in enumerate(items):
            page.insert_text(
                (72, 80 + index * 32),
                text,
                fontname="china-s",
                fontsize=size,
            )
    if toc:
        doc.set_toc(toc)
    doc.save(path)
    doc.close()


class AnnualOutlineIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "raw"
        self.output = self.root / "split"
        self.segments = self.root / "segments"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _pdf(self) -> Path:
        return self.source / "600519" / "600519_贵州茅台_2025年年度报告_2025.pdf"

    def test_bookmarks_produce_outline_line_manifest_and_json(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("第一节 重要提示、目录和释义", 14), ("这是重要提示正文。", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("这是公司简介正文。", 10)],
            ],
            toc=[
                [1, "第一节 重要提示、目录和释义", 1],
                [1, "第二节 公司简介和主要财务指标", 2],
            ],
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=False,
            outline_strategy="auto",
        )

        self.assertIsNotNone(outline_path)
        result = self.output / "600519" / f"{pdf.stem}.json"
        payload = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(payload["split"], SPLIT_ID)
        self.assertGreaterEqual(len(payload["chunks"]), 2)

        manifest = json.loads((self.segments / "600519" / pdf.stem / "outline.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["anchors"]), 2)
        self.assertTrue(all(item["start_line"] >= 1 for item in manifest["anchors"]))
        self.assertEqual([item["source"] for item in manifest["anchors"]], ["bookmark", "bookmark"])

    def test_toc_links_without_bookmarks(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("目录", 16), ("第一节 重要提示、目录和释义", 11), ("第二节 公司简介和主要财务指标", 11)],
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文", 10)],
            ],
        )
        doc = pymupdf.open(str(pdf))
        toc_page = doc[0]
        toc_page.insert_link(
            {
                "kind": pymupdf.LINK_GOTO,
                "from": pymupdf.Rect(60, 68, 330, 92),
                "page": 1,
                "to": pymupdf.Point(72, 80),
            }
        )
        toc_page.insert_link(
            {
                "kind": pymupdf.LINK_GOTO,
                "from": pymupdf.Rect(60, 100, 360, 124),
                "page": 2,
                "to": pymupdf.Point(72, 80),
            }
        )
        doc.saveIncr()
        doc.close()

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="auto",
        )
        self.assertIsNotNone(outline_path)
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["anchors"]), 2)
        self.assertTrue(any(item["source"] == "toc_link" for item in manifest["anchors"]))
        self.assertTrue((outline_path.parent / "lines.jsonl").is_file())

    def test_toc_text_without_links_uses_title_search(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("目录", 16), ("第一节 重要提示、目录和释义", 11), ("第二节 公司简介和主要财务指标", 11)],
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文", 10)],
            ],
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="search",
        )
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual([item["start_page"] for item in manifest["anchors"]], [2, 3])
        self.assertTrue(all(item["source"] == "search" for item in manifest["anchors"]))

    def test_partial_bookmarks_are_completed_by_toc_search(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("目录", 16), ("第一节 重要提示、目录和释义", 11), ("第二节 公司简介和主要财务指标", 11)],
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文", 10)],
            ],
            toc=[[1, "第二节 公司简介和主要财务指标", 3]],
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="auto",
        )
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["anchors"]), 2)
        self.assertEqual(manifest["anchors"][0]["source"], "search")
        self.assertEqual(manifest["anchors"][1]["source"], "bookmark")

    def test_strict_failure_does_not_overwrite_existing_json(self) -> None:
        pdf = self._pdf()
        _write_pdf(pdf, [[("这是一页没有章节结构的普通正文。", 10)]])
        existing = self.output / "600519" / f"{pdf.stem}.json"
        existing.parent.mkdir(parents=True)
        existing.write_text('{"split":"old"}', encoding="utf-8")

        with self.assertRaises(OutlineError):
            split_pdf(
                pdf,
                self.source,
                self.output,
                segments_root=self.segments,
                outline_strategy="auto",
            )
        self.assertEqual(existing.read_text(encoding="utf-8"), '{"split":"old"}')
        error_path = self.segments / "600519" / pdf.stem / "outline.error.json"
        error_payload = json.loads(error_path.read_text(encoding="utf-8"))
        self.assertEqual(error_payload["status"], "failed")
        self.assertIn("未识别到章节目录", error_payload["error"])

    def test_manual_override_can_supply_missing_outline(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文", 10)],
            ],
        )
        override = self.root / "outline.override.yaml"
        override.write_text(
            "\n".join(
                [
                    "anchors:",
                    "  - title: 第一节 重要提示、目录和释义",
                    "    level: 1",
                    "    page: 1",
                    "    y: 70",
                    "  - title: 第二节 公司简介和主要财务指标",
                    "    level: 1",
                    "    page: 2",
                    "    y: 70",
                ]
            ),
            encoding="utf-8",
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="auto",
            override_path=override,
        )
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual([item["source"] for item in manifest["anchors"]], ["manual", "manual"])

    def test_fulltext_fallback_requires_explicit_flag(self) -> None:
        pdf = self._pdf()
        _write_pdf(pdf, [[("这是一页没有章节结构的普通正文。", 10)]])

        split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_strategy="auto",
            allow_fulltext_fallback=True,
        )
        result = self.output / "600519" / f"{pdf.stem}.json"
        payload = json.loads(result.read_text(encoding="utf-8"))
        self.assertEqual(payload["chunks"][0]["section"], "other")
        self.assertIn("普通正文", payload["chunks"][0]["text"])

    def test_wrapped_bookmark_title_is_rejoined(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [
                    ("第一节 重要提示、目录和释义", 14),
                    ("(1)", 12),
                    ("货币资金", 12),
                    ("货币资金正文。", 10),
                ]
            ],
            toc=[
                [1, "第一节 重要提示、目录和释义", 1],
                [2, "(1) 货币资金", 1],
            ],
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="auto",
        )
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [item["title"] for item in manifest["anchors"]],
            ["第一节 重要提示、目录和释义", "(1) 货币资金"],
        )

    def test_search_strategy_discovers_numbered_children_without_bookmarks(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [
                    ("第一节 重要提示、目录和释义", 14),
                    ("一、重要提示", 12),
                    ("重要提示正文。", 10),
                ],
                [
                    ("第二节 公司简介和主要财务指标", 14),
                    ("一、公司信息", 12),
                    ("公司信息正文。", 10),
                ],
            ],
        )

        outline_path = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            outline_only=True,
            outline_strategy="search",
        )
        manifest = json.loads(outline_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [item["title"] for item in manifest["anchors"]],
            [
                "第一节 重要提示、目录和释义",
                "一、重要提示",
                "第二节 公司简介和主要财务指标",
                "一、公司信息",
            ],
        )
        self.assertEqual([item["level"] for item in manifest["anchors"]], [1, 2, 1, 2])

    def test_unchanged_output_is_skipped_and_force_rebuilds(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文。", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文。", 10)],
            ],
            toc=[
                [1, "第一节 重要提示、目录和释义", 1],
                [1, "第二节 公司简介和主要财务指标", 2],
            ],
        )

        first = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
        )
        second = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
        )
        forced = split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            force=True,
        )
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertIsNotNone(forced)

    def test_dump_refresh_only_removes_generated_markdown(self) -> None:
        pdf = self._pdf()
        _write_pdf(
            pdf,
            [
                [("第一节 重要提示、目录和释义", 14), ("重要提示正文。", 10)],
                [("第二节 公司简介和主要财务指标", 14), ("公司简介正文。", 10)],
            ],
            toc=[
                [1, "第一节 重要提示、目录和释义", 1],
                [1, "第二节 公司简介和主要财务指标", 2],
            ],
        )
        split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            dump_segments=True,
        )
        segment_dir = self.segments / "600519" / pdf.stem
        notes = segment_dir / "notes.md"
        stale = segment_dir / "999_stale.md"
        notes.write_text("keep", encoding="utf-8")
        stale.write_text("remove", encoding="utf-8")

        split_pdf(
            pdf,
            self.source,
            self.output,
            segments_root=self.segments,
            dump_segments=True,
            force=True,
        )
        self.assertTrue(notes.is_file())
        self.assertFalse(stale.exists())


class AnnualOutlineCandidateTests(unittest.TestCase):
    def _line(self, number: int, page: int, text: str, *, size: float = 10, bold: bool = False) -> LayoutLine:
        return LayoutLine(
            line_no=number,
            page=page,
            page_line_no=number,
            text=text,
            x0=72,
            y0=80 + number * 20,
            x1=400,
            y1=100 + number * 20,
            size=size,
            bold=bold,
            page_width=595,
            page_height=842,
        )

    def test_llm_only_receives_candidates_and_uses_cache(self) -> None:
        lines = [
            self._line(0, 0, "第一节 公司简介和主要财务指标", size=14, bold=True),
            self._line(1, 0, "一、公司信息", size=12, bold=True),
            self._line(2, 0, "这是一段不应发给模型的正文。", size=10),
            self._line(3, 0, "第二节 管理层讨论与分析", size=14, bold=True),
            self._line(4, 0, "正文内容。", size=10),
        ]
        nodes = [
            OutlineNode("第一节 公司简介和主要财务指标", 0, 0, ("第一节 公司简介和主要财务指标",), line=0),
            OutlineNode("第二节 管理层讨论与分析", 0, 0, ("第二节 管理层讨论与分析",), line=3),
        ]

        class FakeAgent:
            def __init__(self) -> None:
                self.calls = 0

            def run_json(self, text: str):
                self.calls += 1
                self.last_text = text
                return {"headings": [{"line_id": 2, "level": 2}]}

        agent = FakeAgent()
        with tempfile.TemporaryDirectory() as temp:
            first = refine_outline_with_llm(
                nodes,
                lines,
                agent=agent,
                segment_dir=Path(temp),
                pdf_hash="abc",
                pdf=Path("demo.pdf"),
            )
            second = refine_outline_with_llm(
                nodes,
                lines,
                agent=agent,
                segment_dir=Path(temp),
                pdf_hash="abc",
                pdf=Path("demo.pdf"),
            )
        self.assertEqual(agent.calls, 1)
        self.assertTrue(any(node.source == "llm" and node.title == "一、公司信息" for node in first))
        self.assertTrue(any(node.source == "llm" for node in second))
        self.assertNotIn("这是一段不应发给模型的正文", agent.last_text)

    def test_title_similarity_ignores_spacing_and_punctuation(self) -> None:
        self.assertGreaterEqual(
            title_similarity("第 三 节：管理层讨论与分析", "第三节 管理层讨论与分析"),
            0.90,
        )

    def test_page_title_search_tolerates_small_wording_difference(self) -> None:
        text = "\n".join(
            [
                "六、报告期末除债券外的有息债务逾期情况",
                "□ 适用 √ 不适用",
                "七、报告期内是否有违反规章制度的情况",
                "□ 是 √ 否",
            ]
        )
        self.assertEqual(
            find_title_pos(text, "七、报告期内有违反规章制度的情况"),
            text.index("七、报告期内"),
        )

    def test_llm_cannot_return_unknown_line_id(self) -> None:
        lines = [
            self._line(0, 0, "第一节 公司简介和主要财务指标", size=14, bold=True),
            self._line(1, 0, "一、公司信息", size=12, bold=True),
            self._line(2, 0, "第二节 管理层讨论与分析", size=14, bold=True),
        ]
        nodes = [
            OutlineNode("第一节 公司简介和主要财务指标", 0, 0, ("第一节 公司简介和主要财务指标",), line=0),
            OutlineNode("第二节 管理层讨论与分析", 0, 0, ("第二节 管理层讨论与分析",), line=2),
        ]

        class BadAgent:
            def run_json(self, text: str):
                return {"headings": [{"line_id": 999, "level": 2}]}

        with tempfile.TemporaryDirectory() as temp, self.assertRaises(OutlineError):
            refine_outline_with_llm(
                nodes,
                lines,
                agent=BadAgent(),
                segment_dir=Path(temp),
                pdf_hash="bad",
                pdf=Path("demo.pdf"),
            )

    def test_toc_entries_can_repeat_under_different_parents(self) -> None:
        entries = extract_toc_entries(
            [
                "\n".join(
                    [
                        "第一节 重要提示、目录和释义",
                        "一、公司信息",
                        "第二节 公司简介和主要财务指标",
                        "一、公司信息",
                    ]
                )
            ],
            {0},
        )
        self.assertEqual(
            [entry.path for entry in entries],
            [
                ("第一节 重要提示、目录和释义",),
                ("第一节 重要提示、目录和释义", "一、公司信息"),
                ("第二节 公司简介和主要财务指标",),
                ("第二节 公司简介和主要财务指标", "一、公司信息"),
            ],
        )

    def test_dates_amounts_and_percentages_are_not_headings(self) -> None:
        for text in ("12 月31 日", "2025 年12 月31 日", "58,655", "1.10%", "100.00%"):
            with self.subTest(text=text):
                line = self._line(1, 0, text, size=9.96)
                self.assertEqual(guess_heading_depth(text), -1)
                self.assertFalse(looks_like_heading(line, body_size=9.96))

    def test_real_numbered_heading_still_requires_heading_style(self) -> None:
        small = self._line(2, 0, "1、同时按照国际会计准则披露", size=10)
        heading = self._line(3, 0, "1、同时按照国际会计准则披露", size=12)
        self.assertEqual(guess_heading_depth("1、同时按照国际会计准则披露"), 1)
        self.assertFalse(looks_like_heading(small, body_size=10))
        self.assertTrue(looks_like_heading(heading, body_size=10))

    def test_every_chunk_has_heading_and_respects_size_limit(self) -> None:
        attendees = "；".join(f"机构{i}-研究员{i}" for i in range(120))
        segment = Segment(
            path=("第三节 管理层讨论与分析", "十二、报告期内接待调研"),
            start_page=27,
            end_page=29,
            text="\n".join(
                [
                    "| 接待对象 | 机构名单 |",
                    "| --- | --- |",
                    f"| 接待对象 | {attendees} |",
                ]
            ),
        )

        chunks, windowed = build_chunks(segment)
        self.assertEqual(windowed, 1)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk["text"]), CHUNK_SIZE)
            self.assertTrue(
                chunk["text"].startswith(
                    "【第三节 管理层讨论与分析 -> 十二、报告期内接待调研】"
                )
            )


if __name__ == "__main__":
    unittest.main()
