"""S3 分场景配图取图（Wikimedia Commons，免费许可过滤 + 本地缓存 + 来源台账）。

混合策略：红船相关主题（见 is_hongchuan）优先走固定分类/搜索（结果确定、相关性高）；
其余主题或固定来源无可用图时，用稿件主题词在 Commons 搜索兜底，再不行用南湖分类
阳光湖景作保底真实背景；全部来源都失败（如断网且无缓存）才返回 None 回落程序化背景。
许可策略：优先 CC0/公共领域/CC BY；同一批候选中没有优先许可时才使用 CC BY-SA
（画面署名并在视频目录台账登记）；NC/ND/WTFPL 等一律拒收。
实测：红船实拍在相关分类中几乎全为 CC BY-SA，非 SA 的只有南湖风景类 CC BY 照片，故采此分层。
任一环节（网络/限流/下载/校验）失败都不会抛给调用方，绝不阻塞出片。
"""
import hashlib
import html
import io
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image

from . import config

API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "HongchuanGuide/0.1 (coursework project; local demo)"}
_MAX_BYTES = 10 * 1024 * 1024

_JIAXING_SITE = "Category:Site of the First National Congress of the Communist Party of China (Jiaxing)"
_CONGRESS_SITE = "Category:Site of the First National Congress of the Communist Party of China"
_SOUTH_LAKE = "Category:South Lake (Jiaxing)"

# 每场景有序来源：(类型, 参数)。分类优先，搜索兜底。
# dawn/sunset 用南湖分类的湖景照片作全幅背景（渲染时分别叠暖调/暗紫色调统一气质），
# 同一来源错开取图（sunset 偏移 1），避免与 dawn 用同一张。
SCENE_SOURCES = {
    "boat": [("category", _JIAXING_SITE), ("category", _SOUTH_LAKE)],
    "shikumen": [("category", _CONGRESS_SITE), ("search", "石库门 上海")],
    "dawn": [("category", _SOUTH_LAKE)],
    "sunset": [("category", _SOUTH_LAKE)],
}
# 同一来源有多个可用候选时按场景错开取图（预留，当前各场景偏移均为 0）。
SCENE_PICK_OFFSET = {"sunset": 1}
_SCENE_TOKENS = {
    "boat": ("红船", "南湖", "嘉兴", "red boat", "south lake", "jiaxing"),
    "shikumen": ("石库门", "大会址", "congress", "shikumen", "上海", "shanghai"),
    "dawn": ("南湖", "嘉兴", "south lake", "jiaxing"),
    "sunset": ("南湖", "嘉兴", "south lake", "jiaxing"),
}
_HONGCHUAN_KW = ("红船", "南湖", "嘉兴", "石库门", "一大", "中共一")


def is_hongchuan(topic):
    """稿件主题是否属于红船/一大相关（决定能否使用固定分类来源，也决定程序场景兜底）。"""
    return any(k in (topic or "") for k in _HONGCHUAN_KW)


def license_tier(name):
    """0=优先许可(CC0/公共领域/CC BY)，1=次选(CC BY-SA)，None=拒收(NC/ND/WTFPL/未知)。"""
    n = (name or "").strip()
    if n == "CC0" or n.lower() == "public domain":
        return 0
    if re.fullmatch(r"CC BY [0-9][0-9.]*", n):
        return 0
    if re.fullmatch(r"CC BY-SA [0-9][0-9.]*", n):
        return 1
    return None


def _credit_required(name):
    n = (name or "").strip()
    return bool(re.fullmatch(r"CC BY(-SA)? [0-9][0-9.]*", n))


def _plain(value):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


def _default_opener(url, timeout):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(_MAX_BYTES + 1)


def _pages(opener, params, timeout):
    url = API + "?" + urllib.parse.urlencode(params)
    data = json.loads(opener(url, timeout).decode("utf-8", "replace"))
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(str(data["error"]))
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    return list(pages.values())


def _candidates(pages):
    out = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        em = info.get("extmetadata") or {}
        title = page.get("title") or ""
        artist = re.sub(r"^https?://(www\.)?", "", _plain((em.get("Artist") or {}).get("value"))).rstrip("/")
        out.append({
            "title": title[5:] if title.startswith("File:") else title,
            "page_url": info.get("descriptionurl") or "",
            "thumb_url": info.get("thumburl") or "",
            "width": info.get("width") or 0,
            "height": info.get("height") or 0,
            "mime": info.get("mime") or "",
            "license": ((em.get("LicenseShortName") or {}).get("value") or "").strip(),
            "license_url": ((em.get("LicenseUrl") or {}).get("value") or "").strip(),
            "artist": artist,
            "description": _plain((em.get("ImageDescription") or {}).get("value")),
        })
    return out


