"""BGE-small-zh 向量化，供检索与事实核查共用。模型权重缓存于 models/cache（已 gitignore）。"""
import numpy as np

from . import config

_model = None


def get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer("BAAI/bge-small-zh-v1.5",
                                     cache_folder=str(config.ROOT / "models" / "cache"))
    return _model


def embed(texts):
    if isinstance(texts, str):
        texts = [texts]
    return get_model().encode(list(texts), normalize_embeddings=True,
                              show_progress_bar=False,
                              convert_to_numpy=True).astype(np.float32)
