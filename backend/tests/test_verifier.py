import pytest

from app import config, db, llm, retrieval, service, verifier


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "API_KEY", "")


def test_retrieval_bge_hits_and_misses():
    assert retrieval.search("红船精神是怎么来的")[0]["id"] == "K4"
    assert retrieval.search("恐龙灭绝的原因") == []


def test_rule_catches_fabricated_year():
    src = [{"id": "K1", "content": "南湖革命纪念馆成立于1959年10月。"}]
    status, reason = verifier.verify(
        {"text": "纪念馆成立于1900年。", "source_ids": ["K1"], "type": "事实"}, src)
    assert status == "未通过" and "1900年" in reason


def test_rule_catches_name_not_in_cited():
    src = [{"id": "K1", "content": "南湖革命纪念馆成立于1959年10月。"}]
    status, reason = verifier.verify(
        {"text": "王会悟提出了转移建议。", "source_ids": ["K1"], "type": "事实"}, src)
    assert status == "未通过" and "王会悟" in reason


def test_grounded_sentence_passes():
    src = [{"id": "K4", "content": "红船精神的内涵是开天辟地、敢为人先的首创精神。"}]
    status, reason = verifier.verify(
        {"text": "红船精神的内涵是开天辟地、敢为人先的首创精神。", "source_ids": ["K4"], "type": "事实"}, src)
    assert status == "通过" and reason == ""


def test_intro_rule_only():
    src = [{"id": "K4", "content": "红船精神的内涵是开天辟地、敢为人先的首创精神。"}]
    ok, _ = verifier.verify({"text": "大家好，欢迎收听讲解。", "source_ids": [], "type": "导语"}, src)
    bad, _ = verifier.verify({"text": "大家好，今年是1949年。", "source_ids": [], "type": "导语"}, src)
    assert ok == "通过" and bad == "未通过"


def test_unfounded_blocked_then_rewritten(monkeypatch):
    monkeypatch.setattr(llm, "generate", lambda *a, **k: (
        [{"text": "红船精神是1949年提出的。", "source_ids": ["K4"], "type": "事实"}], True))
    monkeypatch.setattr(llm, "rewrite", lambda *a, **k: (
        "红船精神的内涵是开天辟地、敢为人先的首创精神。", True))
    p = service.create_script("红船精神", "青少年", "约 1 分钟")
    s = p["sentences"][0]
    assert s["status"] == "重写后通过" and s["retries"] == 1
    assert "1949" not in s["text"]


def test_rewrite_exhausts_to_unpassed(monkeypatch):
    monkeypatch.setattr(llm, "generate", lambda *a, **k: (
        [{"text": "红船精神是1949年提出的。", "source_ids": ["K4"], "type": "事实"}], True))
    monkeypatch.setattr(llm, "rewrite", lambda *a, **k: ("红船精神是1949年提出的。", True))
    p = service.create_script("红船精神", "青少年", "约 1 分钟")
    s = p["sentences"][0]
    assert s["status"] == "未通过" and s["retries"] == 2 and s["reason"]


def test_update_reverifies():
    p = service.create_script("红船精神", "青少年", "约 1 分钟")
    sid = p["sentences"][1]["id"]
    bad = service.update_sentence(sid, "纪念馆成立于1900年。")
    assert bad["status"] == "未通过" and bad["reason"]
    good = service.update_sentence(sid, "红船精神的内涵是开天辟地、敢为人先的首创精神。")
    assert good["status"] == "通过" and good["reason"] == ""
    assert db.get_sentence(sid)["status"] == "通过"


def test_known_names_no_false_positive():
    names = verifier._known_names()
    assert "向复" not in names
    assert {"李达", "王会悟"} <= names


def test_rule_ignores_common_word():
    cited = "分为救亡图存、开天辟地、光辉历程、走向复兴四个部分。"
    assert verifier.rule_reasons("基本陈列走向复兴这一部分很有意义。", cited) == []


def test_release_marks_and_edit_clears():
    p = service.create_script("红船精神", "青少年", "约 1 分钟")
    sid = p["sentences"][1]["id"]
    out = service.set_release(sid, True)
    assert out["released"] == 1 and db.get_sentence(sid)["released"] == 1
    service.update_sentence(sid, "红船精神的内涵是开天辟地、敢为人先的首创精神。")
    assert db.get_sentence(sid)["released"] == 0
    assert service.set_release(999999, True) is None

