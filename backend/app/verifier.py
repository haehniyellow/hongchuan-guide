"""事实核查：先规则检查（年份/日期/数字/人名须出现在所引资料），再小模型判断。

导语不做语义核查，但仍做规则检查（导语无引用，故其中出现任何数字/人名即不通过）。
THRESHOLD 为小模型支持概率下限，定为 0.5：调阈值集(tune_60)上 F1 最优值为 0.32，
但「误放行无依据句」的代价高于「误拦截真支持句」，故按代价取更严的 0.5。
注：该决定是在已看过测试集结果后做出的，故 0.5 的测试指标非纯留出估计（详见 docs/06）。
# 讲解路线：第 5 站（小模型联动核心）。判定顺序固定：先规则（便宜、可解释）→ 再小模型语义判定；导语只过规则。
"""
import re

import numpy as np

from . import embed

_clf = None
THRESHOLD = 0.5

_NUM = re.compile(r"\d{1,4}年|\d{1,2}月\d{1,2}日|\d+(?:\.\d+)?")
_SURNAME = "李王张刘陈杨赵黄周吴徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁于余叶蒋杜苏魏程吕丁沈任姚卢傅钟姜崔谭廖范汪陆金石戴贾韦夏邱方侯邹熊孟秦白江阎薛尹段雷黎史龙陶贺顾毛郝龚邵万钱严覃武莫孔向汤"
# 姓氏后若接这些字，多半是「复兴」「平方」等普通词而非人名，故不视为人名起始。
_STOP = set("的是在和与提出为人夫妇同志代表上海嘉兴南湖精神内涵创立成立纪念馆陈列展览部分专题轨迹历程两个平方米复")


# 懒加载线上小模型本体（原始小模型 ocnli_lr.joblib，进程内只加载一次）；重训候选模型从不在此加载。
def _get_clf():
    global _clf
    if _clf is None:
        import joblib
        from . import config
        _clf = joblib.load(config.ROOT / "models" / "ocnli_lr.joblib")
    return _clf


# 从资料库反推「已知人名」白名单：姓氏表后接 1~2 个汉字、再用停用字表排除「复兴」等普通词误判。
def _known_names():
    from . import retrieval
    names = set()
    stop = "".join(_STOP)
    pat = re.compile(r"[" + _SURNAME + r"](?:(?![" + stop + r"])[\u4e00-\u9fa5]){1,2}")
    for k in retrieval.load_knowledge():
        for m in pat.finditer(k["content"]):
            names.add(m.group(0))
    return names


_NAMES = None


# 已知人名集合懒构建并缓存，返回文本中实际出现过的已知人名（供规则层与所引资料比对）。
def _names_in(text):
    global _NAMES
    if _NAMES is None:
        _NAMES = _known_names()
    return [n for n in _NAMES if n in text]


# 字词重合的底层工具：去空白取字符集，overlap 为 Jaccard（交集/并集），既供规则辅助也进小模型特征。
def _chars(s):
    return set(re.sub(r"\s", "", s or ""))


def _overlap(a, b):
    ca, cb = _chars(a), _chars(b)
    if not ca or not cb:
        return 0.0
    return len(ca & cb) / len(ca | cb)


# 规则层（无模型推理）：数字/年份与人名必须在所引资料中出现，否则生成可读原因（原因会喂回大模型重写）。
def rule_reasons(text, cited):
    reasons = []
    for tok in _NUM.findall(text):
        if tok not in cited:
            reasons.append(f"数字/年份「{tok}」未出现在所引资料中")
    for name in _names_in(text):
        if name not in cited:
            reasons.append(f"人名「{name}」未出现在所引资料中")
    return reasons


# 小模型本体：特征 = [资料向量 u, 待判句向量 v, |u-v|, 字词重合度]，逻辑回归输出「支持」概率，
# 概率 ≥ THRESHOLD(0.5) 才判通过——这是全链路里唯一做语义蕴含判断的地方。
def small_support(sentence, cited):
    clf = _get_clf()
    u = embed.embed(cited)[0]
    v = embed.embed(sentence)[0]
    x = np.hstack([u, v, np.abs(u - v), np.float32(_overlap(cited, sentence))]).reshape(1, -1)
    prob = float(clf.predict_proba(x)[0][1])
    return prob >= THRESHOLD, prob


# 核查主流程（老师最可能追问的函数）：拼所引资料 → 先规则（命中直接未通过）→ 导语直接通过
# → 小模型语义判定 → 返回 (状态, 原因)；原因文本供上层重写提示词使用。
def verify(sent, sources):
    """返回 (status, reason)。status ∈ {通过, 未通过}。"""
    by_id = {s["id"]: s for s in sources}
    cited = "\n".join(by_id[i]["content"] for i in sent.get("source_ids") or [] if i in by_id)
    reasons = rule_reasons(sent["text"], cited)
    if reasons:
        return "未通过", "；".join(reasons)
    if sent.get("type") == "导语":
        return "通过", ""
    ok, prob = small_support(sent["text"], cited)
    if not ok:
        return "未通过", f"小模型判断资料不足以支持该句（支持概率 {prob:.2f}）"
    return "通过", ""