def _usable(cands, scene, tokens=None, require_hit=True, score_first=False, min_w=950, min_h=500):
    tokens = _SCENE_TOKENS.get(scene, ()) if tokens is None else tokens
    tiered = []
    for order, c in enumerate(cands):
        tier = license_tier(c["license"])
        if tier is None or c["mime"] not in ("image/jpeg", "image/png"):
            continue
        if c["width"] < min_w or c["height"] < min_h or c["width"] <= c["height"]:
            continue
        if not c["thumb_url"].startswith("https://"):
            continue
        title_low = c["title"].lower()
        desc_low = c["description"].lower()
        hits_title = sum(1 for t in tokens if t.lower() in title_low)
        hits_desc = sum(1 for t in tokens if t.lower() in desc_low)
        if require_hit and tokens and not hits_title and not hits_desc:
            continue
        # 相关性评分：标题命中权重 2、描述命中权重 1（避免博物馆雕塑照压过南湖实拍）
        score = 2 * hits_title + hits_desc
        tiered.append((tier, -score, order, c))
    # 默认许可优先；dawn/sunset 对画面气质敏感，改相关性优先（同分再按许可层级）
    if score_first:
        tiered.sort(key=lambda x: (x[1], x[0], x[2]))
    else:
        tiered.sort(key=lambda x: (x[0], x[1], x[2]))
    return [c for _tier, _neg, _order, c in tiered]


def _topic_keywords(topic):
    """主题去虚词后的紧凑词与其二字片段（片段只用于相关性评分，不作搜索词）。"""
    t = (topic or "").strip()
    for w in ("为什么", "怎么来的", "是如何", "如何", "的原因", "形成", "介绍一下", "讲讲", "说说",
              "的", "是", "了", "吗", "？", "?", "！", "!", "：", ":", "。", "，", ",", "、", "·", "-", "—"):
        t = t.replace(w, "")
    compact = re.sub(r"\s+", "", t)
    keywords = [compact] if compact else []
    if len(compact) >= 3:
        keywords += [compact[i:i + 2] for i in range(len(compact) - 1)]
    seen, out = set(), []
    for k in keywords:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _topic_queries(topic):
    """主题的 Commons 搜索词变体：先用二字切块的空格式（中文搜索更易命中），再用紧凑整词。"""
    compact = _topic_keywords(topic)[0] if _topic_keywords(topic) else ""
    if not compact:
        return []
    queries = []
    if len(compact) >= 4:
        chunks = [compact[i:i + 2] for i in range(0, len(compact) - 1, 2)]
        covered = sum(len(c) for c in chunks)
        if chunks and covered < len(compact):
            chunks[-1] += compact[covered:]
        queries.append(" ".join(chunks))
    queries.append(compact)
    return list(dict.fromkeys(queries))


def _topic_candidates(topic, opener, timeout, deadline):
    keywords = _topic_keywords(topic)
    successes, last_exc = 0, None
    for q in _topic_queries(topic):
        if _deadline_hit(deadline):
            return []
        try:
            cands = _candidates(_pages(opener, {
                "action": "query", "generator": "search", "gsrsearch": q,
                "gsrnamespace": 6, "gsrlimit": 25, "prop": "imageinfo",
                "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1280, "format": "json",
            }, timeout))
        except Exception as e:
            last_exc = e
            continue
        successes += 1
        # 主题搜索靠搜索引擎自身的召回保证相关性，这里只用关键词做评分排序，不做硬性命中要求；
        # 历史题材照片常只有几百像素宽，放宽尺寸门槛（放大到全幅会稍软，但真实照片优先于程序图）
        usable = _usable(cands, "", tokens=keywords, require_hit=False, min_w=640, min_h=360)
        if usable:
            return usable
    if successes == 0 and last_exc is not None:
        raise last_exc  # 全部查询都报错（如搜索繁忙）时向上抛，避免被误写成负缓存
    return []


def _pick(usable, offset, score_first=False):
    if score_first:
        return usable[min(offset, len(usable) - 1)]
    preferred = [c for c in usable if license_tier(c["license"]) == 0]
    return preferred[min(offset, len(preferred) - 1)] if preferred else usable[0]


