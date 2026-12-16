"""BGE-small-zh 向量化，供检索与事实核查共用。模型权重缓存于 models/cache（已 gitignore）。"""
# 讲解路线：第 4 站小模型层第一步。全项目共用同一套 BGE 向量——检索时算相似度、核查时拼特征向量。
import numpy as np

from . import config

_model = None


# 懒加载单例：首次调用才加载权重（慢在首次），之后全项目复用同一实例；权重缓存在 models/cache。
def get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer("BAAI/bge-small-zh-v1.5",
                                     cache_folder=str(config.ROOT / "models" / "cache"))
    return _model


# 统一向量入口：字符串自动包成单元素列表，归一化后点积即余弦相似度，返回 float32 矩阵。
def embed(texts):
    if isinstance(texts, str):
        texts = [texts]
    return get_model().encode(list(texts), normalize_embeddings=True,
                              show_progress_bar=False,
                              convert_to_numpy=True).astype(np.float32)
