"""零件特征词表：把「识别得出来的」和「只能人工填的」分开。

**为什么需要这一层**：规则库 `applies_to.features` 里有 36 个词，其中
「端面 / 外圆 / 切槽」是几何特征（三维识别能给），而「长悬伸 / 低刚性工件 /
断屑不良」是工况条件（识别给不了）。混在一个字段里，下游拿到的输入必然对不上。

词表把 36 个词归一成三档：

| 档 | 谁提供 | 例子 |
| --- | --- | --- |
| `geometry` | 特征识别 / CAD 解析 | 端面、外圆、切槽、螺纹、倒角 |
| `condition` | **人工填** | 长悬伸、低刚性工件、断屑不良 |
| `part_type` | 由特征组合判断或人工填 | 轴类、台阶轴、法兰 |

`features.json` 的格式就按这三档分开写，见 `describe()`。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

VOCAB_PATH = Path(__file__).resolve().parents[1] / "rules" / "特征词表.json"

_cache: dict[str, object] | None = None


def load_vocab(path: Path | str = VOCAB_PATH) -> dict[str, dict[str, dict]]:
    """读词表（按 mtime 缓存）。三档结构：`{档: {规范词: {synonyms, attributes}}}`。"""
    global _cache
    target = Path(path)
    stamp = target.stat().st_mtime
    key = f"{target}:{stamp}"
    if _cache is not None and _cache.get("key") == key:
        return _cache["vocab"]  # type: ignore[return-value]

    raw = json.loads(target.read_text(encoding="utf-8"))
    vocab = {bucket: raw[bucket] for bucket in ("geometry", "condition", "part_type")}
    _cache = {"key": key, "vocab": vocab}
    return vocab


def lookup(word: str, vocab: dict[str, dict[str, dict]] | None = None) -> tuple[str, str] | None:
    """词 → (档, 规范词)。找不到返回 `None`（**不猜**，猜错了下游全错）。"""
    vocab = vocab or load_vocab()
    target = (word or "").strip()
    if not target:
        return None
    for bucket, entries in vocab.items():
        for canonical, meta in entries.items():
            if target == canonical or target in (meta.get("synonyms") or []):
                return bucket, canonical
    return None


def normalize(word: str, vocab: dict[str, dict[str, dict]] | None = None) -> str:
    """归一成规范词；认不出的原样返回（由调用方决定是报错还是放过）。"""
    found = lookup(word, vocab)
    return found[1] if found else (word or "").strip()


def describe(vocab: dict[str, dict[str, dict]] | None = None) -> str:
    """打一张给人看的表：三档各有哪些词。"""
    vocab = vocab or load_vocab()
    lines = ["档位        词数  规范词"]
    for bucket, entries in vocab.items():
        lines.append(f"{bucket:<11} {len(entries):>3}   {'、'.join(entries)}")
    return "\n".join(lines)


def validate_spec(spec: dict, vocab: dict[str, dict[str, dict]] | None = None) -> list[str]:
    """校验一份 `features.json`，返回问题清单（空 = 通过）。

    两类错误分开报，因为改法不同：

    - **档位放错**：把「长悬伸」写进 `geometry` —— 那句“识别工具给不了”就白说了；
    - **词不认识**：词表外的新词 —— 必须报错，静默忽略等于悄悄少查几条规则。
    """
    vocab = vocab or load_vocab()
    problems: list[str] = []

    for key in ("part_no", "geometry", "condition", "part_type"):
        if key not in spec:
            problems.append(f"缺字段 `{key}`")

    for bucket in ("geometry", "condition", "part_type"):
        items = spec.get(bucket)
        if items is None:
            continue
        if not isinstance(items, list):
            problems.append(f"`{bucket}` 应当是数组")
            continue
        for item in items:
            word = item.get("type") if isinstance(item, dict) else item
            if not isinstance(word, str) or not word.strip():
                problems.append(f"`{bucket}` 里有一项没有 type")
                continue
            found = lookup(word, vocab)
            if found is None:
                problems.append(f"`{bucket}` 里的「{word}」不在词表里，请先补词表")
            elif found[0] != bucket:
                problems.append(
                    f"「{word}」属于 {found[0]}（规范词 {found[1]}），不该写进 {bucket}"
                )
    return problems


def scan(folder: Path | str, vocab: dict[str, dict[str, dict]] | None = None) -> list[dict]:
    """扫一个目录下的 `*.json`，逐个校验。返回每个文件的一行摘要。

    为“整套真值”服务：单份能过不代表整套能过（漏字段、词表外新词常常只在某一份里出现）。
    """
    vocab = vocab or load_vocab()
    rows: list[dict] = []
    for path in sorted(Path(folder).glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            rows.append(
                {
                    "file": path.name,
                    "part_no": "?",
                    "geometry": 0,
                    "condition": 0,
                    "problems": [f"读不出来：{type(exc).__name__}"],
                }
            )
            continue
        rows.append(
            {
                "file": path.name,
                "part_no": spec.get("part_no") or spec.get("name") or "?",
                "geometry": len(spec.get("geometry") or []),
                "condition": len(spec.get("condition") or []),
                "problems": validate_spec(spec, vocab),
            }
        )
    return rows


def example() -> dict:
    """一份最小可用的 `features.json`（45 钢台阶轴）。"""
    return {
        "part_no": "TURN-DEMO-01",
        "material": "45 钢",
        "operation": "车削",
        "part_type": [{"type": "台阶轴"}],
        "geometry": [
            {"type": "外圆", "dia": 52, "length": 40},
            {"type": "台阶", "dia_from": 52, "dia_to": 40, "length": 50},
            {"type": "端面", "dia": 52},
            {"type": "倒角", "size": 1, "count": 2},
        ],
        "condition": [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="零件特征词表 / features.json 校验")
    parser.add_argument("--check", metavar="FILE", help="校验一份 features.json")
    parser.add_argument("--scan", metavar="DIR", help="批量校验一个目录下的真值文件")
    parser.add_argument("--example", action="store_true", help="打印一份示例")
    parser.add_argument("--word", help="查一个词属于哪一档")
    args = parser.parse_args(argv)

    if args.word:
        found = lookup(args.word)
        if found is None:
            print(f"「{args.word}」不在词表里", file=sys.stderr)
            return 1
        print(f"{args.word} → {found[0]} / {found[1]}")
        return 0

    if args.example:
        print(json.dumps(example(), ensure_ascii=False, indent=2))
        return 0

    if args.scan:
        rows = scan(args.scan)
        if not rows:
            print(f"{args.scan} 下没有 .json 文件", file=sys.stderr)
            return 1
        bad = 0
        print(f"{'文件':<22}{'零件':<12}{'几何':>4}{'工况':>4}  结果")
        for row in rows:
            ok = not row["problems"]
            bad += 0 if ok else 1
            print(
                f"{row['file']:<22}{row['part_no']:<12}"
                f"{row['geometry']:>4}{row['condition']:>4}  "
                f"{'通过' if ok else '不通过'}"
            )
            for item in row["problems"]:
                print(f"    - {item}")
        print(f"\n共 {len(rows)} 份，不通过 {bad} 份")
        return 0 if bad == 0 else 1

    if args.check:
        spec = json.loads(Path(args.check).read_text(encoding="utf-8"))
        problems = validate_spec(spec)
        if problems:
            print("不通过：", file=sys.stderr)
            for item in problems:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print("通过")
        return 0

    print(describe())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