def _source_pages(kind, value, opener, timeout):
    base = {"action": "query", "prop": "imageinfo",
            "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1280, "format": "json"}
    if kind == "category":
        params = {**base, "generator": "categorymembers", "gcmtitle": value,
                  "gcmnamespace": 6, "gcmlimit": 100}
    else:
        params = {**base, "generator": "search", "gsrsearch": value,
                  "gsrnamespace": 6, "gsrlimit": 25}
    return _candidates(_pages(opener, params, timeout))


def _cache_paths(cache_dir, scene, cache_topic=""):
    digest = hashlib.sha256(f"v6|{scene}|{cache_topic}".encode("utf-8")).hexdigest()[:20]
    folder = Path(cache_dir) / digest
    return folder / "photo.bin", folder / "meta.json"


_NEGATIVE_TTL = 3600  # 取图失败的负缓存有效期（秒）：避免每次生成都重复打搜索接口白等


def _load_cached(cache_dir, scene, cache_topic=""):
    photo_path, meta_path = _cache_paths(cache_dir, scene, cache_topic)
    try:
        if not meta_path.exists():
            return None
        meta = json.loads(meta_path.read_text("utf-8"))
        if meta.get("failed"):
            if time.time() - float(meta.get("ts") or 0) < _NEGATIVE_TTL:
                return {"failed": True, "scene": scene}
            return None
        if not photo_path.exists():
            return None
        if meta.get("scene") != scene or license_tier(meta.get("license")) is None:
            return None
        with Image.open(photo_path) as im:
            im.verify()
        meta["path"] = str(photo_path)
        return meta
    except Exception:
        return None


def _deadline_hit(deadline):
    return deadline is not None and time.monotonic() >= deadline


def get_photo(scene, topic="", cache_dir=None, timeout=10, deadline=None, opener=None):
    """取场景配图（带缓存），失败返回 None。deadline 为单调时钟时刻，命中后不再发网络请求（缓存命中不受限）。

    红船相关主题且场景有固定来源时先走固定来源，缓存按场景共享；其余情况按主题检索，
    缓存按「场景+主题」隔离，避免无关主题误用红船照片或互相串图。"""
    cache_dir = Path(cache_dir) if cache_dir is not None else config.IMAGES_DIR
    fixed_applies = scene in SCENE_SOURCES and is_hongchuan(topic)
    cache_topic = "" if fixed_applies else (topic or "")
    cached = _load_cached(cache_dir, scene, cache_topic)
    if cached is not None:
        return None if cached.get("failed") else cached
    opener = opener or _default_opener
    offset = SCENE_PICK_OFFSET.get(scene, 0)
    specs = list(SCENE_SOURCES.get(scene, [])) if fixed_applies else []
    if topic:
        specs.append(("topicsearch", topic))
    # 保底真实照片：所有来源都无可用图时用南湖分类的阳光湖景照作全幅背景，
    # 保证「背景真实」优先于程序图（仅当南湖分类尚未在来源链中时追加）
    if ("category", _SOUTH_LAKE) not in specs:
        specs.append(("fallback", _SOUTH_LAKE))
    attempted_ok = False
    for kind, value in specs:
        if _deadline_hit(deadline):
            return None
        score_first = scene in ("dawn", "sunset")
        try:
            if kind == "topicsearch":
                usable = _topic_candidates(value, opener, timeout, deadline)
            elif kind == "fallback":
                usable = _usable(_source_pages("category", value, opener, timeout), scene,
                                 tokens=("south lake", "jiaxing", "南湖", "嘉兴"),
                                 require_hit=True, score_first=True)
            else:
                usable = _usable(_source_pages(kind, value, opener, timeout), scene, score_first=score_first)
            attempted_ok = True
        except Exception:
            continue
        if not usable:
            continue
        cand = _pick(usable, 0 if kind == "fallback" else offset,
                     score_first=score_first or kind == "fallback")
        if _deadline_hit(deadline):
            return None
        try:
            data = opener(cand["thumb_url"], timeout)
            if not data or len(data) > _MAX_BYTES:
                continue
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                if im.width < 100 or im.height < 100:
                    continue
        except Exception:
            continue
        meta = {
            "scene": scene, "title": cand["title"], "artist": cand["artist"],
            "license": cand["license"], "license_url": cand["license_url"],
            "page_url": cand["page_url"], "credit_required": _credit_required(cand["license"]),
            "source": value, "source_kind": kind,
        }
        try:
            photo_path, meta_path = _cache_paths(cache_dir, scene, cache_topic)
            photo_path.parent.mkdir(parents=True, exist_ok=True)
            photo_path.write_bytes(data)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
        except Exception:
            return {**meta, "path": None}
        return {**meta, "path": str(photo_path)}
    # 全部来源都试过仍无可用图：写一小时负缓存，下次直接回落程序背景。
    # 若各来源都是请求报错（限流/繁忙/超时）则不写负缓存，避免瞬时错误被锁一小时。
    if attempted_ok:
        try:
            _photo_path, meta_path = _cache_paths(cache_dir, scene, cache_topic)
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps({"scene": scene, "failed": True, "ts": time.time()}), "utf-8")
        except Exception:
            pass
    return None
