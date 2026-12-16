"""S2 小模型训练：OCNLI + BGE-small-zh 向量特征 + 逻辑回归。

标签映射：蕴含=支持(1)，中立/矛盾=不支持(0)。
特征：u=资料句向量, v=生成句向量, 拼接 [u, v, |u-v|, 字词重合度]。
在 OCNLI 验证集(dev)上输出准确率与 F1，并记录训练耗时。
下载直连失败时自动切换国内镜像 hf-mirror.com。
"""
import json
import os
import re
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
CACHE = MODELS / "cache"
MIRROR = "https://hf-mirror.com"
BGE_NAME = "BAAI/bge-small-zh-v1.5"
LABEL2Y = {"entailment": 1, "neutral": 0, "contradiction": 0}


def _load_ocnli():
    from datasets import load_dataset
    candidates = [("clue/clue", "ocnli"), ("clue", "ocnli")]
    last = None
    for name, cfg in candidates:
        for endpoint in (None, MIRROR):
            if endpoint:
                os.environ["HF_ENDPOINT"] = endpoint
            try:
                ds = load_dataset(name, cfg) if cfg else load_dataset(name)
                print(f"[ocnli] source={name}/{cfg} endpoint={endpoint or 'default'}")
                return ds
            except Exception as e:  # noqa: BLE001
                last = e
    raise RuntimeError(f"OCNLI 下载失败: {last}")


def _load_bge():
    from sentence_transformers import SentenceTransformer
    last = None
    for endpoint in (None, MIRROR):
        if endpoint:
            os.environ["HF_ENDPOINT"] = endpoint
        try:
            model = SentenceTransformer(BGE_NAME, cache_folder=str(CACHE))
            print(f"[bge] source={BGE_NAME} endpoint={endpoint or 'default'}")
            return model
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"BGE 下载失败: {last}")


def _split(ds, *names):
    for n in names:
        if n in ds:
            return ds[n]
    raise KeyError(f"缺少 split: {names}, 实际有 {list(ds)}")


def _label_name(row, names):
    lab = row["label"]
    if isinstance(lab, str):
        return lab
    if names and 0 <= lab < len(names):
        return names[lab]
    return None


def _chars(s):
    return set(re.sub(r"\s", "", s or ""))


def _overlap(a, b):
    ca, cb = _chars(a), _chars(b)
    if not ca or not cb:
        return 0.0
    return len(ca & cb) / len(ca | cb)


def build_xy(model, split, names):
    s1, s2, ys = [], [], []
    for row in split:
        name = _label_name(row, names)
        if name not in LABEL2Y:
            continue
        s1.append(row["sentence1"])
        s2.append(row["sentence2"])
        ys.append(LABEL2Y[name])
    u = model.encode(s1, batch_size=64, normalize_embeddings=True,
                     show_progress_bar=False, convert_to_numpy=True).astype(np.float32)
    v = model.encode(s2, batch_size=64, normalize_embeddings=True,
                     show_progress_bar=False, convert_to_numpy=True).astype(np.float32)
    ov = np.array([_overlap(a, b) for a, b in zip(s1, s2)], dtype=np.float32).reshape(-1, 1)
    X = np.hstack([u, v, np.abs(u - v), ov])
    return X, np.array(ys, dtype=np.int64)


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    ds = _load_ocnli()
    names = getattr(ds["train"].features["label"], "names", None)
    model = _load_bge()

    t0 = time.time()
    X_tr, y_tr = build_xy(model, _split(ds, "train"), names)
    X_va, y_va = build_xy(model, _split(ds, "validation", "dev"), names)
    enc_t = time.time() - t0

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, f1_score

    t0 = time.time()
    clf = LogisticRegression(max_iter=1000)
    clf.fit(X_tr, y_tr)
    train_t = time.time() - t0

    pred = clf.predict(X_va)
    acc = accuracy_score(y_va, pred)
    f1 = f1_score(y_va, pred)

    print(f"[data] train={len(y_tr)} dev={len(y_va)} pos_rate_train={y_tr.mean():.3f} pos_rate_dev={y_va.mean():.3f}")
    print(f"[time] encode={enc_t:.1f}s train={train_t:.1f}s")
    print(f"[metric] dev accuracy={acc:.4f} f1={f1:.4f}")

    import joblib
    joblib.dump(clf, MODELS / "ocnli_lr.joblib")
    (MODELS / "ocnli_meta.json").write_text(json.dumps(
        {"bge": BGE_NAME, "dim": int(u_dim(model)), "features": "u,v,abs(u-v),char_overlap"},
        ensure_ascii=False), encoding="utf-8")
    print("[save] models/ocnli_lr.joblib, models/ocnli_meta.json")


def u_dim(model):
    return model.get_sentence_embedding_dimension()


if __name__ == "__main__":
    main()
