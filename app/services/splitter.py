"""年报切分任务：复用 scripts/split_annual_reports.py，PDF → 预切分 JSON。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.jobs import Job
from app.services.paths import annual_path
from lite_rag.config import resolve_path


def split_target(pdf: Path, source_root: Path, output_root: Path) -> Path:
    """和 scripts/split_annual_reports.split_pdf 的落盘规则保持一致。"""
    try:
        rel = pdf.resolve().relative_to(source_root.resolve())
    except ValueError:
        rel = Path(pdf.name)
    return output_root / rel.with_suffix(".json")


def run_split(job: Job, cfg: dict, params: dict[str, Any]) -> dict[str, Any]:
    from scripts.split_annual_reports import SectionMapError, collect_pdfs, split_pdf

    source = annual_path(cfg, "raw_annual_dir").resolve()
    output = annual_path(cfg, "split_annual_dir").resolve()
    segments_root = None
    dump_segments = bool(params.get("dump_segments"))
    if dump_segments:
        segments_root = annual_path(cfg, "segments_annual_dir").resolve()

    codes = [str(code) for code in (params.get("codes") or []) if str(code).strip()]
    skip_existing = bool(params.get("skip_existing", True))

    job.log(f"扫描 PDF：{source}")
    jobs = collect_pdfs(source, codes, [])
    job.log(f"待处理 {len(jobs)} 个 PDF，输出到 {output}")

    ok = 0
    skipped = 0
    failed: list[dict[str, str]] = []
    outputs: list[str] = []

    for index, (pdf, root) in enumerate(jobs):
        job.check_cancelled()
        job.set_progress(index / len(jobs), f"切分 {pdf.name}（{index + 1}/{len(jobs)}）")
        target = split_target(pdf, root, output)
        if skip_existing and target.is_file() and target.stat().st_mtime >= pdf.stat().st_mtime:
            skipped += 1
            job.log(f"[跳过] 已有较新的 JSON：{target.name}")
            continue
        try:
            result = split_pdf(
                pdf,
                root,
                output,
                dump_segments=dump_segments,
                segments_root=segments_root,
            )
        except SectionMapError as exc:
            failed.append({"pdf": pdf.name, "error": str(exc)})
            job.log(f"[失败] {pdf.name}：{exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - 单个 PDF 失败不影响其它 PDF
            failed.append({"pdf": pdf.name, "error": f"{type(exc).__name__}: {exc}"})
            job.log(f"[失败] {pdf.name}：{exc}")
            continue

        if result is None:
            skipped += 1
            job.log(f"[跳过] 未抽出文字：{pdf.name}")
        else:
            ok += 1
            try:
                outputs.append(result.resolve().relative_to(resolve_path(cfg, ".").resolve()).as_posix())
            except ValueError:
                outputs.append(str(result))

    job.set_progress(1.0, f"切分完成：成功 {ok}，跳过 {skipped}，失败 {len(failed)}")
    job.log(f"切分完成：成功 {ok}，跳过 {skipped}，失败 {len(failed)}")
    return {
        "total": len(jobs),
        "ok": ok,
        "skipped": skipped,
        "failed": failed,
        "outputs": outputs,
    }
