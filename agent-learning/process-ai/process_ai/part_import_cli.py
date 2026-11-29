"""`python -m process_ai import-part`：特征识别结果 + 工艺卡 → 需求单。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .nc_check import _forgiving_stdout
from .part_import import import_part

EXIT_OK = 0
EXIT_BAD_INPUT = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m process_ai import-part",
        description=(
            "把特征识别结果（features.json）与工艺卡（process-card.json）转成需求单。"
            "**不猜**：认不出的特征、推断出来的尺寸都会报出来"
        ),
    )
    parser.add_argument("features", help="features.json 路径")
    parser.add_argument("--card", default=None, help="process-card.json 路径（不给就只有特征）")
    parser.add_argument("--stage", default="", help="指定阶段（粗车/半精车/精车）；默认按工艺卡推断")
    parser.add_argument("--tool", default="", help="刀片类型（规则里 7 条按刀具限定）")
    parser.add_argument("--out", default=None, help="写出需求单 JSON 的路径")
    parser.add_argument("--json", action="store_true", help="把需求单打到标准输出（给程序读）")
    args = parser.parse_args(argv)

    _forgiving_stdout()
    try:
        part = import_part(args.features, card_path=args.card, stage=args.stage, tool=args.tool)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_BAD_INPUT

    if args.json:
        print(json.dumps(part.spec, ensure_ascii=False, indent=2))
    else:
        print(part.summary())

    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(part.spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if not args.json:
            print(f"已写出需求单：{target}")
    return EXIT_OK
