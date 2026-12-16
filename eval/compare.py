"""S4 对比实验：同一批主题分别跑“仅大模型”和“大模型+小模型”，输出稿件供人工标注无依据句子，并统计耗时。

无依据句子比例由人工标注后通过 eval/tally.py 统计，本脚本不代填、不估算。
用法：backend/.venv/Scripts/python.exe eval/compare.py
产出：eval/out/<时间戳>/ 下每个主题两种模式的稿件、annotate.csv（待人工标注）、timing.json。
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import llm, retrieval, service  # noqa: E402

TOPICS = ["红船精神是怎么来的", "中共一大为什么转移到南湖", "基本陈列红船起航"]
AUDIENCE, DURATION = "青少年", "约 1 分钟"
MODE_A, MODE_B = "仅大模型", "大模型+小模型"


def _retry(fn, *args, tries=3, wait=10):
    last = None
    for _ in range(tries):
        try:
            return fn(*args)
        except llm.LLMError as e:
            last = e
            time.sleep(wait)
    raise last


def run_topic(idx, topic, outdir, rows):
    sources = retrieval.search(topic)
    if not sources:
        print(f"[skip] {topic}：资料库无命中")
        return None

    t0 = time.time()
    sentences, mocked = _retry(llm.generate, topic, AUDIENCE, DURATION, sources)
    t_gen = time.time() - t0

    (outdir / f"{idx}_{MODE_A}.md").write_text(
        f"# {topic}（{MODE_A}）\n\n" + "\n\n".join(s["text"] for s in sentences) + "\n",
        encoding="utf-8")
    for i, s in enumerate(sentences):
        rows.append({"主题": topic, "模式": MODE_A, "句序": i + 1, "句子": s["text"],
                     "引用": ",".join(s.get("source_ids") or []), "是否无依据": ""})

    t0 = time.time()
    checked = []
    for s in sentences:
        text, status, reason, retries = _retry(service._verify_loop, s, sources)
        checked.append({**s, "text": text, "status": status, "reason": reason, "retries": retries})
    t_verify = time.time() - t0

    (outdir / f"{idx}_{MODE_B}.md").write_text(
        f"# {topic}（{MODE_B}）\n\n"
        + "\n\n".join(f"{s['text']}\n（{s['status']}" + (f"：{s['reason']}" if s["reason"] else "") + "）"
                      for s in checked) + "\n",
        encoding="utf-8")
    for i, s in enumerate(checked):
        rows.append({"主题": topic, "模式": MODE_B, "句序": i + 1, "句子": s["text"],
                     "引用": ",".join(s.get("source_ids") or []), "是否无依据": ""})

    timing = {"主题": topic, "mock": mocked,
              "仅大模型_秒": round(t_gen, 1),
              "大模型加小模型_秒": round(t_gen + t_verify, 1),
              "句数": len(sentences),
              "B状态": [s["status"] for s in checked]}
    print(f"[done] {topic} | A={timing['仅大模型_秒']}s B={timing['大模型加小模型_秒']}s "
          f"句数={len(sentences)} B状态={timing['B状态']}")
    return timing


def main():
    stamp = time.strftime("%Y%m%d_%H%M%S")
    outdir = ROOT / "eval" / "out" / stamp
    outdir.mkdir(parents=True, exist_ok=True)
    rows, timings = [], []
    for i, topic in enumerate(TOPICS, 1):
        t = run_topic(i, topic, outdir, rows)
        if t:
            timings.append(t)

    import csv
    cols = ["主题", "模式", "句序", "句子", "引用", "是否无依据"]
    with open(outdir / "annotate.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    (outdir / "timing.json").write_text(json.dumps(timings, ensure_ascii=False, indent=2),
                                        encoding="utf-8")

    print("\n== 耗时对比（秒） ==")
    print(f"{'主题':<16}{'仅大模型':>10}{'大模型+小模型':>14}")
    for t in timings:
        print(f"{t['主题']:<16}{t['仅大模型_秒']:>10}{t['大模型加小模型_秒']:>14}")
    if timings:
        sa = sum(t["仅大模型_秒"] for t in timings)
        sb = sum(t["大模型加小模型_秒"] for t in timings)
        print(f"{'合计':<16}{sa:>10}{sb:>14}")
    print(f"\n稿件与待标注表在：{outdir}")
    print("人工标注 annotate.csv 的“是否无依据”列（是/否）后，运行：")
    print(f"  backend/.venv/Scripts/python.exe eval/tally.py {outdir / 'annotate.csv'}")


if __name__ == "__main__":
    main()
