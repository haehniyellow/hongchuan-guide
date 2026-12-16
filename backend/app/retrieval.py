"""资料检索。S2 用 BGE-small-zh 向量 + 余弦相似度。

阈值重定：内置主题对正确资料的最高余弦相似度为 0.654~0.767，
离题主题（恐龙灭绝）最高仅 0.281，故取 MIN_SCORE=0.5 居中分隔。
"""
import json

from . import embed
from .config import ROOT

MIN_SCORE = 0.5


def load_knowledge():
    return json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))


def search(topic, top_k=3):
    kb = load_knowledge()
    if not kb:
        return []
    q = embed.embed(topic)[0]
    mat = embed.embed([k["title"] + " " + k["content"] for k in kb])
    sims = mat @ q
    scored = [(float(s), k) for s, k in zip(sims, kb) if s >= MIN_SCORE]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [k for _, k in scored[:top_k]]
