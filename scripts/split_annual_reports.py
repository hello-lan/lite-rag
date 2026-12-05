"""按 PDF 目录证据初步切开 A 股年报，写成可 ingest-split 的 JSON。

默认读取 corpus/01_raw/annual_reports/{代码}/*.pdf，
写出到 corpus/03_splited/annual_reports/{代码}/{同名}.json。

切分标记 annual-outline-v6（chunk_size=600, overlap=100）：
- PyMuPDF 抽取稳定行号，并按书签、目录页跳转链接、正文标题搜索融合定位
- pdfplumber 抽表格并转成 Markdown，与正文按页交错
- depth<=2 作边界（即最多三级目录）；同页多节按标题在页内切开
- 可选 LLM 仅分类本地候选标题行，不发送整章正文
- 超长小节表感知滑窗（整表或按行切并重复表头）
- 每个滑窗 chunk 都保留章节前缀，且正文加前缀不超过 chunk_size

加 --dump-segments 时，额外把「目录切段、尚未滑窗」的中间结果写到
corpus/02_processed/annual_reports/{代码}/{年报名}/，每段一个 Markdown 文件。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

log = logging.getLogger("split_annual_reports")

SPLIT_ID = "annual-outline-v6"
OUTLINE_SCHEMA_VERSION = 1
LLM_OUTLINE_VERSION = "annual-heading-candidates-v1"
FULLTEXT_TITLE = "全文"
KNOWN_SECTIONS = ("profile", "mda", "material", "governance", "financials", "notes", "other")

# 超长小节滑窗参数（lite_rag 不再切分，改这里后需重跑本脚本）
CHUNK_SIZE = 600
CHUNK_OVERLAP = 100
CHUNK_HEADING_LIMIT = 160
TABLE_AWARE = True
SEPARATORS = ["\n\n", "\n", "。", "；", "，", " ", ""]


class OutlineError(ValueError):
    """目录无法可靠定位，整份 PDF 不应写出正式 JSON。"""


class SectionMapError(OutlineError):
    """书签路径无法映射到已知 section，整份 PDF 不应写出 JSON。"""

DEFAULT_SOURCE = ROOT / "corpus" / "01_raw" / "annual_reports"
DEFAULT_OUTPUT = ROOT / "corpus" / "03_splited" / "annual_reports"
DEFAULT_SEGMENTS = ROOT / "corpus" / "02_processed" / "annual_reports"
MAX_OUTLINE_DEPTH = 2  # depth 0..2 → 最多三级目录（章 -> 节 -> 小节）
TOC_SCAN_PAGES = 20
LLM_MAX_CANDIDATES = 300
LLM_MAX_CANDIDATE_CHARS = 12_000
_SOURCE_PRIORITY = {"manual": 0, "bookmark": 1, "toc_link": 2, "search": 3, "llm": 4}
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MULTI_SPACE = re.compile(r"\s+")

_YEAR = re.compile(r"(20\d{2})")
_CODE_DIR = re.compile(r"^\d{6}$")
# 年报「公司信息」常见写法：标签后换行或空格接简称。
_STOCK_SHORT = re.compile(r"(?:股票简称|公司的中文简称)\s*[：:]*\s*(\S+)")
_NOISE = re.compile(
    r"[\s□■☑☒√✔✕×]*适用[\s□■☑☒√✔✕×]*不适用|"
    r"[\s□■☑☒√✔✕×]*是[\s□■☑☒√✔✕×]*否|"
    r"\s*无\s*$"
)
_CHECKBOX = re.compile(r"[□■☑☒√✔✕×]+")
_AMOUNT = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$|^-?\d+\.\d+$|^-?\d{4,}$")
_PIPE = re.compile(r"\|")
_HEADING_PREFIX_ONLY = re.compile(
    r"^(?:第[一二三四五六七八九十百零〇两\d]+[节章]|"
    r"[一二三四五六七八九十百]+[、.]?|"
    r"[（(][一二三四五六七八九十百\d]+[）)]|"
    r"\d+(?:\.\d+)*[、.]?)$"
)
_TOC_PAGE_NUMBER = re.compile(r"(?:\.{2,}|…{2,}|\s{2,})\s*\d+\s*$")
_TOP_HEADING = re.compile(r"^\s*第[一二三四五六七八九十百零〇两\d]+节")
_SECOND_HEADING = re.compile(r"^\s*[一二三四五六七八九十百]+[、.]")
_THIRD_HEADING = re.compile(r"^\s*[（(][一二三四五六七八九十百\d]+[）)]")

_MD_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_MD_TABLE_SEP = re.compile(r"^\s*\|(\s*:?-{3,}:?\s*\|)+\s*$")
_TABLE_CAPTION = re.compile(r"(单位|注[:：]|备注|说明)")
_GENERATED_SEGMENT = re.compile(r"^\d{3}_.+\.md$")


def _is_md_table_row(line: str) -> bool:
    return bool(_MD_TABLE_ROW.match(line))


def _is_md_table_sep(line: str) -> bool:
    return bool(_MD_TABLE_SEP.match(line))


def _looks_like_table_caption(line: str) -> bool:
    text = (line or "").strip()
    if not text or _is_md_table_row(text):
        return False
    if len(text) > 80:
        return False
    return bool(_TABLE_CAPTION.search(text))


def _find_md_table_end(plain: list[str], start: int) -> int | None:
    """若 plain[start] 起是合法 Markdown 表，返回表结束后的下标；否则 None。"""
    if start >= len(plain) or not _is_md_table_row(plain[start]):
        return None
    index = start
    saw_sep = False
    while index < len(plain) and (
        _is_md_table_row(plain[index]) or _is_md_table_sep(plain[index])
    ):
        if _is_md_table_sep(plain[index]):
            saw_sep = True
        index += 1
    if saw_sep and index - start >= 2:
        return index
    return None


def _peel_trailing_captions(prose: str) -> tuple[str, str]:
    """把 prose 末尾紧邻的单位/注说明剥给表格。返回 (剩余正文, 说明)。"""
    lines = prose.splitlines(keepends=True)
    keep = len(lines)
    while keep > 0 and _looks_like_table_caption(lines[keep - 1].rstrip("\r\n")):
        keep -= 1
    if keep == len(lines):
        return prose, ""
    left = "".join(lines[:keep]).strip("\n")
    caption = "".join(lines[keep:]).strip("\n")
    return left, caption


def partition_prose_and_tables(text: str) -> list[tuple[str, str]]:
    """拆成 (kind, content) 块；kind 为 prose 或 table。表前短单位/注说明吸附到表。"""
    if not (text or "").strip():
        return []

    lines = text.splitlines(keepends=True)
    plain = [line.rstrip("\r\n") for line in lines]
    n = len(plain)
    blocks: list[tuple[str, str]] = []
    index = 0

    def emit(kind: str, start: int, end: int) -> None:
        if start >= end:
            return
        chunk = "".join(lines[start:end]).strip("\n")
        if chunk.strip():
            blocks.append((kind, chunk))

    while index < n:
        table_end = _find_md_table_end(plain, index)
        if table_end is not None:
            table_body = "".join(lines[index:table_end]).strip("\n")
            if blocks and blocks[-1][0] == "prose":
                left, caption = _peel_trailing_captions(blocks[-1][1])
                if caption:
                    if left.strip():
                        blocks[-1] = ("prose", left)
                    else:
                        blocks.pop()
                    table_body = f"{caption}\n{table_body}"
            blocks.append(("table", table_body))
            index = table_end
            continue

        start = index
        index += 1
        while index < n and _find_md_table_end(plain, index) is None:
            if _is_md_table_row(plain[index]):
                # 单行管道文本但构不成表：当正文吃掉，避免卡死。
                index += 1
                continue
            index += 1
        emit("prose", start, index)

    return blocks


def chunk_markdown_table(table_text: str, chunk_size: int) -> list[str]:
    """小表整表保留；大表按行分包，每块重复 header + separator。"""
    text = (table_text or "").strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    lines = text.splitlines()
    caption_lines: list[str] = []
    cursor = 0
    while cursor < len(lines) and not _is_md_table_row(lines[cursor]):
        caption_lines.append(lines[cursor])
        cursor += 1
    table_lines = lines[cursor:]
    if len(table_lines) < 2:
        return _chunk_lines_fit(lines, chunk_size)

    header = table_lines[0]
    separator = table_lines[1] if _is_md_table_sep(table_lines[1]) else None
    body_start = 2 if separator is not None else 1
    if separator is None:
        return [text] if len(text) <= chunk_size else _chunk_lines_fit(lines, chunk_size)

    body_rows = table_lines[body_start:]
    prefix_parts = caption_lines + [header, separator]
    prefix = "\n".join(prefix_parts)
    prefix_len = len(prefix)

    if not body_rows:
        return _chunk_lines_fit(lines, chunk_size)
    if prefix_len >= chunk_size - 1:
        return _split_prose(text, chunk_size=chunk_size, chunk_overlap=0)

    chunks: list[str] = []
    batch: list[str] = []
    batch_len = prefix_len

    def flush() -> None:
        nonlocal batch, batch_len
        if not batch:
            return
        chunks.append("\n".join(prefix_parts + batch))
        batch = []
        batch_len = prefix_len

    row_budget = max(1, chunk_size - prefix_len - 1)
    for row in body_rows:
        row_parts = (
            _split_table_row(row, row_budget)
            if len(row) > row_budget
            else [row]
        )
        for row_part in row_parts:
            row_cost = 1 + len(row_part)
            if batch and batch_len + row_cost > chunk_size:
                flush()
            batch.append(row_part)
            batch_len += row_cost
    flush()
    return chunks


def _split_table_row(row: str, chunk_size: int) -> list[str]:
    """拆开超长 Markdown 表格行，尽量保留行标签和其余列。"""
    text = row.strip()
    if len(text) <= chunk_size:
        return [text]
    if not text.startswith("|") or not text.endswith("|"):
        return _split_prose(text, chunk_size=chunk_size, chunk_overlap=0)

    cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", text[1:-1])]
    if len(cells) < 2:
        return _split_prose(text, chunk_size=chunk_size, chunk_overlap=0)

    split_at = max(range(len(cells)), key=lambda index: len(cells[index]))
    placeholder = cells.copy()
    placeholder[split_at] = ""
    overhead = len("| " + " | ".join(placeholder) + " |")
    content_budget = max(1, chunk_size - overhead)
    pieces = _split_prose(
        cells[split_at],
        chunk_size=content_budget,
        chunk_overlap=0,
    )

    split_rows: list[str] = []
    for piece in pieces:
        variant = cells.copy()
        variant[split_at] = piece
        candidate = "| " + " | ".join(variant) + " |"
        if len(candidate) <= chunk_size:
            split_rows.append(candidate)
        else:
            split_rows.extend(
                _split_prose(candidate, chunk_size=chunk_size, chunk_overlap=0)
            )
    return split_rows or _split_prose(text, chunk_size=chunk_size, chunk_overlap=0)


def _chunk_lines_fit(lines: list[str], chunk_size: int) -> list[str]:
    chunks: list[str] = []
    batch: list[str] = []
    size = 0
    for line in lines:
        pieces = (
            _split_prose(line, chunk_size=chunk_size, chunk_overlap=0)
            if len(line) > chunk_size
            else [line]
        )
        for piece in pieces:
            cost = len(piece) + (1 if batch else 0)
            if batch and size + cost > chunk_size:
                chunks.append("\n".join(batch))
                batch = []
                size = 0
                cost = len(piece)
            batch.append(piece)
            size += cost
    if batch:
        chunks.append("\n".join(batch))
    return chunks


def _split_prose(
    text: str,
    *,
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    chunk_size = max(1, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size - 1))
    kwargs = dict(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=list(SEPARATORS),
        length_function=len,
    )
    try:
        splitter = RecursiveCharacterTextSplitter(keep_separator=True, **kwargs)
    except TypeError:
        splitter = RecursiveCharacterTextSplitter(**kwargs)
    return [part.strip() for part in splitter.split_text(text) if part and part.strip()]


def split_document(
    text: str,
    *,
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    """切分正文；默认表感知：Markdown 表整表或按行切并重复表头。"""
    body = (text or "").strip()
    if not body:
        return []

    if not TABLE_AWARE:
        return _split_prose(
            body,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

    parts: list[str] = []
    for kind, content in partition_prose_and_tables(body):
        if kind == "table":
            parts.extend(chunk_markdown_table(content, chunk_size))
        else:
            parts.extend(
                _split_prose(
                    content,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                )
            )
    return parts


@dataclass(frozen=True)
class OutlineNode:
    title: str
    depth: int
    page: int  # 0-based
    path: tuple[str, ...]  # 从一级到当前的标题链
    y: float | None = None
    line: int = -1  # 全文 0-based 行号；-1 表示尚未定位
    source: str = "bookmark"
    confidence: float = 1.0


@dataclass(frozen=True)
class Segment:
    path: tuple[str, ...]
    start_page: int
    end_page: int
    text: str
    start_line: int = -1
    end_line: int = -1


@dataclass(frozen=True)
class LayoutLine:
    """PDF 页面中的一行规范化文本，是目录锚点和公开行号的共同坐标。"""

    line_no: int  # 0-based
    page: int  # 0-based
    page_line_no: int  # 0-based
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool
    page_width: float
    page_height: float
    furniture: bool = False
    in_table: bool = False

    def payload(self) -> dict[str, Any]:
        return {
            "line_no": self.line_no + 1,
            "page": self.page + 1,
            "page_line_no": self.page_line_no + 1,
            "text": self.text,
            "bbox": [round(self.x0, 2), round(self.y0, 2), round(self.x1, 2), round(self.y1, 2)],
            "size": round(self.size, 2),
            "bold": self.bold,
            "furniture": self.furniture,
            "in_table": self.in_table,
        }


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    logging.basicConfig(level=logging.INFO, format="%(message)s")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="融合书签、目录链接和标题搜索切开年报 PDF（PyMuPDF + pdfplumber）"
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help="年报 PDF 根目录，默认 corpus/01_raw/annual_reports",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="JSON 输出根目录，默认 corpus/03_splited/annual_reports",
    )
    parser.add_argument(
        "--dump-segments",
        action="store_true",
        help="写出书签切段中间结果（滑窗前），每段一个 Markdown 文件",
    )
    parser.add_argument(
        "--segments-dir",
        type=Path,
        default=DEFAULT_SEGMENTS,
        help="中间结果目录，默认 corpus/02_processed/annual_reports",
    )
    parser.add_argument(
        "--outline-strategy",
        choices=("auto", "bookmark", "toc", "search"),
        default="auto",
        help="目录定位策略；auto 会融合所有本地证据",
    )
    parser.add_argument(
        "--outline-only",
        action="store_true",
        help="只生成目录清单和诊断，不写正式切分 JSON",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="目录信息不足时，让模型仅分类本地候选标题行",
    )
    parser.add_argument(
        "--override",
        type=Path,
        default=None,
        help="人工目录覆盖 YAML；不传时尝试读取中间目录下的 outline.override.yaml",
    )
    parser.add_argument(
        "--allow-fulltext-fallback",
        action="store_true",
        help="目录完全不可用时显式允许整篇滑窗；默认严格失败",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略输入指纹和已有产物，强制重新切分",
    )
    parser.add_argument(
        "--skip-duplicate-pdfs",
        action="store_true",
        help="同一批中遇到字节完全相同的 PDF 时只处理第一份",
    )
    parser.add_argument("--code", action="append", default=[], help="只处理该股票代码，可重复")
    parser.add_argument("pdfs", nargs="*", type=Path, help="额外指定的单个 PDF（可选）")
    return parser.parse_args()


def safe_filename(title: str, limit: int = 60) -> str:
    text = _UNSAFE_NAME.sub("_", title)
    text = _MULTI_SPACE.sub(" ", text).strip(" ._")
    text = text.replace("/", "-").replace("\\", "-")
    if not text:
        text = "untitled"
    if len(text) > limit:
        text = text[: limit - 1].rstrip(" ._") + "…"
    return text


def segment_dir_for(pdf: Path, source_root: Path, segments_root: Path) -> Path:
    try:
        rel = pdf.resolve().relative_to(source_root.resolve())
    except ValueError:
        rel = Path(pdf.name)
    return segments_root / rel.with_suffix("")


def write_segment_file(
    dest_dir: Path,
    index: int,
    segment: Segment,
    meta: dict,
) -> Path:
    section = map_section(segment.path)
    entity = map_entity(segment.path, section)
    heading = breadcrumb(segment.path) or "未命名章节"
    leaf = segment.path[-1] if segment.path else "未命名章节"
    name = f"{index:03d}_{safe_filename(leaf)}.md"
    path = dest_dir / name

    front = {
        "title": clip_title(segment_title(segment.path, segment.start_page, segment.end_page)),
        "chapter": heading,
        "page_start": segment.start_page + 1,
        "page_end": segment.end_page + 1,
        "line_start": segment.start_line + 1 if segment.start_line >= 0 else "",
        "line_end": segment.end_line + 1 if segment.end_line >= 0 else "",
        "section": section,
        "entity": entity,
        "stock_code": meta.get("stock_code", ""),
        "stock_name": meta.get("stock_name", ""),
        "period": meta.get("period", ""),
        "scope": meta.get("scope", "financial_report"),
        "doc_type": meta.get("doc_type", "filing"),
    }
    front = {key: value for key, value in front.items() if value not in ("", None)}
    dumped = yaml.safe_dump(front, allow_unicode=True, sort_keys=False).rstrip()
    body = "\n".join(
        [
            "---",
            dumped,
            "---",
            "",
            f"# {heading}",
            "",
            segment.text.strip(),
            "",
        ]
    )
    _atomic_write_text(path, body)
    return path


def clean_title(title: str) -> str:
    text = (title or "").replace("\u3000", " ").strip()
    text = _NOISE.sub("", text)
    text = _CHECKBOX.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" .-–—\t")
    return text


def read_outline(doc) -> list[OutlineNode]:
    """用 PyMuPDF get_toc 读书签，展开为有序节点（含标题路径）。

    toc 项为 [level, title, page, destination]；destination 中的 ``to``
    保留书签纵坐标，可把目录锚点落到更准确的行。
    """
    try:
        toc = doc.get_toc(simple=False) or []
    except Exception as exc:
        log.warning("读取书签失败: %s", exc)
        return []

    nodes: list[OutlineNode] = []
    stack: list[str] = []
    for entry in toc:
        if not isinstance(entry, (list, tuple)) or len(entry) < 3:
            continue
        level, raw_title, page1 = entry[0], entry[1], entry[2]
        try:
            level_num = int(level)
            page1_num = int(page1)
        except (TypeError, ValueError):
            continue
        if level_num < 1 or page1_num < 1:
            continue
        title = clean_title(str(raw_title))
        if not title:
            continue
        depth = level_num - 1
        stack = stack[:depth]
        stack.append(title)
        y: float | None = None
        if len(entry) > 3 and isinstance(entry[3], dict):
            destination = entry[3].get("to")
            if destination is not None:
                try:
                    y = float(destination[1])
                except (TypeError, ValueError, IndexError):
                    y = None
        nodes.append(
            OutlineNode(
                title=title,
                depth=depth,
                page=page1_num - 1,
                path=tuple(stack),
                y=y,
                source="bookmark",
            )
        )
    return nodes


def extract_layout_lines(doc) -> list[LayoutLine]:
    """按阅读顺序抽取视觉文本行，并标记重复页眉页脚。"""
    lines: list[LayoutLine] = []
    for page_index in range(doc.page_count):
        page = doc.load_page(page_index)
        page_dict = page.get_text("dict", sort=True)
        page_line_no = 0
        for block in page_dict.get("blocks", []):
            if block.get("type", 0) != 0:
                continue
            for raw_line in block.get("lines", []):
                spans = [span for span in raw_line.get("spans", []) if span.get("text")]
                text = clean_title("".join(str(span.get("text") or "") for span in spans))
                if not text:
                    continue
                bbox = raw_line.get("bbox") or block.get("bbox") or (0, 0, 0, 0)
                sizes = [float(span.get("size") or 0) for span in spans]
                bold = any(
                    int(span.get("flags") or 0) & 16
                    or any(word in str(span.get("font") or "").lower() for word in ("bold", "heavy", "black"))
                    for span in spans
                )
                lines.append(
                    LayoutLine(
                        line_no=len(lines),
                        page=page_index,
                        page_line_no=page_line_no,
                        text=text,
                        x0=float(bbox[0]),
                        y0=float(bbox[1]),
                        x1=float(bbox[2]),
                        y1=float(bbox[3]),
                        size=max(sizes, default=0.0),
                        bold=bold,
                        page_width=float(page.rect.width),
                        page_height=float(page.rect.height),
                    )
                )
                page_line_no += 1

    if not lines:
        return []

    candidates: dict[str, set[int]] = {}
    for line in lines:
        if line.page_height and not (
            line.y0 <= line.page_height * 0.12 or line.y1 >= line.page_height * 0.88
        ):
            continue
        if not 2 <= len(line.text) <= 80:
            continue
        key = re.sub(r"\d+", "#", normalize_heading_text(line.text))
        candidates.setdefault(key, set()).add(line.page)
    threshold = max(3, (doc.page_count * 3 + 9) // 10)
    repeated = {key for key, pages in candidates.items() if len(pages) >= threshold}
    if not repeated:
        return lines
    return [
        replace(
            line,
            furniture=(
                re.sub(r"\d+", "#", normalize_heading_text(line.text)) in repeated
                and (
                    line.y0 <= line.page_height * 0.12
                    or line.y1 >= line.page_height * 0.88
                )
            ),
        )
        for line in lines
    ]


def mark_table_lines(lines: list[LayoutLine], plumber_doc) -> list[LayoutLine]:
    """把 pdfplumber 识别的表格区域标成非标题行；正文提取仍保留表格。"""
    table_boxes: dict[int, list[tuple[float, float, float, float]]] = {}
    for page_index, page in enumerate(plumber_doc.pages):
        boxes: list[tuple[float, float, float, float]] = []
        for table in _page_tables(page):
            try:
                x0, top, x1, bottom = table.bbox
            except (AttributeError, TypeError):
                continue
            boxes.append((float(x0), float(top), float(x1), float(bottom)))
        if boxes:
            table_boxes[page_index] = boxes
    if not table_boxes:
        return lines

    marked: list[LayoutLine] = []
    for line in lines:
        in_table = any(
            not (line.x1 < x0 or line.x0 > x1 or line.y1 < top or line.y0 > bottom)
            for x0, top, x1, bottom in table_boxes.get(line.page, [])
        )
        marked.append(replace(line, in_table=True) if in_table else line)
    return marked


def normalize_heading_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", clean_title(text)).replace("\u3000", " ")
    return re.sub(r"\s+", "", value)


def heading_key(text: str) -> str:
    value = normalize_heading_text(text)
    return re.sub(r"[\s:：,，.。;；、·•\-—_()（）\[\]【】]+", "", value)


def title_similarity(left: str, right: str) -> float:
    a = normalize_heading_text(left)
    b = normalize_heading_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    a_key = heading_key(a)
    b_key = heading_key(b)
    if a_key == b_key:
        return 0.98
    if min(len(a_key), len(b_key)) >= 4 and (
        a_key.startswith(b_key) or b_key.startswith(a_key)
    ):
        return 0.95
    return SequenceMatcher(None, a_key, b_key).ratio()


def guess_heading_depth(text: str) -> int:
    value = clean_title(text)
    if _TOP_HEADING.match(value):
        return 0
    if _SECOND_HEADING.match(value):
        return 1
    if _THIRD_HEADING.match(value):
        return 2
    numbered = re.match(r"^\s*\d+(\.\d+)*[、.\s]", value)
    if numbered:
        return 2 if "." in numbered.group(0) else 1
    return -1


def looks_like_heading(line: LayoutLine, body_size: float) -> bool:
    text = line.text.strip()
    if line.furniture or line.in_table or not 2 <= len(text) <= 100:
        return False
    if text.startswith("|") or text.endswith(("。", "；", "，", "：", ":")):
        return False
    if text.startswith("致股东"):
        return True
    if guess_heading_depth(text) >= 0:
        return True
    if len(text) > 60:
        return False
    return line.bold or (body_size > 0 and line.size >= body_size * 1.08)


def _merge_layout_lines(first: LayoutLine, second: LayoutLine) -> LayoutLine:
    return replace(
        first,
        text=clean_title(f"{first.text}{second.text}"),
        x0=min(first.x0, second.x0),
        y0=min(first.y0, second.y0),
        x1=max(first.x1, second.x1),
        y1=max(first.y1, second.y1),
        size=max(first.size, second.size),
        bold=first.bold or second.bold,
    )


def _find_wrapped_title_line(
    lines: list[LayoutLine],
    index: int,
    title: str,
    body_size: float,
) -> tuple[LayoutLine | None, float]:
    """把编号和标题被 PDF 拆成多行的情形重新合成一个候选。"""
    first = lines[index]
    target = normalize_heading_text(title)
    first_text = normalize_heading_text(first.text)
    if not target or not first_text or not target.startswith(first_text):
        if not _HEADING_PREFIX_ONLY.fullmatch(first_text):
            return None, 0.0

    merged = first
    max_gap = max(24.0, first.size * 3.0)
    for following_index in range(index + 1, min(index + 3, len(lines))):
        following = lines[following_index]
        if following.page != first.page or following.furniture or following.in_table:
            break
        if following.y0 - merged.y1 > max_gap:
            break
        merged = _merge_layout_lines(merged, following)
        compact = normalize_heading_text(merged.text)
        if not target.startswith(compact):
            break
        similarity = title_similarity(title, merged.text)
        if similarity >= 0.90 and looks_like_heading(merged, body_size):
            return merged, similarity
        if len(compact) >= len(target):
            break
    return None, 0.0


def find_title_line(
    lines: list[LayoutLine],
    title: str,
    *,
    target_page: int | None = None,
    target_y: float | None = None,
    start_line: int = 0,
    end_line: int | None = None,
    require_heading: bool = True,
    excluded_pages: set[int] | None = None,
    body_size: float | None = None,
) -> tuple[LayoutLine | None, float]:
    """在版面行中定位标题；目标页/纵坐标存在时优先选择几何上最近的一行。"""
    end = len(lines) if end_line is None else min(end_line, len(lines))
    scored: list[tuple[float, int, LayoutLine]] = []
    if body_size is None:
        body_size = _body_font_size(lines)
    for index in range(max(0, start_line), end):
        line = lines[index]
        if line.furniture or line.in_table:
            continue
        if excluded_pages and line.page in excluded_pages:
            continue
        if target_page is not None and line.page != target_page:
            continue
        similarity = title_similarity(title, line.text)
        if similarity < 0.90:
            line, similarity = _find_wrapped_title_line(
                lines,
                index,
                title,
                body_size,
            )
            if line is None or similarity < 0.90:
                continue
        if require_heading and not looks_like_heading(line, body_size):
            continue
        score = similarity
        if target_y is not None:
            distance = abs(line.y0 - target_y)
            score += max(0.0, 0.08 - distance / 500.0)
        elif target_page is None:
            score += 0.01 if guess_heading_depth(line.text) >= 0 else 0.0
        scored.append((score, index, line))

    if not scored:
        return None, 0.0
    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, _best_index, best = scored[0]
    if target_page is None and target_y is None and len(scored) > 1:
        second_score, second_index, second = scored[1]
        if best_score - second_score < 0.015 and second.page != best.page:
            log.warning("标题定位歧义，暂不自动选择: %s (%s / %s)", title, best.text, second.text)
            return None, best_score
    return best, best_score


def resolve_outline_nodes(
    nodes: list[OutlineNode],
    lines: list[LayoutLine],
    *,
    pdf: Path,
) -> tuple[list[OutlineNode], list[str]]:
    """把目录节点落到全文行号；书签目标页不准确时允许向后少量搜索。"""
    resolved: list[OutlineNode] = []
    missing: list[str] = []
    warnings: list[str] = []
    search_start = 0
    body_size = _body_font_size(lines)
    for node in nodes:
        if node.line >= 0 and node.line < len(lines):
            line = lines[node.line]
            resolved.append(replace(node, page=line.page, path=node.path))
            search_start = line.line_no + 1
            continue

        line, score = find_title_line(
            lines,
            node.title,
            target_page=node.page,
            target_y=node.y,
            start_line=search_start if node.source == "toc" else 0,
            body_size=body_size,
        )
        if line is None and node.page >= 0:
            for page_offset in (1, -1, 2):
                target = node.page + page_offset
                if target < 0:
                    continue
                line, score = find_title_line(
                    lines,
                    node.title,
                    target_page=target,
                    target_y=node.y,
                    start_line=search_start if node.source == "toc" else 0,
                    body_size=body_size,
                )
                if line is not None:
                    break
        if line is None:
            critical_top = node.depth == 0 and (
                _TOP_HEADING.match(node.title) or node.title.startswith("致股东")
            )
            if critical_top:
                missing.append(f"{node.title} (目标页 p{node.page + 1})")
            else:
                warnings.append(
                    f"跳过无法定位的 {node.depth + 1} 级标题: "
                    f"{node.title} (目标页 p{node.page + 1})"
                )
            continue
        resolved.append(
            replace(
                node,
                page=line.page,
                line=line.line_no,
                y=line.y0,
                confidence=round(max(0.0, min(1.0, score)), 3),
            )
        )
        search_start = line.line_no + 1

    if missing:
        preview = "\n".join(f"  - {item}" for item in missing[:20])
        raise OutlineError(f"{pdf.name} 有 {len(missing)} 个目录标题无法定位：\n{preview}")
    return rebuild_outline_paths(resolved), warnings


def rebuild_outline_paths(nodes: list[OutlineNode]) -> list[OutlineNode]:
    stack: list[str] = []
    rebuilt: list[OutlineNode] = []
    for node in sorted(nodes, key=lambda item: (item.page, item.line if item.line >= 0 else 10**9)):
        depth = max(0, min(MAX_OUTLINE_DEPTH, node.depth))
        if depth > len(stack):
            depth = len(stack)
        stack = stack[:depth]
        stack.append(node.title)
        rebuilt.append(replace(node, depth=depth, path=tuple(stack)))
    return rebuilt


def toc_page_indexes(doc, page_texts: list[str]) -> set[int]:
    indexes: set[int] = set()
    for page in range(min(TOC_SCAN_PAGES, len(page_texts))):
        text = page_texts[page] or ""
        top_entries = len(
            [line for line in text.splitlines() if _TOP_HEADING.match(clean_title(line))]
        )
        try:
            goto_links = sum(
                1
                for link in doc.load_page(page).get_links()
                if link.get("kind") == 1 and int(link.get("page") or -1) > page
            )
        except Exception:
            goto_links = 0
        if top_entries >= 2 or goto_links >= 2:
            indexes.add(page)
    return indexes


def _looks_like_directory_title(title: str) -> bool:
    if not 2 <= len(title) <= 120:
        return False
    if guess_heading_depth(title) >= 0:
        return True
    return any(
        key in title
        for key in (
            "公司简介",
            "主要财务指标",
            "管理层讨论",
            "经营情况讨论",
            "公司治理",
            "重要事项",
            "股份变动",
            "财务报告",
            "审计报告",
            "释义",
            "致股东",
        )
    )


def extract_toc_link_nodes(
    doc,
    toc_pages: set[int],
    *,
    pdf: Path,
) -> list[OutlineNode]:
    """从目录页 GOTO 链接的矩形中提取标题及目标位置。"""
    import pymupdf

    nodes: list[OutlineNode] = []
    for page_index in sorted(toc_pages):
        page = doc.load_page(page_index)
        for link in page.get_links():
            if link.get("kind") != pymupdf.LINK_GOTO:
                continue
            target_page = int(link.get("page") or -1)
            if target_page <= page_index:
                continue
            try:
                rect = pymupdf.Rect(link.get("from"))
                title = clean_title(page.get_textbox(rect))
            except Exception:
                continue
            title = _TOC_PAGE_NUMBER.sub("", title).strip()
            if not _looks_like_directory_title(title):
                continue
            destination = link.get("to")
            target_y = None
            if destination is not None:
                try:
                    target_y = float(destination[1])
                except (TypeError, ValueError, IndexError):
                    target_y = None
            nodes.append(
                OutlineNode(
                    title=title,
                    depth=max(0, guess_heading_depth(title)),
                    page=target_page,
                    path=(title,),
                    y=target_y,
                    source="toc_link",
                    confidence=0.98,
                )
            )
    return rebuild_outline_paths(nodes)


def extract_toc_entries(page_texts: list[str], toc_pages: set[int]) -> list[OutlineNode]:
    nodes: list[OutlineNode] = []
    stack: list[str] = []
    seen_paths: set[tuple[str, ...]] = set()
    for page_index in sorted(toc_pages):
        for raw_line in page_texts[page_index].splitlines():
            title = clean_title(_TOC_PAGE_NUMBER.sub("", raw_line))
            special_top = title.startswith("致股东")
            if (guess_heading_depth(title) < 0 and not special_top) or not _looks_like_directory_title(title):
                continue
            depth = 0 if special_top else guess_heading_depth(title)
            depth = min(depth, len(stack))
            stack = stack[:depth]
            stack.append(title)
            path_key = tuple(heading_key(part) for part in stack)
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            nodes.append(
                OutlineNode(
                    title=title,
                    depth=depth,
                    page=page_index,
                    path=tuple(stack),
                    source="toc",
                )
            )
    return nodes


def search_toc_entries(
    entries: list[OutlineNode],
    lines: list[LayoutLine],
    *,
    toc_pages: set[int],
    pdf: Path,
) -> tuple[list[OutlineNode], list[str]]:
    if not entries:
        return [], []
    start_page = max(toc_pages, default=-1) + 1
    start_line = next((line.line_no for line in lines if line.page >= start_page), len(lines))
    cursor = start_line
    found: list[OutlineNode] = []
    missing: list[str] = []
    body_size = _body_font_size(lines)
    for entry in entries:
        line, score = find_title_line(
            lines,
            entry.title,
            start_line=cursor,
            require_heading=True,
            excluded_pages=toc_pages,
            body_size=body_size,
        )
        if line is None and entry.depth == 0:
            line, score = find_title_line(
                lines,
                entry.title,
                start_line=0,
                require_heading=True,
                excluded_pages=toc_pages,
                body_size=body_size,
            )
        if line is None:
            missing.append(entry.title)
            continue
        found.append(
            replace(
                entry,
                page=line.page,
                line=line.line_no,
                y=line.y0,
                source="search",
                confidence=round(max(0.0, min(1.0, score)), 3),
            )
        )
        cursor = line.line_no + 1
    if missing:
        log.warning("%s 有 %s 个目录标题未在正文中定位: %s", pdf.name, len(missing), "、".join(missing[:8]))
    return rebuild_outline_paths(found), missing


def discover_top_level_nodes(
    lines: list[LayoutLine],
    *,
    start_page: int = 0,
) -> list[OutlineNode]:
    nodes: list[OutlineNode] = []
    for line in lines:
        if line.page < start_page or line.furniture:
            continue
        if not _TOP_HEADING.match(line.text):
            continue
        nodes.append(
            OutlineNode(
                title=line.text,
                depth=0,
                page=line.page,
                path=(line.text,),
                line=line.line_no,
                y=line.y0,
                source="search",
                confidence=0.82,
            )
        )
    return rebuild_outline_paths(nodes)


def discover_numbered_child_nodes(
    lines: list[LayoutLine],
    top_nodes: list[OutlineNode],
) -> list[OutlineNode]:
    """在没有书签和完整目录时，从一级章节之间发现编号子标题。"""
    tops = sorted(
        [node for node in top_nodes if node.depth == 0 and node.line >= 0],
        key=lambda node: node.line,
    )
    if not tops:
        return []
    body_size = _body_font_size(lines)
    nodes: list[OutlineNode] = []
    for index, parent in enumerate(tops):
        end_line = tops[index + 1].line if index + 1 < len(tops) else len(lines)
        for line in lines[parent.line + 1 : min(end_line, len(lines))]:
            if line.furniture or line.in_table:
                continue
            depth = guess_heading_depth(line.text)
            if depth <= 0 or len(line.text) > 60:
                continue
            if line.text.endswith(("。", "；", "，", "：", ":", "！", "？", "?", "!")):
                continue
            if not looks_like_heading(line, body_size):
                continue
            nodes.append(
                OutlineNode(
                    title=line.text,
                    depth=depth,
                    page=line.page,
                    path=(parent.title, line.text),
                    line=line.line_no,
                    y=line.y0,
                    source="search",
                    confidence=0.68,
                )
            )
    return sorted(nodes, key=lambda node: node.line)


def merge_outline_nodes(groups: list[list[OutlineNode]]) -> list[OutlineNode]:
    """按来源优先级合并目录证据，同一目标行或邻近同标题只保留一个。"""
    selected: list[tuple[OutlineNode, int]] = []
    for group_index, group in enumerate(groups):
        for candidate in group:
            duplicate_at = None
            for index, (current, current_group) in enumerate(selected):
                same_line = (
                    candidate.line >= 0
                    and current.line >= 0
                    and candidate.line == current.line
                )
                same_title = heading_key(candidate.title) == heading_key(current.title)
                nearby = abs(candidate.page - current.page) <= 1
                cross_group_title = current_group != group_index
                if same_line or (
                    cross_group_title and same_title and nearby
                ):
                    duplicate_at = index
                    break
            if duplicate_at is None:
                selected.append((candidate, group_index))
                continue
            current, _ = selected[duplicate_at]
            candidate_priority = _SOURCE_PRIORITY.get(candidate.source, 99)
            current_priority = _SOURCE_PRIORITY.get(current.source, 99)
            if candidate_priority < current_priority or (
                candidate_priority == current_priority
                and candidate.page > current.page
            ):
                selected[duplicate_at] = (candidate, group_index)

    merged = [node for node, _ in selected if node.depth <= MAX_OUTLINE_DEPTH]
    return rebuild_outline_paths(merged)


def validate_outline(nodes: list[OutlineNode], *, total_lines: int, pdf: Path) -> list[OutlineNode]:
    cuts = [node for node in nodes if node.line >= 0 and node.depth <= MAX_OUTLINE_DEPTH]
    if not cuts:
        raise OutlineError(f"{pdf.name} 没有可用的章节目录")
    cuts = rebuild_outline_paths(cuts)
    seen_lines: dict[int, str] = {}
    previous = -1
    for node in cuts:
        if not 0 <= node.line < total_lines:
            raise OutlineError(f"{pdf.name} 标题行越界: {node.title} line={node.line + 1}")
        if node.line <= previous:
            raise OutlineError(f"{pdf.name} 标题行未严格递增: {node.title} line={node.line + 1}")
        previous = node.line
        if node.line in seen_lines and heading_key(seen_lines[node.line]) != heading_key(node.title):
            raise OutlineError(
                f"{pdf.name} 同一行出现不同标题: {seen_lines[node.line]} / {node.title}"
            )
        seen_lines[node.line] = node.title
    if not any(node.depth == 0 for node in cuts):
        raise OutlineError(f"{pdf.name} 没有一级章节")
    return cuts


def select_cuts(nodes: list[OutlineNode], *, max_depth: int = MAX_OUTLINE_DEPTH) -> list[OutlineNode]:
    """保留 depth<=max_depth 的节点，按大纲顺序全部作为切点（同页多节也保留）。"""
    return [node for node in nodes if node.depth <= max_depth]


def find_title_pos(text: str, title: str, *, start: int = 0) -> int:
    """在 text[start:] 中定位标题；精确、忽略空白，最后按邻近行窗口模糊匹配。"""
    if not text or not title or start >= len(text):
        return -1
    region = text[start:]
    exact = region.find(title)
    if exact >= 0:
        return start + exact

    compact_title = re.sub(r"\s+", "", title)
    if not compact_title:
        return -1
    compact_chars: list[str] = []
    compact_to_orig: list[int] = []
    for index, char in enumerate(region):
        if not char.isspace():
            compact_chars.append(char)
            compact_to_orig.append(start + index)
    compact = "".join(compact_chars)
    pos = compact.find(compact_title)
    if pos >= 0:
        return compact_to_orig[pos]

    lines = text.splitlines(keepends=True)
    offsets: list[int] = []
    offset = 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)
    for index, line_start in enumerate(offsets):
        if line_start + len(lines[index]) <= start:
            continue
        if not clean_title(lines[index].rstrip("\r\n")):
            continue
        for span in range(1, min(3, len(lines) - index) + 1):
            candidate = "".join(
                cleaned
                for cleaned in (
                    clean_title(line.rstrip("\r\n"))
                    for line in lines[index : index + span]
                )
                if cleaned
            )
            if candidate and title_similarity(title, candidate) >= 0.90:
                return line_start
    return -1


def split_page_by_titles(
    text: str,
    cuts: list[OutlineNode],
) -> list[tuple[OutlineNode | None, str]]:
    """按同页切点标题切开一页。owner=None 表示标题前的前文（属上一节续页）。"""
    if not cuts:
        return [(None, text)] if text else []

    found: list[tuple[OutlineNode, int]] = []
    cursor = 0
    for cut in cuts:
        pos = find_title_pos(text, cut.title, start=cursor)
        if pos < 0:
            pos = find_title_pos(text, cut.title, start=0)
        if pos < 0:
            continue
        if found and pos < found[-1][1]:
            continue
        found.append((cut, pos))
        cursor = pos + max(len(cut.title), 1)

    if not found:
        return [(None, text)] if text else []

    parts: list[tuple[OutlineNode | None, str]] = []
    first_pos = found[0][1]
    if first_pos > 0:
        preamble = text[:first_pos]
        if preamble.strip():
            parts.append((None, preamble))
    for index, (cut, pos) in enumerate(found):
        end = found[index + 1][1] if index + 1 < len(found) else len(text)
        chunk = text[pos:end]
        if chunk.strip():
            parts.append((cut, chunk))
    return parts


def build_outline_segments(
    cuts: list[OutlineNode],
    page_texts: list[str],
    *,
    total_lines: int | None = None,
) -> list[Segment]:
    """按目录切段；同页多节用标题在页内切开，标题前正文归上一节。"""
    if not cuts:
        return []

    buckets: list[list[str]] = [[] for _ in cuts]
    start_pages: list[int | None] = [None] * len(cuts)
    end_pages: list[int | None] = [None] * len(cuts)
    cut_index = {id(cut): index for index, cut in enumerate(cuts)}
    by_page: dict[int, list[OutlineNode]] = {}
    for cut in cuts:
        by_page.setdefault(cut.page, []).append(cut)

    current: int | None = None
    for page, text in enumerate(page_texts):
        if not (text or "").strip():
            continue
        on_page = by_page.get(page, [])
        if not on_page:
            if current is not None:
                buckets[current].append(text)
                end_pages[current] = page
            continue

        pending_preamble: str | None = None
        for owner, part in split_page_by_titles(text, on_page):
            if not part.strip():
                continue
            if owner is None:
                if current is not None:
                    buckets[current].append(part)
                    end_pages[current] = page
                else:
                    pending_preamble = part
                continue
            index = cut_index[id(owner)]
            if pending_preamble:
                buckets[index].append(pending_preamble)
                pending_preamble = None
            buckets[index].append(part)
            if start_pages[index] is None:
                start_pages[index] = page
            end_pages[index] = page
            current = index

    segments: list[Segment] = []
    for index, cut in enumerate(cuts):
        body = "\n\n".join(part for part in buckets[index] if part.strip()).strip()
        if not body:
            continue
        start = start_pages[index] if start_pages[index] is not None else cut.page
        end = end_pages[index] if end_pages[index] is not None else start
        start_line = cut.line
        if index + 1 < len(cuts) and cuts[index + 1].line >= 0:
            end_line = cuts[index + 1].line - 1
        elif total_lines:
            end_line = total_lines - 1
        else:
            end_line = start_line
        segments.append(
            Segment(
                path=cut.path,
                start_page=start,
                end_page=end,
                text=body,
                start_line=start_line,
                end_line=end_line,
            )
        )
    return segments


def looks_like_amount(cell: str) -> bool:
    text = (cell or "").strip().replace(" ", "")
    if not text or text in {"-", "—", "–", "／", "/"}:
        return False
    return bool(_AMOUNT.match(text))


def normalize_cell(cell) -> str:
    if cell is None:
        return ""
    text = str(cell).replace("\r", "\n")
    parts = [part.strip() for part in text.split("\n") if part.strip()]
    if not parts:
        return ""
    if all(re.fullmatch(r"[\d,.\-%]+", part) for part in parts):
        return "".join(parts)
    return "".join(parts) if all(len(part) <= 2 or not part.isascii() for part in parts) else " ".join(parts)


def clean_table(rows: list[list]) -> list[list[str]]:
    if not rows:
        return []
    norm = [[normalize_cell(cell) for cell in row] for row in rows]
    width = max((len(row) for row in norm), default=0)
    if width == 0:
        return []
    norm = [row + [""] * (width - len(row)) for row in norm]
    keep = [index for index in range(width) if any(row[index] for row in norm)]
    if not keep:
        return []
    norm = [[row[index] for index in keep] for row in norm]

    merged: list[list[str]] = []
    for row in norm:
        if merged and _is_continuation_row(row, merged[-1]):
            prev = merged[-1]
            for index, cell in enumerate(row):
                if not cell:
                    continue
                prev[index] = f"{prev[index]}{cell}" if prev[index] else cell
            continue
        merged.append(list(row))

    amount_col = _first_amount_col(merged)
    if amount_col > 1:
        collapsed: list[list[str]] = []
        for row in merged:
            label = "".join(row[:amount_col]).strip()
            collapsed.append([label, *row[amount_col:]])
        merged = collapsed

    return [row for row in merged if any(cell.strip() for cell in row)]


def _is_continuation_row(row: list[str], prev: list[str]) -> bool:
    if any(looks_like_amount(cell) for cell in row):
        return False
    if not any(cell.strip() for cell in row):
        return False
    return any(looks_like_amount(cell) for cell in prev)


def _first_amount_col(rows: list[list[str]]) -> int:
    if not rows:
        return 0
    width = len(rows[0])
    body = rows[1:] or rows
    for index in range(width):
        if any(looks_like_amount(row[index]) for row in body):
            return index
    return 1 if width > 1 else 0


def table_to_markdown(rows: list[list[str]]) -> str:
    rows = clean_table(rows)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    header = rows[0]
    lines = [
        "| " + " | ".join(_md_cell(cell) for cell in header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in rows[1:]:
        lines.append("| " + " | ".join(_md_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def _md_cell(cell: str) -> str:
    return _PIPE.sub("\\|", (cell or "").replace("\n", " ").strip())


def _crop_text(page, top: float, bottom: float) -> str:
    if bottom - top < 2:
        return ""
    try:
        cropped = page.within_bbox((0, top, page.width, bottom), relative=False)
    except Exception:
        return ""
    return (cropped.extract_text() or "").strip()


def _page_tables(page) -> list:
    """兼容不同 pdfplumber 版本的 find_tables 返回值。"""
    try:
        found = page.find_tables()
    except Exception:
        return []
    if not found:
        return []
    if isinstance(found, list):
        return found
    tables = getattr(found, "tables", None)
    return list(tables) if tables else []


def page_to_markdown(page) -> str:
    """抽一页：表格外保留正文，表格转成 Markdown（pdfplumber）。"""
    tables = _page_tables(page)
    if not tables:
        return (page.extract_text() or "").strip()

    tables = sorted(tables, key=lambda item: (item.bbox[1], item.bbox[0]))
    parts: list[str] = []
    cursor = 0.0
    for table in tables:
        _x0, top, _x1, bottom = table.bbox
        above = _crop_text(page, cursor, top)
        if above:
            parts.append(above)
        try:
            raw = table.extract()
        except Exception:
            raw = None
        md = table_to_markdown(raw or [])
        if md:
            parts.append(md)
        cursor = max(cursor, bottom)
    below = _crop_text(page, cursor, page.height)
    if below:
        parts.append(below)
    return "\n\n".join(parts).strip()


def extract_pages_plumber(plumber_doc, start: int, end: int) -> str:
    """按页抽取正文；能识别的表格写成 Markdown。"""
    parts: list[str] = []
    page_count = len(plumber_doc.pages)
    for index in range(start, end + 1):
        if index >= page_count:
            break
        text = page_to_markdown(plumber_doc.pages[index])
        if text:
            parts.append(text)
    return "\n\n".join(parts).strip()


def extract_pages_fitz(doc, start: int, end: int) -> str:
    """无 pdfplumber 时的兜底：PyMuPDF 纯文本。"""
    parts: list[str] = []
    for index in range(start, end + 1):
        if index >= doc.page_count:
            break
        text = (doc.load_page(index).get_text() or "").strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts).strip()


def extract_pages(doc, plumber_doc, start: int, end: int) -> str:
    if plumber_doc is not None:
        return extract_pages_plumber(plumber_doc, start, end)
    return extract_pages_fitz(doc, start, end)


# 一级标题关键词（含主板 / 北交所 / 旧版常见变体）。
_MDA_L0 = ("管理层讨论", "经营情况讨论", "经营情况分析", "董事会报告", "经营评述")
_GOV_L0 = (
    "公司治理",
    "股份变动",
    "股东情况",
    "优先股",
    "董事、监事、高级管理人员",
    "投资者保护",
)
_MATERIAL_L0 = (
    "重要事项",
    "重大事项",
    "重大事件",
    "环境和社会",
    "环境与社会",
    "环境与社会责任",
    "社会责任",
    "债券",
)
_PROFILE_L0 = (
    "公司简介",
    "公司概况",
    "主要财务指标",
    "会计数据和财务指标",
    "重要提示",
    "目录和释义",
)
# 治理与 ESG 合并章里，这些子标题归 material。
_ESG_SUB = (
    "环境信息披露",
    "环境信息",
    "社会责任情况",
    "社会责任",
    "乡村振兴",
    "脱贫攻坚",
    "巩固拓展脱贫",
)
_STATEMENT_KEYS = (
    "资产负债表",
    "利润表",
    "现金流量表",
    "所有者权益变动表",
    "股东权益变动表",
)
# 去掉书签前的「一、」「1、」「（1）」等编号，再做精确匹配。
_HEADING_NUM = re.compile(
    r"^[（(]?\d+[）)]?[、.\s]*|"
    r"^[一二三四五六七八九十百]+[、.\s]*"
)
# 书签把附注抬成一级时的兜底（不依赖「财务报告」父节点）。
_NOTE_ORPHAN_KEYS = (
    "会计政策",
    "会计估计",
    "编制基础",
    "合并财务报表项目",
    "财务报表项目附注",
    "财务报表项目注释",
    "关联方",
    "或有事项",
    "承诺事项",
    "资产负债表日后",
    "金融工具",
    "公允价值",
    "股份支付",
    "合并范围",
    "在其他主体中的权益",
    "分部信息",
    "分部报告",
    "补充资料",
    "非经常性损益明细",
    "净资产收益率及每股收益",
    "母公司财务报表主要项目",
    "公司财务报表主要项目",
    "政府补助",
    "资本管理",
    "公司基本情况",
    "税项",
    "境内外会计准则",
)


def _has_any(text: str, keys: tuple[str, ...]) -> bool:
    return any(key in text for key in keys)


def _path_has_esg(parts: tuple[str, ...]) -> bool:
    return any(_has_any(part, _ESG_SUB) for part in parts)


def _heading_core(text: str) -> str:
    return _HEADING_NUM.sub("", (text or "").strip()).strip()


def _part_is_audit(part: str) -> bool:
    return _heading_core(part) == "审计报告"


def _part_is_statements_block(part: str) -> bool:
    """「二、财务报表」这一级；不含编制基础 / 项目注释。"""
    return _heading_core(part) == "财务报表"


def _part_is_statement_table(part: str) -> bool:
    core = _heading_core(part)
    for key in _STATEMENT_KEYS:
        if core in {key, f"合并{key}", f"母公司{key}"}:
            return True
    return False


def _path_is_financials(path: tuple[str, ...]) -> bool:
    return any(
        _part_is_audit(part) or _part_is_statements_block(part) or _part_is_statement_table(part)
        for part in path
    )


def map_section(path: tuple[str, ...]) -> str:
    """按书签路径映射到 filing section。

    优先看一级标题；财务报告再拆报表/附注。
    治理与 ESG 合并章按子标题分流；书签层级错乱时用附注/报表关键词兜底。
    """
    if not path:
        return ""
    l0 = path[0]
    joined = " / ".join(path)

    if _heading_core(l0) in {"全文", "备查文件目录", "备查文件"}:
        return "other"

    if _has_any(l0, ("财务报告", "财务会计报告")):
        return map_financial_section(path)

    # 例如「第四节 公司治理、环境和社会」：ESG 子节 → material，其余 → governance。
    if "公司治理" in l0 and _has_any(l0, ("环境", "社会")):
        if len(path) > 1 and _path_has_esg(path[1:]):
            return "material"
        return "governance"

    if _has_any(l0, _MDA_L0) or l0.startswith("致股东"):
        return "mda"
    if _has_any(l0, _GOV_L0):
        return "governance"
    if _has_any(l0, _MATERIAL_L0):
        return "material"
    if _has_any(l0, _PROFILE_L0):
        return "profile"

    if _path_is_financials(path):
        return "financials"
    if _has_any(joined, _NOTE_ORPHAN_KEYS):
        return "notes"
    # 美的等把杂项抬成一级；只认已确认的独立杂项章，避免误伤附注子节。
    chapter_core = _TOP_HEADING.sub("", l0).strip()
    if _heading_core(l0) == "其他" or chapter_core == "其他报送数据":
        return "other"
    return ""


def map_financial_section(path: tuple[str, ...]) -> str:
    if _path_is_financials(path):
        return "financials"
    return "notes"


def map_entity(path: tuple[str, ...], section: str) -> str:
    if section not in {"financials", "notes"}:
        return ""
    joined = " / ".join(path)
    if "母公司" in joined:
        return "parent"
    # 美的等用「公司财务报表主要项目附注」指母公司，无「母公司」字样。
    if "公司财务报表主要项目" in joined and "合并" not in joined:
        return "parent"
    if "合并" in joined:
        return "consolidated"
    return ""


def breadcrumb(path: tuple[str, ...]) -> str:
    return " -> ".join(part for part in path if part)


def require_sections(segments: list[Segment], *, pdf: Path) -> None:
    """任一段无法映射 section 则抛错，阻止写出 JSON。"""
    missing = [segment for segment in segments if not map_section(segment.path)]
    if not missing:
        return
    known = "、".join(KNOWN_SECTIONS)
    lines = [
        f"{pdf.name} 有 {len(missing)} 段无法映射 section，已中止（不写 JSON）",
        f"允许的 section: {known}",
        "未映射书签（请在 map_section / 相关关键词表中补充）:",
    ]
    for segment in missing:
        heading = breadcrumb(segment.path) or "(空路径)"
        pages = f"p{segment.start_page + 1}-{segment.end_page + 1}"
        lines.append(f"  - {heading}  ({pages})")
    raise SectionMapError("\n".join(lines))


def require_segment_coverage(
    nodes: list[OutlineNode],
    segments: list[Segment],
    *,
    pdf: Path,
) -> None:
    """确保每个已定位切点都真的生成了正文段，防止页面文本静默归错章节。"""
    produced = {segment.start_line for segment in segments if segment.start_line >= 0}
    missing = [node for node in nodes if node.line not in produced]
    if not missing:
        return
    preview = "\n".join(
        f"  - {breadcrumb(node.path) or node.title} "
        f"(p{node.page + 1}, line={node.line + 1})"
        for node in missing[:20]
    )
    raise OutlineError(
        f"{pdf.name} 有 {len(missing)} 个目录切点未生成正文段：\n{preview}"
    )


def segment_title(path: tuple[str, ...], start: int, end: int) -> str:
    label = breadcrumb(path) or "未命名章节"
    return f"{label} (p{start + 1}-{end + 1})"


def clip_title(title: str, limit: int = 120) -> str:
    title = re.sub(r"\s+", " ", title).strip()
    if len(title) > limit:
        return title[: limit - 1] + "…"
    return title


def build_chunks(segment: Segment) -> tuple[list[dict], int]:
    """返回 chunks 与因超长而滑窗的次数（0 或 1）。

    调用前须已通过 require_sections；此处 section 必非空。每个 chunk
    都带章节前缀，且前缀加正文严格不超过 CHUNK_SIZE。
    """
    section = map_section(segment.path)
    if not section:
        raise SectionMapError(
            f"缺少 section: {breadcrumb(segment.path) or '(空路径)'} "
            f"(p{segment.start_page + 1}-{segment.end_page + 1})"
        )
    entity = map_entity(segment.path, section)
    heading = breadcrumb(segment.path) or "未命名章节"
    heading = clip_title(heading, CHUNK_HEADING_LIMIT)
    base_title = clip_title(segment_title(segment.path, segment.start_page, segment.end_page))
    body = segment.text.strip()
    if not body:
        return [], 0

    prefix = f"【{heading}】\n\n" if heading else ""
    body_budget = max(1, CHUNK_SIZE - len(prefix))
    overlap = min(CHUNK_OVERLAP, max(0, body_budget - 1))
    windowed = int(len(body) > body_budget)
    parts = (
        [body]
        if len(body) <= body_budget
        else split_document(
            body,
            chunk_size=body_budget,
            chunk_overlap=overlap,
        )
    )

    texts: list[str] = []
    for part in parts:
        content = part.strip()
        if not content:
            continue
        if len(content) > body_budget:
            pieces = split_document(
                content,
                chunk_size=body_budget,
                chunk_overlap=overlap,
            )
        else:
            pieces = [content]
        for piece in pieces:
            text = f"{prefix}{piece.strip()}"
            if len(text) > CHUNK_SIZE:
                raise OutlineError(
                    f"chunk 超过上限 {CHUNK_SIZE}: "
                    f"{breadcrumb(segment.path) or '(空路径)'} ({len(text)} 字)"
                )
            texts.append(text)

    chunks: list[dict] = []
    total = len(texts)
    for index, text in enumerate(texts):
        title = base_title if total == 1 else clip_title(f"{base_title} [{index + 1}/{total}]")
        item: dict = {"text": text, "title": title, "section": section}
        if entity:
            item["entity"] = entity
        chunks.append(item)
    return chunks, windowed


def load_outline_override(
    path: Path,
    lines: list[LayoutLine],
    *,
    pdf: Path,
) -> list[OutlineNode]:
    """读取人工锚点。页码/行号对外均为 1-based。"""
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise OutlineError(f"读取目录覆盖失败 {path}: {exc}") from exc
    anchors = payload.get("anchors") if isinstance(payload, dict) else None
    if not isinstance(anchors, list):
        raise OutlineError(f"{path} 需要 anchors 列表")

    nodes: list[OutlineNode] = []
    body_size = _body_font_size(lines)
    for index, item in enumerate(anchors, start=1):
        if not isinstance(item, dict):
            raise OutlineError(f"{path} 第 {index} 个锚点不是对象")
        title = clean_title(str(item.get("title") or ""))
        if not title:
            raise OutlineError(f"{path} 第 {index} 个锚点缺少 title")
        try:
            level = int(item.get("level") or guess_heading_depth(title) + 1)
        except (TypeError, ValueError) as exc:
            raise OutlineError(f"{path} 第 {index} 个锚点 level 无效") from exc
        if level < 1 or level > MAX_OUTLINE_DEPTH + 1:
            raise OutlineError(f"{path} 第 {index} 个锚点 level 必须在 1-3")

        line_number = item.get("line")
        matched: LayoutLine | None = None
        if line_number is not None:
            try:
                line_index = int(line_number) - 1
            except (TypeError, ValueError):
                line_index = -1
            if not 0 <= line_index < len(lines):
                raise OutlineError(f"{path} 第 {index} 个锚点 line 越界: {line_number}")
            if title_similarity(title, lines[line_index].text) >= 0.90:
                matched = lines[line_index]
        if matched is None:
            page = item.get("page")
            try:
                target_page = int(page) - 1 if page is not None else None
            except (TypeError, ValueError):
                target_page = None
            try:
                target_y = float(item["y"]) if item.get("y") is not None else None
            except (TypeError, ValueError):
                target_y = None
            matched, score = find_title_line(
                lines,
                title,
                target_page=target_page,
                target_y=target_y,
                body_size=body_size,
            )
            if matched is None:
                raise OutlineError(
                    f"{path} 第 {index} 个锚点无法定位: {title} "
                    f"(page={page}, y={item.get('y')}, line={line_number})"
                )
        nodes.append(
            OutlineNode(
                title=matched.text,
                depth=level - 1,
                page=matched.page,
                path=(matched.text,),
                y=matched.y0,
                line=matched.line_no,
                source="manual",
                confidence=1.0,
            )
        )
    return rebuild_outline_paths(nodes)


def _body_font_size(lines: list[LayoutLine]) -> float:
    sizes = [
        line.size
        for line in lines
        if line.size > 0 and not line.furniture and not line.in_table
    ]
    return sorted(sizes)[len(sizes) // 2] if sizes else 0.0


def heading_candidates(
    lines: list[LayoutLine],
    *,
    start_line: int,
    end_line: int,
) -> list[LayoutLine]:
    body_size = _body_font_size(lines)
    candidates = [
        line
        for line in lines[max(0, start_line + 1) : min(len(lines), end_line)]
        if looks_like_heading(line, body_size)
    ]
    if len(candidates) <= LLM_MAX_CANDIDATES:
        return candidates

    def rank(line: LayoutLine) -> tuple[int, int, float]:
        return (
            0 if guess_heading_depth(line.text) >= 0 else 1,
            0 if line.bold else 1,
            -line.size,
        )

    keep = sorted(candidates, key=rank)[:LLM_MAX_CANDIDATES]
    return sorted(keep, key=lambda line: line.line_no)


def _llm_candidates_payload(
    candidates: list[LayoutLine],
    *,
    parent_title: str,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    used = 0
    for line in candidates:
        item = {
            "line_id": line.line_no + 1,
            "text": line.text,
            "level_guess": guess_heading_depth(line.text) + 1,
            "bold": line.bold,
            "size": round(line.size, 2),
        }
        cost = len(json.dumps(item, ensure_ascii=False))
        if items and used + cost > LLM_MAX_CANDIDATE_CHARS:
            break
        items.append(item)
        used += cost
    return {"parent": parent_title, "candidates": items}


def _parse_llm_headings(
    data: object,
    *,
    candidates: list[LayoutLine],
    parent: OutlineNode,
) -> list[OutlineNode]:
    if not isinstance(data, dict) or not isinstance(data.get("headings"), list):
        raise OutlineError("LLM 目录结果必须是 {\"headings\": [...]}")
    by_line = {line.line_no + 1: line for line in candidates}
    parsed: list[OutlineNode] = []
    previous = parent.line
    for item in data["headings"]:
        if not isinstance(item, dict):
            raise OutlineError("LLM headings 中存在非对象条目")
        try:
            line_id = int(item.get("line_id"))
            level = int(item.get("level"))
        except (TypeError, ValueError) as exc:
            raise OutlineError("LLM heading 缺少有效的 line_id/level") from exc
        line = by_line.get(line_id)
        if line is None:
            raise OutlineError(f"LLM 返回了候选之外的 line_id={line_id}")
        if level < 2 or level > MAX_OUTLINE_DEPTH + 1:
            raise OutlineError(f"LLM heading level 必须为 2-3: line_id={line_id}")
        if line.line_no <= previous:
            raise OutlineError(f"LLM heading 顺序无效: line_id={line_id}")
        previous = line.line_no
        parsed.append(
            OutlineNode(
                title=line.text,
                depth=level - 1,
                page=line.page,
                path=(parent.title, line.text),
                y=line.y0,
                line=line.line_no,
                source="llm",
                confidence=0.78,
            )
        )
    return parsed


def refine_outline_with_llm(
    nodes: list[OutlineNode],
    lines: list[LayoutLine],
    *,
    agent,
    segment_dir: Path,
    pdf_hash: str,
    pdf: Path,
) -> list[OutlineNode]:
    if agent is None:
        return nodes
    level_zero = [node for node in nodes if node.depth == 0]
    additions: list[OutlineNode] = []
    cache_dir = segment_dir / "llm-cache"
    for index, parent in enumerate(level_zero):
        end_line = level_zero[index + 1].line if index + 1 < len(level_zero) else len(lines)
        candidates = heading_candidates(lines, start_line=parent.line, end_line=end_line)
        if not candidates:
            continue
        existing_children = [
            node
            for node in nodes
            if node.depth > 0 and parent.line < node.line < end_line
        ]
        if len(existing_children) >= len(candidates):
            continue
        payload = _llm_candidates_payload(candidates, parent_title=parent.title)
        if not payload["candidates"]:
            continue
        digest = hashlib.sha256(
            json.dumps(
                {
                    "version": LLM_OUTLINE_VERSION,
                    "pdf": pdf_hash,
                    "parent_line": parent.line + 1,
                    "end_line": end_line,
                    "payload": payload,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        cache_path = cache_dir / f"{digest}.json"
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = None
        else:
            data = None
        if data is None:
            log.info("LLM 候选标题分类: %s / %s (%s 行)", pdf.name, parent.title, len(candidates))
            try:
                data = agent.run_json(
                    "请从 candidates 中选择真正的二级、三级标题。只输出 JSON："
                    '{"headings":[{"line_id":123,"level":2}]}。'
                    "不得返回未提供的 line_id，不得改写原文，不得输出解释。\n"
                    + json.dumps(payload, ensure_ascii=False)
                )
            except Exception as exc:
                raise OutlineError(
                    f"{pdf.name} 的 LLM 候选目录分类失败: {type(exc).__name__}: {exc}"
                ) from exc
            cache_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(
                cache_path,
                json.dumps(data, ensure_ascii=False, indent=2),
            )
        additions.extend(_parse_llm_headings(data, candidates=candidates, parent=parent))
    if not additions:
        return nodes
    return merge_outline_nodes([nodes, additions])


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def output_json_path(pdf: Path, source_root: Path, output_root: Path) -> Path:
    try:
        relative = pdf.resolve().relative_to(source_root.resolve())
    except ValueError:
        relative = Path(pdf.name)
    return output_root / relative.with_suffix(".json")


def build_fingerprint(
    *,
    pdf_hash: str,
    override_path: Path | None,
    outline_strategy: str,
    outline_only: bool,
    dump_segments: bool,
    allow_fulltext_fallback: bool,
    llm_enabled: bool,
) -> str:
    override_hash = ""
    if override_path is not None and override_path.is_file():
        override_hash = file_sha256(override_path)
    config = {
        "split": SPLIT_ID,
        "pdf_sha256": pdf_hash,
        "override_sha256": override_hash,
        "outline_strategy": outline_strategy,
        "outline_only": outline_only,
        "dump_segments": dump_segments,
        "allow_fulltext_fallback": allow_fulltext_fallback,
        "llm_enabled": llm_enabled,
        "llm_version": LLM_OUTLINE_VERSION,
        "chunk_size": CHUNK_SIZE,
        "chunk_overlap": CHUNK_OVERLAP,
        "chunk_heading_limit": CHUNK_HEADING_LIMIT,
        "table_aware": TABLE_AWARE,
        "max_outline_depth": MAX_OUTLINE_DEPTH,
    }
    return hashlib.sha256(
        json.dumps(config, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def reuse_existing_output(
    *,
    pdf: Path,
    segment_dir: Path,
    output_root: Path,
    source_root: Path,
    fingerprint: str,
    outline_only: bool,
    dump_segments: bool,
) -> Path | None:
    """指纹和产物都完整时返回可复用的路径，否则返回 None。"""
    if (segment_dir / "outline.error.json").is_file():
        return None
    outline_path = segment_dir / "outline.json"
    try:
        outline = json.loads(outline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(outline, dict):
        return None
    if (
        outline.get("split") != SPLIT_ID
        or outline.get("fingerprint") != fingerprint
        or not outline.get("anchors")
    ):
        return None
    if (outline_only or dump_segments) and not (segment_dir / "lines.jsonl").is_file():
        return None
    if dump_segments and not any(
        _GENERATED_SEGMENT.fullmatch(path.name)
        for path in segment_dir.iterdir()
        if path.is_file()
    ):
        return None
    if outline_only:
        return outline_path

    dest = output_json_path(pdf, source_root, output_root)
    try:
        payload = json.loads(dest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("split") != SPLIT_ID or not payload.get("chunks"):
        return None
    return dest


def _anchor_end_line(nodes: list[OutlineNode], index: int, total_lines: int) -> int:
    current = nodes[index]
    for following in nodes[index + 1 :]:
        if following.depth <= current.depth:
            return following.line - 1
    return total_lines - 1


def write_outline_artifacts(
    segment_dir: Path,
    *,
    pdf: Path,
    pdf_hash: str,
    meta: dict,
    nodes: list[OutlineNode],
    lines: list[LayoutLine],
    strategy: str,
    warnings: list[str],
    write_lines: bool,
    fingerprint: str,
) -> Path:
    segment_dir.mkdir(parents=True, exist_ok=True)
    anchors: list[dict[str, Any]] = []
    for index, node in enumerate(nodes):
        end_line = _anchor_end_line(nodes, index, len(lines))
        end_page = lines[max(0, min(end_line, len(lines) - 1))].page if lines else node.page
        anchors.append(
            {
                "id": f"n{index + 1:04d}",
                "level": node.depth + 1,
                "title": node.title,
                "path": list(node.path),
                "start_page": node.page + 1,
                "start_line": node.line + 1,
                "end_page": end_page + 1,
                "end_line": end_line + 1,
                "source": node.source,
                "confidence": node.confidence,
                "section": map_section(node.path),
            }
        )
    payload = {
        "schema_version": OUTLINE_SCHEMA_VERSION,
        "split": SPLIT_ID,
        "pdf": pdf.name,
        "pdf_sha256": pdf_hash,
        "fingerprint": fingerprint,
        "meta": meta,
        "strategy": strategy,
        "page_count": lines[-1].page + 1 if lines else 0,
        "line_count": len(lines),
        "anchors": anchors,
        "warnings": warnings,
    }
    outline_path = segment_dir / "outline.json"
    _atomic_write_text(outline_path, json.dumps(payload, ensure_ascii=False, indent=2))
    if write_lines:
        _atomic_write_text(
            segment_dir / "lines.jsonl",
            "\n".join(json.dumps(line.payload(), ensure_ascii=False) for line in lines) + "\n",
        )
    return outline_path


def write_outline_failure(
    segment_dir: Path,
    *,
    pdf: Path,
    pdf_hash: str,
    error: str,
    lines: list[LayoutLine],
) -> Path:
    segment_dir.mkdir(parents=True, exist_ok=True)
    top_headings = [
        line.payload()
        for line in lines
        if not line.furniture and not line.in_table and _TOP_HEADING.match(line.text)
    ]
    payload = {
        "schema_version": OUTLINE_SCHEMA_VERSION,
        "split": SPLIT_ID,
        "status": "failed",
        "pdf": pdf.name,
        "pdf_sha256": pdf_hash,
        "line_count": len(lines),
        "error": error,
        "detected_top_headings": top_headings,
    }
    path = segment_dir / "outline.error.json"
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return path


def extract_stock_name(doc, *, max_pages: int = 20) -> str:
    """从年报前几页「公司信息」抽取股票简称；找不到则返回空串。"""
    limit = min(max_pages, doc.page_count)
    for index in range(limit):
        text = doc[index].get_text("text") or ""
        matched = _STOCK_SHORT.search(text)
        if matched:
            name = matched.group(1).strip().strip("（）()")
            if name and name not in ("不适用", "无", "—", "-", "－"):
                return name
    return ""


def parse_meta(pdf: Path, source_root: Path, *, stock_name: str = "") -> dict:
    try:
        relative = pdf.resolve().relative_to(source_root.resolve())
        code = relative.parts[0] if relative.parts and _CODE_DIR.match(relative.parts[0]) else ""
    except ValueError:
        code = pdf.parent.name if _CODE_DIR.match(pdf.parent.name) else ""
    if not code:
        matched = re.match(r"^(\d{6})", pdf.stem)
        code = matched.group(1) if matched else ""

    years = _YEAR.findall(pdf.stem)
    year = int(years[-1]) if years else 0
    stock_name = (stock_name or "").strip()
    if stock_name and year:
        title = f"{stock_name}{year}年年度报告"
    elif year:
        title = f"{code}{year}年年度报告" if code else f"{year}年年度报告"
    else:
        title = pdf.stem

    meta: dict = {
        "scope": "financial_report",
        "doc_type": "filing",
        "title": title,
    }
    if stock_name:
        meta["stock_name"] = stock_name
    if code:
        meta["stock_code"] = code
    if year:
        meta["period"] = str(year)
    return meta


def collect_pdfs(source: Path, codes: list[str], extra: list[Path]) -> list[tuple[Path, Path]]:
    """返回 (pdf, source_root) 列表。"""
    found: list[tuple[Path, Path]] = []
    if extra:
        for raw in extra:
            path = raw.expanduser().resolve()
            if not path.is_file() or path.suffix.lower() != ".pdf":
                raise SystemExit(f"不是 PDF: {raw}")
            root = path.parent.parent if _CODE_DIR.match(path.parent.name) else path.parent
            found.append((path, root))
        return found

    source = source.expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"找不到年报目录: {source}")
    wanted = set(codes) if codes else None
    for pdf in sorted(source.rglob("*.pdf")):
        if wanted is not None:
            try:
                rel = pdf.relative_to(source)
                code = rel.parts[0] if rel.parts else ""
            except ValueError:
                code = ""
            if code not in wanted and pdf.parent.name not in wanted:
                continue
        found.append((pdf, source))
    if not found:
        raise SystemExit("没有找到要处理的 PDF")
    return found


def detect_outline(
    doc,
    lines: list[LayoutLine],
    page_texts: list[str],
    *,
    strategy: str,
    pdf: Path,
    override_path: Path | None,
    agent,
    segment_dir: Path,
    pdf_hash: str,
) -> tuple[list[OutlineNode], list[Segment], list[str]]:
    """融合本地目录证据，并在严格校验后生成可滑窗的叶段。"""
    warnings: list[str] = []
    toc_pages = toc_page_indexes(doc, page_texts)
    toc_entries = extract_toc_entries(page_texts, toc_pages)
    groups: list[list[OutlineNode]] = []

    if override_path is not None and override_path.is_file():
        groups.append(load_outline_override(override_path, lines, pdf=pdf))
        warnings.append(f"使用人工目录覆盖: {override_path}")
    elif override_path is not None:
        raise OutlineError(f"找不到目录覆盖文件: {override_path}")

    if strategy in {"auto", "bookmark"}:
        bookmark_nodes = [
            node for node in read_outline(doc) if node.depth <= MAX_OUTLINE_DEPTH
        ]
        if bookmark_nodes:
            resolved, bookmark_warnings = resolve_outline_nodes(bookmark_nodes, lines, pdf=pdf)
            groups.append(resolved)
            warnings.append(f"书签定位 {len(resolved)} 个标题")
            warnings.extend(bookmark_warnings)

    if strategy in {"auto", "toc"} and toc_pages:
        link_nodes = [
            node
            for node in extract_toc_link_nodes(doc, toc_pages, pdf=pdf)
            if node.depth <= MAX_OUTLINE_DEPTH
        ]
        if link_nodes:
            resolved, link_warnings = resolve_outline_nodes(link_nodes, lines, pdf=pdf)
            groups.append(resolved)
            warnings.append(f"目录页跳转定位 {len(resolved)} 个标题")
            warnings.extend(link_warnings)

    if strategy in {"auto", "toc", "search"} and toc_entries:
        toc_entries = [node for node in toc_entries if node.depth <= MAX_OUTLINE_DEPTH]
        searched, missing = search_toc_entries(
            toc_entries,
            lines,
            toc_pages=toc_pages,
            pdf=pdf,
        )
        if searched:
            groups.append(searched)
            warnings.append(f"目录标题搜索定位 {len(searched)} 个标题")
        if missing:
            warnings.append(f"目录标题未在正文定位: {'、'.join(missing[:12])}")

    if strategy in {"auto", "search"}:
        start_page = max(toc_pages, default=-1) + 1
        discovered = discover_top_level_nodes(lines, start_page=start_page)
        if discovered:
            groups.append(discovered)

    nodes = merge_outline_nodes(groups)
    if not nodes:
        raise OutlineError(
            f"{pdf.name} 未识别到章节目录；可提供 outline.override.yaml 或使用 --allow-fulltext-fallback"
        )
    if strategy in {"auto", "search"} and not any(node.depth > 0 for node in nodes):
        child_nodes = discover_numbered_child_nodes(lines, nodes)
        if child_nodes:
            groups.append(child_nodes)
            nodes = merge_outline_nodes(groups)
            warnings.append(f"编号子标题发现 {len(child_nodes)} 个")

    expected_top = [node for node in toc_entries if node.depth == 0]
    missing_top = [
        entry.title
        for entry in expected_top
        if not any(
            node.depth == 0 and title_similarity(entry.title, node.title) >= 0.90
            for node in nodes
        )
    ]
    if missing_top and strategy in {"auto", "toc"}:
        raise OutlineError(
            f"{pdf.name} 仍有 {len(missing_top)} 个一级目录未定位: "
            + "、".join(missing_top[:12])
        )

    if agent is not None:
        nodes = refine_outline_with_llm(
            nodes,
            lines,
            agent=agent,
            segment_dir=segment_dir,
            pdf_hash=pdf_hash,
            pdf=pdf,
        )

    nodes = validate_outline(nodes, total_lines=len(lines), pdf=pdf)
    segments = build_outline_segments(nodes, page_texts, total_lines=len(lines))
    if not segments:
        raise OutlineError(f"{pdf.name} 目录已识别，但没有生成任何正文段")
    require_segment_coverage(nodes, segments, pdf=pdf)
    require_sections(segments, pdf=pdf)
    return nodes, segments, warnings


def split_pdf(
    pdf: Path,
    source_root: Path,
    output_root: Path,
    *,
    dump_segments: bool = False,
    segments_root: Path | None = None,
    outline_only: bool = False,
    outline_strategy: str = "auto",
    agent=None,
    override_path: Path | None = None,
    allow_fulltext_fallback: bool = False,
    force: bool = False,
    reuse_unchanged: bool = True,
    pdf_hash: str | None = None,
) -> Path | None:
    import pdfplumber
    import pymupdf

    if segments_root is None:
        raise ValueError("split_pdf 需要 segments_root")
    segment_dir = segment_dir_for(pdf, source_root, segments_root)
    pdf_hash = pdf_hash or file_sha256(pdf)
    effective_override = override_path
    if effective_override is None:
        automatic_override = segment_dir / "outline.override.yaml"
        if automatic_override.is_file():
            effective_override = automatic_override
    fingerprint = build_fingerprint(
        pdf_hash=pdf_hash,
        override_path=effective_override,
        outline_strategy=outline_strategy,
        outline_only=outline_only,
        dump_segments=dump_segments,
        allow_fulltext_fallback=allow_fulltext_fallback,
        llm_enabled=agent is not None,
    )
    if reuse_unchanged and not force:
        reusable = reuse_existing_output(
            pdf=pdf,
            segment_dir=segment_dir,
            output_root=output_root,
            source_root=source_root,
            fingerprint=fingerprint,
            outline_only=outline_only,
            dump_segments=dump_segments,
        )
        if reusable is not None:
            log.info("未改动，跳过: %s → %s", pdf.name, reusable)
            return None

    doc = pymupdf.open(str(pdf))
    try:
        page_count = doc.page_count
        meta = parse_meta(pdf, source_root, stock_name=extract_stock_name(doc))
        lines = extract_layout_lines(doc)
        if not lines:
            raise OutlineError(f"{pdf.name} 没有可提取的文本层；扫描件请先 OCR")
        with pdfplumber.open(str(pdf)) as plumber_doc:
            lines = mark_table_lines(lines, plumber_doc)
            page_texts = [
                extract_pages(doc, plumber_doc, index, index) for index in range(page_count)
            ]
            fallback = False
            try:
                nodes, outline_segments, warnings = detect_outline(
                    doc,
                    lines,
                    page_texts,
                    strategy=outline_strategy,
                    pdf=pdf,
                    override_path=effective_override,
                    agent=agent,
                    segment_dir=segment_dir,
                    pdf_hash=pdf_hash,
                )
            except OutlineError as exc:
                if not allow_fulltext_fallback:
                    write_outline_failure(
                        segment_dir,
                        pdf=pdf,
                        pdf_hash=pdf_hash,
                        error=str(exc),
                        lines=lines,
                    )
                    raise
                fallback = True
                body = "\n\n".join(text for text in page_texts if text.strip()).strip()
                if not body:
                    raise OutlineError(f"{pdf.name} 没有可提取文字")
                nodes = [
                    OutlineNode(
                        title=FULLTEXT_TITLE,
                        depth=0,
                        page=0,
                        path=(FULLTEXT_TITLE,),
                        line=0,
                        source="fallback",
                        confidence=0.1,
                    )
                ]
                outline_segments = [
                    Segment(
                        path=(FULLTEXT_TITLE,),
                        start_page=0,
                        end_page=page_count - 1,
                        text=body,
                        start_line=0,
                        end_line=len(lines) - 1,
                    )
                ]
                warnings = ["目录定位失败，已使用显式全文回退"]
                require_sections(outline_segments, pdf=pdf)
                log.warning("目录定位失败，使用显式全文回退: %s", pdf.name)

            chunks: list[dict] = []
            windowed_segments = 0
            if not outline_only:
                for segment in outline_segments:
                    parts, windowed = build_chunks(segment)
                    chunks.extend(parts)
                    windowed_segments += windowed
                if not chunks:
                    raise OutlineError(f"{pdf.name} 未抽出可入库正文")

            segment_dir.mkdir(parents=True, exist_ok=True)
            stale_error = segment_dir / "outline.error.json"
            if stale_error.is_file():
                stale_error.unlink()
            outline_path = write_outline_artifacts(
                segment_dir,
                pdf=pdf,
                pdf_hash=pdf_hash,
                meta=meta,
                nodes=nodes,
                lines=lines,
                strategy="fulltext-fallback" if fallback else outline_strategy,
                warnings=warnings,
                write_lines=dump_segments or outline_only,
                fingerprint=fingerprint,
            )
            written_segments: set[str] = set()
            if dump_segments:
                for index, segment in enumerate(outline_segments, start=1):
                    segment_path = write_segment_file(segment_dir, index, segment, meta)
                    written_segments.add(segment_path.name)
                for stale in segment_dir.iterdir():
                    if (
                        stale.is_file()
                        and _GENERATED_SEGMENT.fullmatch(stale.name)
                        and stale.name not in written_segments
                    ):
                        stale.unlink()

            if outline_only:
                log.info(
                    "%s  标题 %s  切段 %s  → %s",
                    pdf.name,
                    len(nodes),
                    len(outline_segments),
                    outline_path,
                )
                return outline_path

    finally:
        doc.close()

    dest = output_json_path(pdf, source_root, output_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {"split": SPLIT_ID, "meta": meta, "chunks": chunks}
    _atomic_write_text(dest, json.dumps(payload, ensure_ascii=False, indent=2))
    note = f"  目录 {outline_path}"
    if fallback:
        note += "  [fallback]"
    log.info(
        "%s  标题 %s  切段 %s  滑窗段 %s  chunk %s  → %s%s",
        pdf.name,
        len(nodes),
        len(outline_segments),
        windowed_segments,
        len(chunks),
        dest.relative_to(output_root) if dest.is_relative_to(output_root) else dest,
        note,
    )
    return dest


def main() -> None:
    configure_stdio()
    args = parse_args()
    source = args.source.resolve()
    output = args.output.resolve()
    segments_root = args.segments_dir.resolve()
    override = args.override.resolve() if args.override else None
    agent = None
    if args.llm:
        try:
            from common.agent import SimpleAgent
        except ImportError as exc:
            raise SystemExit(f"--llm 需要 common.agent 可用: {exc}") from exc
        agent = SimpleAgent(
            "你是 A 股年报目录校对器。只能从给定候选行中选择真实二级、三级标题；"
            "不得创造章节或正文，只输出严格 JSON。",
            temperature=0.0,
            retries=1,
        )
    jobs = collect_pdfs(source, args.code, args.pdfs)
    ok = 0
    skipped = 0
    failed = 0
    seen_hashes: dict[str, Path] = {}
    for pdf, root in jobs:
        try:
            pdf_hash = file_sha256(pdf) if args.skip_duplicate_pdfs else None
            if pdf_hash is not None and pdf_hash in seen_hashes:
                log.warning(
                    "跳过内容重复的 PDF: %s（首份 %s）",
                    pdf,
                    seen_hashes[pdf_hash],
                )
                skipped += 1
                continue
            if pdf_hash is not None:
                seen_hashes[pdf_hash] = pdf
            result = split_pdf(
                pdf,
                root,
                output,
                dump_segments=args.dump_segments,
                segments_root=segments_root,
                outline_only=args.outline_only,
                outline_strategy=args.outline_strategy,
                agent=agent,
                override_path=override,
                allow_fulltext_fallback=args.allow_fulltext_fallback,
                force=args.force,
                pdf_hash=pdf_hash,
            )
        except OutlineError as exc:
            log.error("%s: %s", pdf.name, exc)
            failed += 1
            continue
        except Exception as exc:
            log.exception("%s: %s: %s", pdf.name, type(exc).__name__, exc)
            failed += 1
            continue
        if result is None:
            skipped += 1
        else:
            ok += 1
    log.info("完成 %s，跳过 %s，失败 %s", ok, skipped, failed)
    if failed or (ok == 0 and skipped == 0):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
