"""单文件任务模板：读取一个输入文件，将结果写入输出目录。

平台会为输入目录中的每个文件分别执行一次本脚本：

    python scripts/task_template.py --input <文件> --output <目录>

脚本不需要导入平台代码，也不需要报告进度；平台根据输出目录是否发生变化
统计成功和跳过，根据脚本是否异常结束统计失败。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="处理单个文件并写入输出目录")
    parser.add_argument("--input", type=Path, required=True, help="要处理的单个文件")
    parser.add_argument("--output", type=Path, required=True, help="输出目录")
    return parser.parse_args()


def process(input_path: Path, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{input_path.stem}.json"
    if output_path.is_file() and output_path.stat().st_mtime >= input_path.stat().st_mtime:
        return output_path
    output_path.write_text(
        json.dumps({"source": input_path.name}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return output_path


def main() -> None:
    args = parse_args()
    if not args.input.is_file():
        raise SystemExit(f"输入不是普通文件: {args.input}")
    process(args.input.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
