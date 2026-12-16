"""资料检索。S2 用 BGE-small-zh 向量 + 余弦相似度。

阈值重定：内置主题对正确资料的最高余弦相似度为 0.654~0.767，
离题主题（恐龙灭绝）最高仅 0.281，故取 MIN_SCORE=0.5 居中分隔。
"""
import json

from . import embed
from .config import ROOT

# 相似度门槛 0.5（依据见文件头）：库内主题最高分 0.65~0.77、离题主题最高仅 0.281，取中点分隔在题与离题。
MIN_SCORE = 0.5


# 每次调用直读知识库 JSON：库很小（当前 4 条），不做缓存以免一致性问题。
def load_knowledge():
    return json.loads((ROOT / "data" / "knowledge.json").read_text(encoding="utf-8"))


# 检索主流程：主题向量与每条「标题+内容」向量点乘得余弦分，过滤低分后降序取前 top_k。
# 现状每次生成时对全库重新编码——库小所以可接受；库变大时应改为预编码入库。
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
