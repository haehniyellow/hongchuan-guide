"""重训对比：OCNLI + tune_60 重训小模型，与原始(仅 OCNLI)模型在 test_40 上各评一次。

方法约束：
- 不在训练过的样本上选阈值：在 tune_60 上做 5 折交叉验证，用「折外」预测选阈值。
- 不碰 test 调参：test 只在最后评一次。
- 决策与线上一致：先规则(年份/数字/人名须在资料句)，再小模型支持概率 >= T。
- 没有提升就保留原模型（不覆盖 models/ocnli_lr.joblib），如实记录。
重训模型仅另存为 models/ocnli_tune_lr.joblib 供检查，不自动部署。
"""
import csv
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "models"))
sys.path.insert(0, str(ROOT / "backend"))
import train as T  # noqa: E402
from app import verifier  # noqa: E402
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.model_selection import KFold  # noqa: E402
import joblib  # noqa: E402


def load_csv(name):
    with open(ROOT / "data" / "museum_samples" / name, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def label(row):
    h = (row.get("人工复核") or "").strip() or (row.get("预标签") or "").strip()
    return 0 if "不" in h else 1


def feats(model, rows):
    cited = [r["资料句"] for r in rows]
    sent = [r["待判句"] for r in rows]
    U = model.encode(cited, batch_size=64, normalize_embeddings=True, show_progress_bar=False, convert_to_numpy=True).astype(np.float32)
    V = model.encode(sent, batch_size=64, normalize_embeddings=True, show_progress_bar=False, convert_to_numpy=True).astype(np.float32)
    ov = np.array([T._overlap(a, b) for a, b in zip(cited, sent)], dtype=np.float32).reshape(-1, 1)
    X = np.hstack([U, V, np.abs(U - V), ov])
    y = np.array([label(r) for r in rows], dtype=np.int64)
    rf = np.array([bool(verifier.rule_reasons(r["待判句"], r["资料句"])) for r in rows])
    return X, y, rf


def predict(prob, rf, t):
    return np.where(rf | (prob < t), 0, 1)


def metrics(yt, yp):
    tp = int(((yt == 1) & (yp == 1)).sum()); fp = int(((yt == 0) & (yp == 1)).sum())
    fn = int(((yt == 1) & (yp == 0)).sum()); tn = int(((yt == 0) & (yp == 0)).sum())
    acc = (tp + tn) / len(yt) if len(yt) else 0.0

    def f1(a, b, c):
        p = a / (a + b) if (a + b) else 0.0
        r = a / (a + c) if (a + c) else 0.0
        return 2 * p * r / (p + r) if (p + r) else 0.0
    return acc, f1(tp, fp, fn), f1(tn, fn, fp), (tp, fp, fn, tn)


def main():
    t0 = time.time()
    ds = T._load_ocnli()
    names = ds["train"].features["label"].names
    model = T._load_bge()
    X_oc, y_oc = T.build_xy(model, T._split(ds, "train"), names)
    print(f"[ocnli] train={len(y_oc)}  encode+特征耗时={time.time()-t0:.1f}s")

    tune, test = load_csv("tune_60.csv"), load_csv("test_40.csv")
    X_tu, y_tu, rf_tu = feats(model, tune)
    X_te, y_te, rf_te = feats(model, test)
    print(f"[data] tune={len(y_tu)}(支持{int(y_tu.sum())}/不支持{int((y_tu==0).sum())})  test={len(y_te)}(支持{int(y_te.sum())}/不支持{int((y_te==0).sum())})")

    # 1) tune 5 折交叉验证，折外预测选阈值（最大化「不支持」F1，并列取误放行更少、再取接近 0.5）
    oof = np.zeros(len(y_tu))
    for tr, va in KFold(n_splits=5, shuffle=True, random_state=0).split(X_tu):
        clf = LogisticRegression(max_iter=1000).fit(
            np.vstack([X_oc, X_tu[tr]]), np.concatenate([y_oc, y_tu[tr]]))
        oof[va] = clf.predict_proba(X_tu[va])[:, 1]
    best = None
    for ti in range(5, 96):
        t = ti / 100
        acc, f1p, f1n, cm = metrics(y_tu, predict(oof, rf_tu, t))
        key = (round(f1n, 6), -cm[1], -abs(t - 0.5))
        if best is None or key > best[0]:
            best = (key, t, acc, f1p, f1n, cm)
    _, T_cv, acc_cv, f1p_cv, f1n_cv, cm_cv = best
    print(f"[cv-tune] 折外选定 T={T_cv:.2f}  acc={acc_cv:.4f}  F1支持={f1p_cv:.4f}  F1不支持={f1n_cv:.4f}  混淆={cm_cv}")

    # 2) 最终模型：OCNLI + 全部 tune_60
    clf = LogisticRegression(max_iter=1000).fit(np.vstack([X_oc, X_tu]), np.concatenate([y_oc, y_tu]))
    joblib.dump(clf, ROOT / "models" / "ocnli_tune_lr.joblib")

    # 3) test 只评一次（重训模型 + CV 选定阈值）
    prob_te = clf.predict_proba(X_te)[:, 1]
    acc, f1p, f1n, cm = metrics(y_te, predict(prob_te, rf_te, T_cv))
    print(f"[重训@test] T={T_cv:.2f}  acc={acc:.4f}  F1支持={f1p:.4f}  F1不支持={f1n:.4f}  混淆={cm}  误放行={cm[1]}  误拦截={cm[2]}")

    # 4) 原始模型（仅 OCNLI）在 test 上、阈值 0.5 作对照
    clf0 = joblib.load(ROOT / "models" / "ocnli_lr.joblib")
    prob0 = clf0.predict_proba(X_te)[:, 1]
    acc0, f1p0, f1n0, cm0 = metrics(y_te, predict(prob0, rf_te, 0.5))
    print(f"[原始@test] T=0.50  acc={acc0:.4f}  F1支持={f1p0:.4f}  F1不支持={f1n0:.4f}  混淆={cm0}  误放行={cm0[1]}  误拦截={cm0[2]}")

    improved = (f1n > f1n0) and (acc >= acc0)
    print(f"[结论] 重训 vs 原始（test，不支持F1 {f1n:.4f} vs {f1n0:.4f}，acc {acc:.4f} vs {acc0:.4f}）："
          f"{'有提升' if improved else '无明显提升 → 保留原模型'}")


if __name__ == "__main__":
    main()
