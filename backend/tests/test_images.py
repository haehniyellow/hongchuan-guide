import io
import json
from urllib.parse import parse_qs, urlparse

from PIL import Image

from app import images

HONGCHUAN_TOPIC = "红船精神是怎么来的"


def _jpeg_bytes(w=1200, h=800, color=(200, 120, 60)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return buf.getvalue()


def _page(title, license_name, w=1600, h=1200, mime="image/jpeg", artist="Someone", desc="南湖红船"):
    return {
        "title": f"File:{title}",
        "imageinfo": [{
            "width": w, "height": h, "mime": mime,
            "thumburl": "https://upload.wikimedia.org/thumb/x.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:X",
            "extmetadata": {
                "LicenseShortName": {"value": license_name},
                "LicenseUrl": {"value": "https://example.org/license"},
                "Artist": {"value": f"<a>{artist}</a>"},
                "ImageDescription": {"value": desc},
            },
        }],
    }


def _opener(pages, image_bytes=None, fail_download=False, search_pages=None, category_pages=None):
    """假 opener：API 按参数类型返回 pages（分类/搜索可分别给），缩略图返回小 JPEG；记录调用过的 URL。"""
    calls = []

    def opener(url, timeout):
        calls.append(url)
        if "w/api.php" in url:
            qs = parse_qs(urlparse(url).query)
            if "gcmtitle" in qs and category_pages is not None:
                use = category_pages
            elif "gsrsearch" in qs and search_pages is not None:
                use = search_pages
            else:
                use = pages
            payload = {"query": {"pages": {str(i + 1): p for i, p in enumerate(use)}}}
            return json.dumps(payload).encode("utf-8")
        if fail_download:
            raise OSError("network down")
        return image_bytes if image_bytes is not None else _jpeg_bytes()

    opener.calls = calls
    return opener


def test_license_tier():
    assert images.license_tier("CC0") == 0
    assert images.license_tier("Public domain") == 0
    assert images.license_tier("CC BY 3.0") == 0
    assert images.license_tier("CC BY-SA 4.0") == 1
    assert images.license_tier("CC BY-NC 4.0") is None
    assert images.license_tier("CC BY-ND 4.0") is None
    assert images.license_tier("WTFPL") is None
    assert images.license_tier("") is None


def test_get_photo_prefers_non_sa(tmp_path):
    pages = [
        _page("SA红船.jpg", "CC BY-SA 4.0", artist="A"),
        _page("南湖红船.jpg", "CC BY 3.0", artist="B作者"),
    ]
    got = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert got is not None
    assert got["title"] == "南湖红船.jpg" and got["license"] == "CC BY 3.0"
    assert got["artist"] == "B作者" and got["credit_required"] is True


def test_get_photo_uses_sa_when_only_sa(tmp_path):
    pages = [_page("嘉兴南湖红船2021.jpg", "CC BY-SA 4.0", artist="ScareCriterion12", desc="Red Boat in South Lake")]
    got = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert got is not None
    assert got["license"] == "CC BY-SA 4.0" and got["credit_required"] is True


def test_get_photo_rejects_unusable(tmp_path):
    pages = [
        _page("古籍.djvu", "Public domain", mime="application/octet-stream", desc="海量扫描"),
        _page("小图.jpg", "CC BY 3.0", w=640, h=480),
        _page("无关图.jpg", "CC BY 3.0", desc="a totally unrelated picture of cats"),
        _page("竖图.jpg", "CC BY 3.0", w=800, h=1600),
        _page("禁许可.jpg", "CC BY-NC 4.0"),
    ]
    opener = _opener(pages, search_pages=[])  # 主题搜索也无结果
    assert images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=opener) is None
    # 两个分类来源和主题搜索都没选到可用候选，不应下载任何缩略图
    assert all("w/api.php" in u for u in opener.calls)


def test_get_photo_download_failure_falls_back(tmp_path):
    pages = [_page("南湖红船.jpg", "CC BY 3.0")]
    assert images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path,
                            opener=_opener(pages, fail_download=True)) is None


def test_get_photo_relevance_scoring(tmp_path):
    # 同为 SA 次选时，标题命中南湖红船的实拍应压过博物馆雕塑照
    pages = [
        _page("Red Boat Zhejiang Provincial Museum Zhijiang.jpg", "CC BY-SA 4.0", desc="浙江省博物馆之江馆区"),
        _page("嘉兴南湖红船2021 (1).jpg", "CC BY-SA 4.0", desc="Site of the Red Boat in South Lake, Jiaxing"),
    ]
    got = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert got is not None and got["title"] == "嘉兴南湖红船2021 (1).jpg"


def test_get_photo_cache_hit(tmp_path):
    pages = [_page("南湖红船.jpg", "CC0", desc="南湖")]
    first = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert first is not None and first["credit_required"] is False  # CC0 无需署名
    meta_files = list(tmp_path.rglob("meta.json"))
    assert len(meta_files) == 1

    def boom(url, timeout):
        raise AssertionError("缓存命中不应再发网络请求")

    # 同属红船主题时固定来源缓存按场景共享，不同主题措辞也直接命中
    second = images.get_photo("boat", topic="基本陈列红船起航", cache_dir=tmp_path, opener=boom)
    assert second["title"] == first["title"] and second["license"] == "CC0"


