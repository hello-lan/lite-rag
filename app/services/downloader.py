"""年报下载任务：复用 scripts/download_report.py 的多数据源下载。"""

from __future__ import annotations

from typing import Any

from app.services.jobs import Job
from app.services.paths import annual_path


def run_download(job: Job, cfg: dict, params: dict[str, Any]) -> dict[str, Any]:
    from scripts.download_report import (
        REPORT_PROFILES,
        _random_sleep,
        download_single_stock,
        parse_stock_codes,
    )

    codes = parse_stock_codes(str(params.get("codes") or ""))
    if not codes:
        raise SystemExit("请至少提供一个股票代码")

    report_type = str(params.get("report_type") or "annual")
    if report_type not in REPORT_PROFILES:
        raise SystemExit(f"不认识的材料类型: {report_type}")
    category = params.get("category") or None
    if category and category not in REPORT_PROFILES[report_type]["categories"]:
        names = "、".join(REPORT_PROFILES[report_type]["categories"])
        raise SystemExit(f"类别只能是 {names}")

    save_dir = str(annual_path(cfg, "raw_annual_dir"))
    start_year = params.get("start_year")
    end_year = params.get("end_year")
    delay = params.get("delay")
    preferred_source = params.get("preferred_source") or None
    max_results = params.get("max_results")

    job.log(
        f"开始下载：{len(codes)} 只股票，类型 {report_type}"
        + (f"，类别 {category}" if category else "")
        + f"，年份 {start_year or '不限'}-{end_year or '不限'}"
    )
    job.log(f"保存目录：{save_dir}")

    files: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for index, code in enumerate(codes):
        job.check_cancelled()
        job.set_progress(index / len(codes), f"正在下载 {code}（{index + 1}/{len(codes)}）")
        try:
            reports, source = download_single_stock(
                stock_code=code,
                save_dir=save_dir,
                start_year=start_year,
                end_year=end_year,
                report_type=report_type,
                category=category,
                delay=delay,
                preferred_source=preferred_source,
                max_results=max_results,
            )
        except Exception as exc:  # noqa: BLE001 - 单个股票失败不影响其它股票
            failed.append({"stock_code": code, "error": f"{type(exc).__name__}: {exc}"})
            job.log(f"[失败] {code}: {exc}")
            continue

        if not reports:
            failed.append({"stock_code": code, "error": "所有数据源都没有结果"})
            summaries.append({"stock_code": code, "source": None, "count": 0})
            continue

        summaries.append({"stock_code": code, "source": source, "count": len(reports)})
        for item in reports:
            files.append(
                {
                    "stock_code": item.get("stock_code", code),
                    "title": item.get("title", ""),
                    "file_path": item.get("file_path", ""),
                    "year": item.get("year"),
                    "announce_date": item.get("announce_date", ""),
                    "source": item.get("source", source or ""),
                }
            )

        if index < len(codes) - 1:
            _random_sleep(float(delay) if delay else 1.0)

    job.set_progress(1.0, f"下载完成：{len(files)} 个文件")
    job.log(f"下载完成：成功 {len(summaries) - len(failed)} 只，失败 {len(failed)} 只，共 {len(files)} 个文件")
    return {
        "codes": codes,
        "files": files,
        "stocks": summaries,
        "failed": failed,
    }
