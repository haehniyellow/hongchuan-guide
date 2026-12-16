"""读取人工标注后的 annotate.csv，统计“仅大模型”与“大模型+小模型”两种模式的无依据句子比例。

只统计人工已标注（是/否）的行；未标注的行计入“未标注”提示，不参与比例。
用法：backend/.venv/Scripts/python.exe eval/tally.py <annotate.csv>
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path


def main():
    if len(sys.argv) < 2:
        print("用法：eval/tally.py <annotate.csv>")
        sys.exit(1)
    path = Path(sys.argv[1])
    tot, bad, unlabeled = defaultdict(int), defaultdict(int), defaultdict(int)
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            mode = (row.get("模式") or "").strip()
            topic = (row.get("主题") or "").strip()
            lab = (row.get("是否无依据") or "").strip()
            if lab == "是":
                tot[mode] += 1
                bad[mode] += 1
                tot[(mode, topic)] += 1
                bad[(mode, topic)] += 1
            elif lab == "否":
                tot[mode] += 1
                tot[(mode, topic)] += 1
            else:
                unlabeled[mode] += 1

    if not tot:
        print("没有任何已标注（是/否）的行，请先人工标注 annotate.csv 的“是否无依据”列。")
        sys.exit(1)

    print("== 无依据句子比例（人工标注） ==")
    for mode in sorted({k for k in tot if isinstance(k, str)}):
        n, b = tot[mode], bad[mode]
        extra = f"（另有 {unlabeled[mode]} 行未标注）" if unlabeled[mode] else ""
        print(f"{mode}: {b}/{n} = {b / n:.3f} {extra}")
    print("\n== 分主题 ==")
    for (mode, topic) in sorted(k for k in tot if isinstance(k, tuple)):
        n, b = tot[(mode, topic)], bad[(mode, topic)]
        print(f"{mode} | {topic}: {b}/{n} = {b / n:.3f}")


if __name__ == "__main__":
    main()