def test_dawn_pick_is_relevance_first(tmp_path):
    # dawn 场景相关性优先：标题/描述命中更多的 SA 湖景照应压过低相关的 BY 冬季照
    pages = [
        _page("南湖湖心岛的冬天 - panoramio.jpg", "CC BY 3.0", artist="冬"),
        _page("20240120 South Lake in Jiaxing 01.jpg", "CC BY-SA 4.0", artist="晴", desc="South Lake in Jiaxing"),
    ]
    got = images.get_photo("dawn", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert got is not None and got["title"] == "20240120 South Lake in Jiaxing 01.jpg"


def test_get_photo_unknown_scene(tmp_path):
    assert images.get_photo("不存在的场景", cache_dir=tmp_path, opener=_opener([])) is None


def test_topic_keywords_and_queries():
    assert images._topic_keywords("恐龙灭绝的原因")[0] == "恐龙灭绝"
    assert images._topic_keywords("红船精神是怎么来的")[0] == "红船精神"
    assert images._topic_queries("恐龙灭绝的原因")[0] == "恐龙 灭绝"
    assert images.is_hongchuan("红船精神是怎么来的") is True
    assert images.is_hongchuan("恐龙灭绝的原因") is False


def test_non_hongchuan_topic_uses_topic_search_only(tmp_path):
    # 无关主题绝不能走红船固定分类，只能按主题检索
    opener = _opener(
        [],
        category_pages=[_page("南湖红船.jpg", "CC BY 3.0")],
        search_pages=[_page("恐龙化石.jpg", "CC BY 3.0", desc="恐龙灭绝化石标本", artist="化石作者")],
    )
    got = images.get_photo("generic", topic="恐龙灭绝的原因", cache_dir=tmp_path, opener=opener)
    assert got is not None and got["title"] == "恐龙化石.jpg" and got["source_kind"] == "topicsearch"
    assert any("gsrsearch" in u for u in opener.calls)
    assert not any("gcmtitle" in u for u in opener.calls)


def test_hongchuan_falls_back_to_topic_search_when_fixed_empty(tmp_path):
    search_pages = [_page("南湖红船新图.jpg", "CC BY-SA 4.0", desc="南湖红船")]
    opener = _opener([], category_pages=[], search_pages=search_pages)
    got = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=opener)
    assert got is not None and got["title"] == "南湖红船新图.jpg" and got["source_kind"] == "topicsearch"
    # dawn 场景无固定来源，同样走主题搜索
    dawn = images.get_photo("dawn", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path,
                            opener=_opener([], search_pages=search_pages))
    assert dawn is not None and dawn["title"] == "南湖红船新图.jpg"


def test_negative_cache_avoids_repeat_search(tmp_path):
    opener = _opener([])
    assert images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=opener) is None
    calls_after_first = len(opener.calls)
    assert calls_after_first > 0

    def boom(url, timeout):
        raise AssertionError("负缓存命中不应再发网络请求")

    assert images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=boom) is None


def test_api_errors_are_not_negative_cached(tmp_path):
    def raising(url, timeout):
        raise OSError("search too busy")

    assert images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=raising) is None
    # 接口报错不应写负缓存：换一个可用 opener 立刻重试应能取到图
    pages = [_page("南湖红船.jpg", "CC0", desc="南湖")]
    got = images.get_photo("boat", topic=HONGCHUAN_TOPIC, cache_dir=tmp_path, opener=_opener(pages))
    assert got is not None and got["title"] == "南湖红船.jpg"


def test_no_topic_uses_guaranteed_fallback(tmp_path):
    # 无主题时不再直接返回 None：走保底真实照片来源（南湖分类）
    opener = _opener([_page("South Lake in Jiaxing.jpg", "CC BY-SA 4.0", desc="South Lake in Jiaxing")])
    got = images.get_photo("boat", cache_dir=tmp_path, opener=opener)
    assert got is not None and got["source_kind"] == "fallback"
    assert any("gcmtitle" in u for u in opener.calls)


def test_topic_search_fallback_real_photo_when_no_topic_match(tmp_path):
    # 主题搜索无可用图时改用保底湖景真实照片，而不是程序背景（复刻「南北谈判」情形）
    opener = _opener(
        [],
        category_pages=[_page("20240120 South Lake in Jiaxing 01.jpg", "CC BY-SA 4.0",
                              artist="Windmemories", desc="South Lake in Jiaxing")],
        search_pages=[],
    )
    got = images.get_photo("generic", topic="南北谈判", cache_dir=tmp_path, opener=opener)
    assert got is not None and got["source_kind"] == "fallback"
    assert got["title"] == "20240120 South Lake in Jiaxing 01.jpg"


def test_topic_search_relaxed_dimensions(tmp_path):
    # 历史题材照片常只有几百像素宽：主题搜索放宽尺寸门槛后应能选用
    opener = _opener([], search_pages=[_page("恐龙化石.jpg", "CC BY 3.0", w=800, h=450, desc="恐龙化石")])
    got = images.get_photo("generic", topic="恐龙灭绝的原因", cache_dir=tmp_path, opener=opener)
    assert got is not None and got["title"] == "恐龙化石.jpg"
