"""无书签年报：从正文「目录」/章节标题推断切口（兜底切分）。"""

import unittest

from scripts.split_annual_reports import (
    FULLTEXT_TITLE,
    build_outline_segments,
    infer_outline_cuts,
    map_entity,
    map_section,
    parse_text_toc,
)

TOC_PAGE = (
    "目录\n"
    "第一节 重要提示、目录和释义 ................................................................. 2\n"
    "第二节 公司简介和主要财务指标 ......................................................... 4\n"
    "第三节 财务报告 ............................................................................. 8"
)

PAGES = [
    "华东医药股份有限公司2025年年度报告全文\n1",  # p1 封面
    "致股东\n尊敬的各位股东：\n雾锁千山看劲松",  # p2 致股东
    "第一节 重要提示、目录和释义\n公司董事会保证年度报告内容真实、准确、完整。",  # p3
    TOC_PAGE + "\n3",  # p4 目录
    "第二节 公司简介和主要财务指标\n一、公司信息\n股票简称 华东医药",  # p5
    "第二节 公司简介和主要财务指标（续）\n四、主要会计数据和财务指标",  # p6
    "第三节 财务报告\n一、审计报告\n审计意见类型 标准的无保留意见",  # p7
    "二、财务报表\n1、合并资产负债表\n编制单位：华东医药股份有限公司\n项目 期末余额",  # p8
    "2、母公司资产负债表(续)\n项目 期末余额",  # p9
    "3、合并利润表\n项目 本期发生额",  # p10
    "五、重要会计政策及会计估计\n（一）遵循企业会计准则的声明",  # p11
    "七、合并财务报表项目注释\n1、货币资金\n库存现金",  # p12
]


class ParseTextTocTests(unittest.TestCase):
    def test_reads_section_entries_from_toc_page(self) -> None:
        titles, toc_end = parse_text_toc(PAGES)
        self.assertEqual(toc_end, 3)
        self.assertEqual(
            titles,
            [
                "第一节 重要提示、目录和释义",
                "第二节 公司简介和主要财务指标",
                "第三节 财务报告",
            ],
        )

    def test_returns_empty_when_no_toc(self) -> None:
        self.assertEqual(parse_text_toc(["普通正文", "没有任何目录"]), ([], -1))


class InferOutlineCutsTests(unittest.TestCase):
    def test_locates_chapters_and_financial_subnodes(self) -> None:
        cuts, leading = infer_outline_cuts(PAGES)
        self.assertEqual(leading, ("致股东",))

        pages = {cut.path[-1]: cut.page for cut in cuts}
        self.assertEqual(pages["第一节 重要提示、目录和释义"], 2)
        self.assertEqual(pages["第二节 公司简介和主要财务指标"], 4)
        self.assertEqual(pages["第三节 财务报告"], 6)
        # 财务报告内部：审计报告 / 三张报表 / 会计政策 / 附注
        self.assertEqual(pages["一、审计报告"], 6)
        self.assertEqual(pages["1、合并资产负债表"], 7)
        self.assertEqual(pages["2、母公司资产负债表(续)"], 8)
        self.assertEqual(pages["3、合并利润表"], 9)
        self.assertEqual(pages["五、重要会计政策及会计估计"], 10)
        self.assertEqual(pages["七、合并财务报表项目注释"], 11)

    def test_sections_and_entities(self) -> None:
        cuts, _ = infer_outline_cuts(PAGES)
        got = {cut.path[-1]: (map_section(cut.path), map_entity(cut.path, map_section(cut.path))) for cut in cuts}
        self.assertEqual(got["第一节 重要提示、目录和释义"][0], "profile")
        self.assertEqual(got["第三节 财务报告"][0], "notes")
        self.assertEqual(got["一、审计报告"], ("financials", ""))
        self.assertEqual(got["1、合并资产负债表"], ("financials", "consolidated"))
        self.assertEqual(got["2、母公司资产负债表(续)"], ("financials", "parent"))
        self.assertEqual(got["五、重要会计政策及会计估计"][0], "notes")
        self.assertEqual(got["七、合并财务报表项目注释"], ("notes", "consolidated"))

    def test_drops_unmappable_chapters_but_keeps_text_flow(self) -> None:
        pages = list(PAGES)
        pages[3] = TOC_PAGE.replace("第三节 财务报告", "第三节 其他报送数据")
        cuts, leading = infer_outline_cuts(pages)
        self.assertNotIn("第三节 其他报送数据", [cut.path[-1] for cut in cuts])
        self.assertEqual(leading, ("致股东",))

    def test_scan_body_headings_when_toc_missing(self) -> None:
        pages = [
            "封面",
            "第一节 重要提示、目录和释义\n公司董事会保证",
            "第二节 公司简介和主要财务指标\n一、公司信息",
            "第三节 管理层讨论与分析\n一、概述",
        ]
        cuts, leading = infer_outline_cuts(pages)
        self.assertEqual(leading, ("重要提示",))
        self.assertEqual(
            [cut.path[-1] for cut in cuts],
            ["第一节 重要提示、目录和释义", "第二节 公司简介和主要财务指标", "第三节 管理层讨论与分析"],
        )
        self.assertEqual([cut.page for cut in cuts], [1, 2, 3])

    def test_no_structure_uses_fulltext_fallback(self) -> None:
        cuts, leading = infer_outline_cuts(["纯正文一", "纯正文二"])
        self.assertEqual(cuts, [])
        self.assertIsNone(leading)
        self.assertEqual(map_section((FULLTEXT_TITLE,)), "other")


class BuildOutlineSegmentsTests(unittest.TestCase):
    def test_leading_segment_keeps_front_matter(self) -> None:
        cuts, leading = infer_outline_cuts(PAGES)
        segments = build_outline_segments(cuts, PAGES, leading=leading)
        self.assertEqual(segments[0].path, ("致股东",))
        self.assertEqual((segments[0].start_page, segments[0].end_page), (0, 1))
        self.assertIn("致股东", segments[0].text)
        self.assertEqual(map_section(segments[0].path), "mda")

    def test_heading_only_segment_is_dropped(self) -> None:
        pages = [
            "第一节 重要提示、目录和释义\n保证内容真实",
            "第二节 公司简介和主要财务指标\n第三节 管理层讨论与分析\n公司经营情况",
        ]
        cuts, leading = infer_outline_cuts(pages)
        segments = build_outline_segments(cuts, pages, leading=leading)
        paths = [segment.path[-1] for segment in segments]
        self.assertNotIn("第二节 公司简介和主要财务指标", paths)
        self.assertIn("第三节 管理层讨论与分析", paths)


class CombinedStatementTests(unittest.TestCase):
    """美的等把合并 / 公司两套口径并排放在同一张报表里。"""

    def test_combined_statement_maps_to_financials_without_entity(self) -> None:
        path = ("第八节 财务报告", "2025 年度合并及公司利润表")
        self.assertEqual(map_section(path), "financials")
        self.assertEqual(map_entity(path, "financials"), "")

    def test_continuation_statement_and_notes(self) -> None:
        self.assertEqual(
            map_section(("第八节 财务报告", "合并及公司资产负债表(续)")),
            "financials",
        )
        self.assertEqual(
            map_section(("第八节 财务报告", "2025 年度财务报表附注")),
            "notes",
        )


if __name__ == "__main__":
    unittest.main()
