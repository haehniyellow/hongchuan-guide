import pytest

from app import config, db, llm, retrieval, service


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "API_KEY", "")


def test_search_hits_and_misses():
    assert retrieval.search("红船精神是怎么来的")[0]["id"] == "K4"
    assert retrieval.search("恐龙灭绝的原因") == []


def test_unknown_topic_needs_material():
    with pytest.raises(service.NeedMaterial):
        service.create_script("恐龙灭绝的原因", "青少年", "约 1 分钟")


def test_material_needs_url():
    with pytest.raises(service.NeedMaterial):
        service.create_script("新主题", "青少年", "约 1 分钟", "一段资料。")


def test_create_edit_delete():
    p = service.create_script("红船精神", "青少年", "约 1 分钟")
    sid = p["sentences"][1]["id"]
    assert p["mock"] and p["sentences"][1]["source_ids"]
    assert db.update_sentence(sid, "改过的句子。")
    assert db.get_project(p["id"])["sentences"][1]["text"] == "改过的句子。"
    assert db.delete_sentence(sid) and not db.delete_sentence(sid)


def test_llm_http_error_includes_api_code(monkeypatch):
    import io
    import urllib.error

    monkeypatch.setattr(config, "API_KEY", "test-secret-key")

    def fake_urlopen(req, timeout=0):
        body = b'{"error": {"code": "1113", "message": "insufficient balance test-secret-key"}}'
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(llm.LLMError) as exc:
        llm.generate("红船精神", "青少年", "约 1 分钟", [])
    msg = str(exc.value)
    assert "400" in msg and "1113" in msg and "insufficient balance" in msg
    assert "test-secret-key" not in msg


def test_parse_drops_unknown_sources():
    out = llm.parse_sentences('```json\n[{"text":"甲。","source_ids":["K1","X9"]}]\n```', {"K1"})
    assert out == [{"text": "甲。", "source_ids": ["K1"], "type": "事实"}]
    with pytest.raises(llm.LLMError):
        llm.parse_sentences("抱歉", set())
