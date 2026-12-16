"""用调阈值集校准小模型阈值，并在人工复核后的测试集上出指标（原始模型 ocnli_lr.joblib）。

- 真值：优先取「人工复核」列，空则回退「预标签」（AI 预标注）。
- 决策与线上一致：先规则（年份/数字/人名须在资料句），再小模型支持概率 >= T。
- 同时列出 T=0.32（tune 上 F1 最优）与 T=0.50（线上采用，按误放行代价更高而取严）在 tune/test 的结果。
不调用大模型，不用 mock；小模型为 models/ocnli_lr.joblib，向量为 BGE-small-zh。
"""
import csv
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app import embed, verifier  # noqa: E402

OUT = ROOT / "data" / "museum_samples"


def load(name):
    with open(OUT / name, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def truth(row):
    h = (row.get("人工复核") or "").strip()
    lab = h or (row.get("预标签") or "").strip()
    if "不" in lab:
        return 0, "人工" if h else "AI"
    if "支持" in lab:
        return 1, "人工" if h else "AI"
    return None, "空"


def prep(rows):
    cited = [r["资料句"] for r in rows]
    sent = [r["待判句"] for r in rows]
    U = embed.embed(cited)
    V = embed.embed(sent)
    clf = verifier._get_clf()
    probs, rule_fail = [], []
    for i, r in enumerate(rows):
        u, v = U[i], V[i]
        x = np.hstack([u, v, np.abs(u - v), np.float32(verifier._overlap(r["资料句"], r["待判句"]))]).reshape(1, -1)
        probs.append(float(clf.predict_proba(x)[0][1]))
        rule_fail.append(bool(verifier.rule_reasons(r["待判句"], r["资料句"])))
    return probs, rule_fail


def predict(probs, rule_fail, t):
    return [0 if (rf or p < t) else 1 for p, rf in zip(probs, rule_fail)]


def _f1(tp, fp, fn):
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    return 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0


def metrics(y_true, y_pred):
    tp = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 1)
    fp = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 1)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t == 1 and p == 0)
    tn = sum(1 for t, p in zip(y_true, y_pred) if t == 0 and p == 0)
    acc = (tp + tn) / len(y_true) if y_true else 0.0
    return acc, _f1(tp, fp, fn), _f1(tn, fn, fp), (tp, fp, fn, tn)


def main():
    tune, test = load("tune_60.csv"), load("test_40.csv")
    tune_lab = [truth(r) for r in tune]
    test_lab = [truth(r) for r in test]
    tune_human = sum(1 for _, s in tune_lab if s == "人工")
    test_human = sum(1 for _, s in test_lab if s == "人工")
    test_blank = sum(1 for y, s in test_lab if y is None)
    print(f"[label] tune 人工复核={tune_human}/{len(tune)}  test 人工复核={test_human}/{len(test)}  test 空白={test_blank}")
    if test_blank:
        print("!! 测试集仍有未标注行，无法出指标。请先补全人工复核。")
        return

    pt, rt = prep(tune)
    pe, re_ = prep(test)
    y_tune = [y for y, _ in tune_lab]
    y_test = [y for y, _ in test_lab]

    # tune 上 F1(不支持) 最优阈值（仅供参考）
    best = max(((metrics(y_tune, predict(pt, rt, ti / 100))[2], ti / 100) for ti in range(5, 96)))
    print(f"[tune] F1(不支持)最优阈值≈{best[1]:.2f}（F1不支持={best[0]:.4f}）；线上按误放行代价取 0.50")
    print(f"[tune] 规则命中(不支持)={sum(rt)}/{len(rt)}  [test] 规则命中={sum(re_)}/{len(re_)}")

    print("[对比] 阈值  集合    准确率   F1支持   F1不支持   误放行   误拦截   混淆(tp,fp,fn,tn)")
    for t in (0.32, 0.50):
        for nm, y, pr, rf in (("tune", y_tune, pt, rt), ("test", y_test, pe, re_)):
            acc, f1p, f1n, cm = metrics(y, predict(pr, rf, t))
            mark = "  <-线上采用" if (t == 0.50 and nm == "test") else ""
            print(f"[对比] {t:.2f}  {nm:<5}  {acc:.4f}   {f1p:.4f}   {f1n:.4f}    {cm[1]:>3}    {cm[2]:>3}   {cm}{mark}")

    print("[test] 阈值0.50 错判明细：")
    pred = predict(pe, re_, 0.50)
    for r, y, p, prob, rf in zip(test, y_test, pred, pe, re_):
        if y != p:
            tag = "规则" if rf else f"小模型p={prob:.2f}"
            kind = "误放行" if (y == 0 and p == 1) else "误拦截"
            print(f"  {kind} 真值={'支持' if y else '不支持'} [{tag}] 待判句={r['待判句']}")


if __name__ == "__main__":
    main()
