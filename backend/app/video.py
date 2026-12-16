"""S3 视频合成：真实照片全幅背景（按句切换）+ 程序绘制的二维讲解员（按音量开合嘴）+ 字幕 + “AI 生成”水印，
逐句 edge-tts 配音，拼成整段音频后按帧率算音量包络，帧数据用管道喂给 ffmpeg 合成 1280×720 MP4，并出一张封面。

背景优先真实照片全幅图（images.get_photo 按场景取图，合成顺序见 _render_base）；
无可用照片才回落程序绘制场景；ffmpeg 用 imageio-ffmpeg 自带静态可执行文件。
"""
import json
import math
import re
import subprocess
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import images, tts

# 画面规格常量：1280x720、25fps；字幕中心/最大宽与讲解员头部/嘴部坐标都以此为基准。
W, H, FPS = 1280, 720, 25
TRANSITION_FRAMES = 10  # 场景切换淡化帧数（25fps 下约 0.4 秒）
SUB_CX, SUB_MAX_W = 480, 720
HEAD_CX, HEAD_CY, HEAD_R = 1010, 330, 82
MOUTH_CX, MOUTH_CY = HEAD_CX, HEAD_CY + 44

# 系统字体候选：优先微软雅黑逐个尝试到首个可用，找不到回落 Pillow 默认字体（中文易缺字形，故候选尽量覆盖）；
# _scratch 是不落盘的测量画布，只供 _wrap 量文字宽度做换行，本身不出现在画面中。
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]
_scratch = ImageDraw.Draw(Image.new("RGB", (8, 8)))
_CODEC = None


# 视频合成专属异常：空句子/空音频/ffmpeg 失败等统一由此向 service 层报错并落库展示。
class VideoError(Exception):
    pass


# 按字号缓存字体对象：字体文件只读一次，逐帧画字时直接复用。
@lru_cache(maxsize=None)
def _load_font(size):
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:  # noqa: BLE001
                pass
    try:
        return ImageFont.load_default(size)
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


# ffmpeg 与编码器：复用 tts 模块里 imageio-ffmpeg 的静态可执行文件（本机无系统 ffmpeg）；
# _codec 探测一次 libx264 是否可用并缓存，没有则回落 mpeg4，保证合成不中断。
def _ffmpeg():
    return tts.ffmpeg_exe()


def _codec():
    global _CODEC
    if _CODEC:
        return _CODEC
    try:
        out = subprocess.run([_ffmpeg(), "-hide_banner", "-encoders"],
                             capture_output=True, text=True).stdout
        _CODEC = "libx264" if "libx264" in out else "mpeg4"
    except Exception:  # noqa: BLE001
        _CODEC = "mpeg4"
    return _CODEC


# 口型包络（已有 docstring）：补充一句——静音段 RMS≈0 时自动闭嘴，开度随每帧音量起伏。
def envelope(pcm, sr, fps=FPS):
    """按视频帧率把 PCM 切成窗口，算每帧 RMS 音量并归一化到 0..1，用于开合嘴。"""
    win = max(1, int(round(sr / fps)))
    n = len(pcm) // win
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    frames = pcm[: n * win].reshape(n, win).astype(np.float64)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    peak = float(rms.max())
    if peak < 1e-5:
        return np.zeros(n, dtype=np.float32)
    return (rms / peak).astype(np.float32)


# 按像素宽逐字换行并截断到 max_lines 行。注意字幕已改 cue 分段（每段至多约两行），本函数截断只剩封面标题等兜底场景生效。
def _wrap(text, font, max_w, max_lines=3):
    if not text:
        return []
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        if _scratch.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines[:max_lines]


CUE_MAX_CHARS = 24  # 每段字幕最多字数（40px 字号约两行），长句按句内时间轴拆成多段显示，不截断


# 长句字幕拆分（不截断的关键）：先按标点切子句再贪心合并到每段≤24字，无标点长子句硬切，标点单独成段也不丢，拼接与原文完全一致。
def _subtitle_chunks(text):
    """按标点把长句切成 <=CUE_MAX_CHARS 的字幕段，保证拼接后与原文完全一致（标点单独成段也不丢字）。"""
    if not text:
        return []
    segments = re.findall(r"[^，。；！？、]+[，。；！？、]?|[，。；！？、]", text)
    chunks, cur = [], ""
    for seg in segments:
        if len(seg) > CUE_MAX_CHARS:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.extend(seg[i:i + CUE_MAX_CHARS] for i in range(0, len(seg), CUE_MAX_CHARS))
        elif cur and len(cur) + len(seg) > CUE_MAX_CHARS:
            chunks.append(cur)
            cur = seg
        else:
            cur += seg
    if cur:
        chunks.append(cur)
    return chunks


# 把一句的帧区间按各段字符占比拆成连续时间窗：字幕段轮换显示、每段时长与它要念的字数成比例，整句首尾相接不重叠。
def _subtitle_cues(text, start_frame, end_frame, scene):
    """把一句的帧区间按字幕段字符比例拆开，返回 (起帧, 止帧, 段文本, 场景) 列表，覆盖整个区间且不重叠。"""
    chunks = _subtitle_chunks(text)
    if not chunks:
        return []
    total = sum(len(c) for c in chunks) or 1
    cues, pos, cum = [], start_frame, 0
    for i, chunk in enumerate(chunks):
        cum += len(chunk)
        if i == len(chunks) - 1:
            boundary = end_frame
        else:
            boundary = start_frame + round((end_frame - start_frame) * cum / total)
            boundary = min(end_frame, max(pos + 1, boundary))
        cues.append((pos, boundary, chunk, scene))
        pos = boundary
    return cues


# 程序红船（仅照片不可用时作回落底图的一部分）：船体/舱/顶/桅/旗色块；调色参数让黄昏与朝阳场景复用同一条船只换配色。
def _draw_boat(d, cx, cy, hull=(122, 43, 35), trim=(154, 62, 46), cabin=(206, 178, 128),
               roof=(122, 43, 35), flag=(206, 44, 36), mast=(92, 62, 42)):
    d.polygon([(cx - 120, cy), (cx + 120, cy), (cx + 88, cy + 46), (cx - 88, cy + 46)], fill=hull)
    d.rectangle([cx - 120, cy - 7, cx + 120, cy], fill=trim)
    d.rectangle([cx - 50, cy - 52, cx + 40, cy - 7], fill=cabin)
    d.polygon([(cx - 62, cy - 52), (cx + 52, cy - 52), (cx + 30, cy - 74), (cx - 40, cy - 74)], fill=roof)
    d.line([(cx + 72, cy - 7), (cx + 72, cy - 124)], fill=mast, width=4)
    d.polygon([(cx + 72, cy - 124), (cx + 124, cy - 106), (cx + 72, cy - 88)], fill=flag)


# 程序场景零件组（渐变/太阳/云/鸟/涟漪/波浪）：纯几何绘制，讲解时可跳读；重点在后面的照片优先合成顺序，不在单个图形怎么画。
def _gradient(d, y0, y1, top, bottom):
    span = max(1, y1 - y0 - 1)
    for y in range(y0, y1):
        t = (y - y0) / span
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))


def _sun(d, cx, cy, r, core=(244, 197, 86), glow=(249, 222, 150)):
    d.ellipse([cx - r * 1.45, cy - r * 1.45, cx + r * 1.45, cy + r * 1.45], fill=glow)
    d.ellipse([cx - r * 1.18, cy - r * 1.18, cx + r * 1.18, cy + r * 1.18], fill=core)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=core)


def _clouds(d, spots, fill):
    for cx, cy, w, h in spots:
        d.ellipse([cx - w, cy - h, cx + w, cy + h], fill=fill)
        d.ellipse([cx - w * 0.55, cy - h * 1.5, cx + w * 0.45, cy + h * 0.6], fill=fill)
        d.ellipse([cx + w * 0.35, cy - h * 1.2, cx + w * 0.95, cy + h * 0.5], fill=fill)


def _birds(d, spots, color=(70, 60, 55)):
    for cx, cy, s in spots:
        d.line([(cx - s, cy - s // 3), (cx, cy + s // 3), (cx + s, cy - s // 3)], fill=color, width=3)


def _ripples(d, y0, y1, colors, phase=0):
    span = max(1, y1 - y0)
    for i in range(28):
        y = y0 + (i * 53 + phase * 29) % span
        x = (i * 137 + phase * 71) % (W - 180)
        length = 30 + (i * 29) % 70
        d.line([(x, y), (x + length, y)], fill=colors[i % len(colors)], width=3)


def _wave_band(d, y_base, amp, color):
    pts = [(x, y_base + int(amp * math.sin(x / 90.0))) for x in range(0, W + 40, 40)]
    d.polygon(pts + [(W, H), (0, H)], fill=color)


# 程序场景·红船日常：暖色天空、远山树丛、湖面倒影与红船（无照片时的回落底图）。
def _draw_bg_boat(d):
    horizon = 432
    _gradient(d, 0, horizon, (246, 214, 164), (249, 238, 212))
    _sun(d, 268, 150, 62)
    _clouds(d, [(520, 120, 130, 26), (820, 84, 100, 20), (150, 250, 90, 18)], (252, 240, 214))
    _birds(d, [(520, 120, 14), (590, 95, 11), (470, 160, 10)])
    d.polygon([(0, horizon), (190, horizon - 72), (380, horizon)], fill=(126, 152, 122))
    d.polygon([(320, horizon), (540, horizon - 94), (780, horizon)], fill=(104, 134, 106))
    for i, x in enumerate(range(20, W - 120, 95)):
        r = 26 + (i % 3) * 8
        d.ellipse([x - r, horizon - r - 6, x + r, horizon + 6], fill=(96, 128, 92))
    _gradient(d, horizon, H, (78, 128, 156), (38, 78, 102))
    d.polygon([(300, 596), (540, 596), (498, 634), (342, 634)], fill=(66, 96, 108))
    _ripples(d, horizon + 18, H - 24, [(120, 170, 196), (92, 146, 176)], phase=1)
    _draw_boat(d, 420, 548)


# 程序场景·黄昏：橙红渐变、低日、剪影山体、湖面日光反射列与暗色红船。
def _draw_bg_sunset(d):
    horizon = 470
    _gradient(d, 0, horizon, (140, 62, 78), (245, 168, 92))
    _sun(d, 330, 352, 72, core=(250, 178, 78), glow=(242, 142, 82))
    _clouds(d, [(560, 110, 150, 24), (180, 190, 110, 20)], (112, 58, 80))
    _birds(d, [(520, 150, 13), (600, 120, 10)], color=(46, 32, 48))
    d.polygon([(0, horizon), (240, horizon - 80), (470, horizon)], fill=(84, 52, 76))
    d.polygon([(380, horizon), (640, horizon - 104), (900, horizon)], fill=(58, 40, 66))
    _gradient(d, horizon, H, (122, 72, 84), (36, 34, 66))
    for i in range(16):
        y = horizon + 16 + i * 14
        w = max(24, 150 - i * 7 - (i % 3) * 18)
        cx = 330 + ((i * 37) % 41) - 20
        d.line([(cx - w, y), (cx + w, y)], fill=(232, 140, 70), width=4)
    _ripples(d, horizon + 20, H - 20, [(150, 96, 106), (96, 72, 104)], phase=2)
    _draw_boat(d, 700, 558, hull=(38, 30, 44), trim=(54, 38, 54), cabin=(96, 60, 68),
               roof=(38, 30, 44), flag=(178, 36, 36), mast=(30, 24, 34))


# 程序场景·石库门：一排灰砖民居（黑瓦顶/白山墙/格窗/红灯笼）加中央红旗与石板路。
def _draw_bg_shikumen(d):
    _gradient(d, 0, 430, (238, 230, 205), (246, 238, 218))
    _sun(d, 170, 105, 42, core=(248, 214, 128), glow=(250, 230, 178))
    _birds(d, [(430, 100, 12), (500, 130, 10)])
    base_y = 560
    specs = [(0, 210, 300, (150, 138, 124)), (205, 180, 340, (138, 126, 114)),
             (390, 220, 282, (156, 144, 128)), (615, 190, 332, (142, 130, 118)),
             (810, 215, 296, (152, 140, 126)), (1030, 250, 322, (146, 134, 120))]
    for x, w, h, tone in specs:
        top = base_y - h
        d.rectangle([x, top + 28, x + w, base_y], fill=tone)
        d.polygon([(x - 10, top + 30), (x + w + 10, top + 30), (x + w - 24, top), (x + 24, top)], fill=(62, 54, 50))
        d.polygon([(x + w // 2 - 30, top + 64), (x + w // 2 + 30, top + 64), (x + w // 2, top + 30)], fill=(240, 234, 220))
        d.rectangle([x + w // 2 - 22, base_y - 68, x + w // 2 + 22, base_y], fill=(56, 44, 38))
        for wx in (x + 26, x + w - 62):
            d.rectangle([wx, top + 86, wx + 36, top + 130], fill=(74, 62, 56))
            d.line([(wx + 18, top + 86), (wx + 18, top + 130)], fill=(240, 234, 220), width=3)
            d.line([(wx, top + 108), (wx + 36, top + 108)], fill=(240, 234, 220), width=3)
        for lx in (x + 18, x + w - 34):
            d.line([(lx + 8, top + 32), (lx + 8, top + 52)], fill=(90, 40, 36), width=3)
            d.ellipse([lx, top + 52, lx + 16, top + 76], fill=(196, 44, 36))
    d.line([(640, base_y), (640, 300)], fill=(92, 62, 42), width=6)
    d.polygon([(640, 300), (738, 320), (640, 342)], fill=(206, 44, 36))
    d.polygon([(0, base_y), (W, base_y), (W, H), (0, H)], fill=(176, 158, 132))
    for y in (596, 638, 684):
        d.line([(0, y), (W, y)], fill=(150, 132, 108), width=4)
    for x in (180, 460, 820, 1080):
        d.line([(x, base_y), (x - 36, H)], fill=(150, 132, 108), width=4)


# 程序场景·朝阳精神：放射光芒的大日半圆、层叠波浪与远处红船。
def _draw_bg_dawn(d):
    horizon = 430
    sun_cx, sun_cy = 360, horizon
    _gradient(d, 0, horizon, (250, 226, 180), (255, 176, 102))
    for a0 in range(-170, -10, 20):
        a1 = math.radians(a0 + 9)
        a2 = math.radians(a0 + 18)
        p1 = (sun_cx + int(560 * math.cos(a1)), sun_cy + int(560 * math.sin(a1)))
        p2 = (sun_cx + int(560 * math.cos(a2)), sun_cy + int(560 * math.sin(a2)))
        d.polygon([(sun_cx, sun_cy), p1, p2], fill=(252, 196, 116))
    _sun(d, sun_cx, sun_cy, 112, core=(250, 140, 60), glow=(250, 176, 92))
    _birds(d, [(560, 120, 13), (640, 90, 10), (500, 170, 10)])
    d.polygon([(0, horizon), (170, horizon - 44), (340, horizon)], fill=(150, 92, 82))
    d.polygon([(520, horizon), (700, horizon - 56), (880, horizon)], fill=(138, 84, 80))
    _gradient(d, horizon, H, (62, 120, 150), (30, 70, 110))
    _draw_boat(d, 178, 484, hull=(92, 32, 30), trim=(120, 44, 36), cabin=(214, 170, 120),
               roof=(92, 32, 30), flag=(206, 44, 36), mast=(80, 50, 38))
    _wave_band(d, 522, 8, (44, 96, 130))
    _wave_band(d, 584, 11, (36, 84, 118))
    _wave_band(d, 650, 13, (28, 68, 100))


# 程序场景·中性山湖（已有 docstring）：无船无旗，供红船主题之外的稿件回落使用。
def _draw_bg_generic(d):
    """中性山湖背景：供红船主题之外的稿件使用，避免无关主题误用红船/石库门场景。"""
    horizon = 440
    _gradient(d, 0, horizon, (206, 226, 238), (240, 244, 238))
    _sun(d, 260, 140, 44, core=(250, 222, 152), glow=(246, 236, 196))
    _clouds(d, [(540, 105, 120, 22), (840, 160, 90, 18)], (246, 248, 246))
    _birds(d, [(520, 130, 12), (600, 100, 10)])
    d.polygon([(0, horizon), (230, horizon - 86), (470, horizon)], fill=(122, 152, 140))
    d.polygon([(380, horizon), (660, horizon - 110), (920, horizon)], fill=(102, 138, 126))
    for i, x in enumerate(range(20, W - 120, 95)):
        r = 24 + (i % 3) * 7
        d.ellipse([x - r, horizon - r - 6, x + r, horizon + 6], fill=(106, 140, 110))
    _gradient(d, horizon, H, (92, 134, 152), (52, 92, 116))
    _ripples(d, horizon + 18, H - 24, [(150, 184, 198), (120, 160, 178)], phase=3)


# 场景名→绘图函数分发表：_draw_background 只查此表，未知场景名回落 boat。
SCENES = {
    "boat": _draw_bg_boat,
    "sunset": _draw_bg_sunset,
    "shikumen": _draw_bg_shikumen,
    "dawn": _draw_bg_dawn,
    "generic": _draw_bg_generic,
}

# 按句选景的三个关键词组：会议类→石库门、精神类→朝阳、红船/南湖类→红船日常（结尾类型另走黄昏）。
_MEETING_KW = ("会议", "转移", "石库门", "兴业路", "法租界", "秘密", "一大")
_SPIRIT_KW = ("精神内涵", "开天辟地", "敢为人先", "百折不挠", "首创", "奋斗", "奉献",
              "立党为公", "忠诚为民", "初心", "坚定理想")
_BOAT_KW = ("南湖", "红船", "嘉兴", "湖面", "小船", "起航", "渡口")


# 选景决策（已有 docstring）：优先级从高到低为句子关键词（会议→精神内涵→结尾→红船），无命中再看主题兜底，非红船主题用 generic。
def scene_for(topic, text, stype=""):
    """按句选景：会议类→石库门、精神内涵类→朝阳、结尾→黄昏、红船/南湖→红船日常；
    无关键词时按主题兜底：红船相关主题走会议→石库门/精神→朝阳/其余→红船日常，
    非红船主题则用中性山湖场景（generic），避免无关主题误用红船场景与照片。"""
    t = text or ""
    if any(k in t for k in _MEETING_KW):
        return "shikumen"
    if any(k in t for k in _SPIRIT_KW):
        return "dawn"
    if stype == "结尾":
        return "sunset"
    if any(k in t for k in _BOAT_KW):
        return "boat"
    top = topic or ""
    if not images.is_hongchuan(top):
        return "generic"
    if any(k in top for k in _MEETING_KW):
        return "shikumen"
    if "精神" in top:
        return "dawn"
    return "boat"


# 背景分发兜底：未知场景回落 boat，保证 _render_base 不因场景名报错。
def _draw_background(d, scene="boat"):
    SCENES.get(scene, SCENES["boat"])(d)


# 二维播报员身体：这是唯一保留的程序绘图元素，叠加在真实照片背景之上；头部/嘴部坐标由文件头常量锁定，嘴纵坐标=头中心+44。
def _draw_narrator_body(d):
    cx, cy, r = HEAD_CX, HEAD_CY, HEAD_R
    d.polygon([(cx - 132, H), (cx - 96, cy + r + 8), (cx + 96, cy + r + 8), (cx + 132, H)], fill=(143, 24, 24))
    d.polygon([(cx - 42, cy + r - 8), (cx + 42, cy + r - 8), (cx, cy + r + 48)], fill=(247, 239, 223))
    d.rectangle([cx - 24, cy + r - 22, cx + 24, cy + r + 10], fill=(238, 196, 160))
    d.ellipse([cx - r - 6, cy - 8, cx - r + 12, cy + 18], fill=(244, 208, 176))
    d.ellipse([cx + r - 12, cy - 8, cx + r + 6, cy + 18], fill=(244, 208, 176))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(244, 208, 176))
    d.pieslice([cx - r, cy - r, cx + r, cy + r], 180, 360, fill=(58, 42, 34))
    for ex in (cx - 30, cx + 30):
        d.ellipse([ex - 8, cy - 12, ex + 8, cy + 4], fill=(40, 30, 26))
        d.line([(ex - 13, cy - 26), (ex + 13, cy - 24)], fill=(58, 42, 34), width=4)


# 右上角「AI 生成」水印深色小牌，位置避开左上角的图片署名条。
def _draw_watermark(d):
    f = _load_font(26)
    txt = "AI 生成"
    w = int(d.textlength(txt, font=f))
    x1, y0 = W - 24, 20
    x0, y1 = x1 - w - 24, y0 + 42
    d.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=(30, 24, 22))
    d.text((x0 + 12, y0 + 7), txt, font=f, fill=(250, 240, 225))


# 嘴型：开度越大椭圆越高，超过阈值补一层内唇色，静音时只剩一条细缝。
def _draw_mouth(d, openness):
    o = max(0.0, min(1.0, openness))
    hw, hh = 28, 3 + o * 24
    d.ellipse([MOUTH_CX - hw, MOUTH_CY - hh, MOUTH_CX + hw, MOUTH_CY + hh], fill=(120, 44, 44))
    if o > 0.35:
        d.ellipse([MOUTH_CX - hw * 0.5, MOUTH_CY, MOUTH_CX + hw * 0.5, MOUTH_CY + hh * 0.7], fill=(172, 78, 78))


# 字幕条：深色圆角底框底边固定、向上生长，所以行数变化时底边不跳动（cue 分段保证每段至多约两行）。
def _draw_subtitle(d, lines, font):
    if not lines:
        return
    line_h = getattr(font, "size", 40) + 14
    box_w = min(int(max(d.textlength(t, font=font) for t in lines)) + 48, SUB_MAX_W + 48)
    box_h = len(lines) * line_h + 22
    x0, x1 = SUB_CX - box_w // 2, SUB_CX + box_w // 2
    y1 = H - 34
    y0 = y1 - box_h
    d.rounded_rectangle([x0, y0, x1, y1], radius=14, fill=(28, 22, 20))
    ty = y0 + 11
    for t in lines:
        tw = d.textlength(t, font=font)
        d.text((SUB_CX - tw / 2, ty), t, font=font, fill=(255, 248, 238))
        ty += line_h


# 照片读取（已有 docstring）：支持缓存文件路径与测试用内存图片两种来源，失败返回 None 由上层回落。
def _load_photo_rgb(photo):
    """把 photo（images.get_photo() 字典，含 path/meta；或测试用的 {"image": PIL 图}）读成 RGB 图。
    透明图先垫浅色衬底，避免透明区转成黑底。不可用时返回 None。"""
    if not photo:
        return None
    src = photo.get("image")
    if src is None:
        path = photo.get("path")
        if not path:
            return None
        with Image.open(path) as im:
            src = im.copy()
    if src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info):
        rgba = src.convert("RGBA")
        matte = Image.new("RGB", rgba.size, (246, 248, 246))
        matte.paste(rgba, mask=rgba.split()[3])
        return matte
    return src.convert("RGB")


# 真实照片全幅背景的场景调色：(混合色, 混合比)。其余场景统一轻压暗 8%。
_PHOTO_TINT = {
    "dawn": ((255, 170, 90), 0.12),
    "sunset": ((55, 35, 80), 0.20),
}


# 真实照片全幅背景：居中裁切到 16:9、缩放满屏、按场景轻调色；需署名许可时在左上角加深色署名条；不可用返回 False 回落程序图。
def _apply_photo_background(img, photo, scene="boat"):
    """把真实照片居中裁切为 1280x720 全幅背景并按场景轻调色；需要署名时在左上角加深色署名条。
    成功返回 True；照片不可用返回 False（调用方回落到程序化背景）。"""
    try:
        src = _load_photo_rgb(photo)
        if src is None:
            return False
        sw, sh = src.size
        if sw / sh > W / H:
            new_w = int(sh * W / H)
            box = ((sw - new_w) // 2, 0, (sw + new_w) // 2, sh)
        else:
            new_h = int(sw * H / W)
            box = (0, (sh - new_h) // 2, sw, (sh + new_h) // 2)
        resized = src.crop(box).resize((W, H), Image.LANCZOS)
        color, alpha = _PHOTO_TINT.get(scene, ((0, 0, 0), 0.08))
        resized = Image.blend(resized, Image.new("RGB", (W, H), color), alpha)
    except Exception:
        return False
    img.paste(resized, (0, 0))
    if photo.get("credit_required"):
        d = ImageDraw.Draw(img)
        font = _load_font(20)
        text = f"图：{photo.get('artist') or photo.get('title') or 'Wikimedia Commons'} · {photo.get('license') or ''} · Wikimedia Commons"
        while text and d.textlength(text, font=font) > W - 140:
            text = text[:-1]
        strip_w = min(W, int(d.textlength(text, font=font)) + 32)
        d.rectangle([0, 0, strip_w, 38], fill=(25, 20, 18))
        d.text((16, 8), text, font=font, fill=(250, 240, 225))
    return True


# 底图合成顺序（讲解重点）：照片优先铺满 → 播报员身体 → 水印；封面调用不传 photo，故封面仍是纯程序底图以保标题可读。
def _render_base(scene="boat", photo=None):
    """底图：优先真实照片全幅背景（播报员仍为程序绘制，叠加在照片上）；无可用照片才回落程序场景。
    封面调用时不传 photo，仍用纯程序场景以保证标题文字可读。"""
    img = Image.new("RGB", (W, H), (255, 255, 255))
    if not _apply_photo_background(img, photo, scene):
        _draw_background(ImageDraw.Draw(img), scene)
    d = ImageDraw.Draw(img)
    _draw_narrator_body(d)
    _draw_watermark(d)
    return img


# 淡化进度：返回 (已播帧+1)/(总帧+1) 的混合系数，过渡结束返回 None 表示已完全切到新场景。
def _transition_alpha(frame, start, frames=TRANSITION_FRAMES):
    """淡化进行中的混合系数：第 1 帧起从旧场景向新场景渐变，frames 帧后返回 None（已切完）。"""
    if start is None:
        return None
    i = frame - start
    if i < 0 or i >= frames:
        return None
    return (i + 1) / (frames + 1)


# 帧定位：返回当前帧所属字幕段的文本与场景；无段命中（片头/空隙/片尾）返回主题默认场景。
def _seg_at(seg_frames, frame, default_scene="boat"):
    """返回 frame 所在句子段的 (文本, 场景)；无句段（片头/句间空隙/片尾）返回 ("", default_scene)。"""
    for sf, ef, text, scene in seg_frames:
        if sf <= frame < ef:
            return text, scene
    return "", default_scene


# 单帧合成：先拷一份底图（底图本身不可改）→ 画嘴 → 画字幕；淡化混合在调用方先于本函数完成，所以字幕与嘴不被晕糊。
def render_frame(base, openness, sub_lines, sub_font):
    img = base.copy()
    d = ImageDraw.Draw(img)
    _draw_mouth(d, openness)
    _draw_subtitle(d, sub_lines, sub_font)
    return img


# 封面：故意不传照片，用程序场景作底，标题压在纯色渐变上保证可读；底部固定「AI 生成 · 以资料为准」声明。
def render_cover(topic, audience="", duration=""):
    img = _render_base(scene_for(topic or "", ""))
    d = ImageDraw.Draw(img)
    d.text((60, 58), "红船数字人讲解工坊", font=_load_font(40), fill=(143, 24, 24))
    tf = _load_font(56)
    y = 210
    for t in _wrap(topic or "讲解主题", tf, 760):
        d.text((60, y), t, font=tf, fill=(40, 30, 26))
        y += 74
    meta = " · ".join(x for x in (audience, duration) if x) or "AI 生成讲解"
    d.text((60, y + 16), meta, font=_load_font(30), fill=(92, 76, 68))
    d.text((60, H - 92), "本视频由 AI 生成 · 讲解内容以资料为准", font=_load_font(28), fill=(122, 104, 94))
    return img


# 成片主流程（视频部分高潮段，沿五个阶段讲）：逐句配音建时间轴 → 拼音频算包络 → 字幕 cue 与选景 → 预渲染底图 → 逐帧淡化合成喂 ffmpeg → 封面与台账收尾。
def build_video(project, out_dir, progress_cb=None):
    """逐句配音 → 拼整段音频 → 按帧算音量包络 → 逐帧渲染喂 ffmpeg → 出 MP4 和封面。"""
    cb = progress_cb or (lambda m: None)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sr = tts.SAMPLE_RATE
    sentences = project["sentences"]
    if not sentences:
        raise VideoError("没有可合成的句子")

# 阶段1 逐句配音：片头静音0.4s、句间0.35s、片尾0.8s；cursor 同步累计每句在整段音频中的样本起止(segs)，后面字幕/场景帧时间轴全由它换算。
    lead = np.zeros(int(0.4 * sr), np.float32)
    gap = np.zeros(int(0.35 * sr), np.float32)
    tail = np.zeros(int(0.8 * sr), np.float32)
    chunks, segs, cursor = [lead], [], len(lead)
    n = len(sentences)
    for i, s in enumerate(sentences):
        cb(f"配音 {i + 1}/{n}")
        mp3 = out_dir / f"s{i}.mp3"
        tts.synth(s["text"], mp3)
        pcm, _ = tts.decode_pcm(mp3, sr)
        if len(pcm) == 0:
            pcm = np.zeros(int(0.2 * sr), np.float32)
        start = cursor
        chunks.append(pcm)
        cursor += len(pcm)
        segs.append((start, cursor, s["text"]))
        if i != n - 1:
            chunks.append(gap)
            cursor += len(gap)
    chunks.append(tail)
    master = np.concatenate(chunks).astype(np.float32)

# 阶段2 整段音频与口型包络：总帧数由包络长度决定，逐帧渲染严格按此时长走，音画同步由此保证。
    wav = tts.write_wav(master, out_dir / "audio.wav", sr)
    env = envelope(master, sr, FPS)
    total = len(env)
    if total == 0:
        raise VideoError("音频为空，无法合成")
    topic = project.get("topic", "")
# 阶段3 时间轴映射：每句样本区间换算为帧区间，再拆字幕 cue 并选景，得到逐帧可查的 seg_frames。
    seg_frames = []
    for (a, b, t), s in zip(segs, sentences):
        seg_frames.extend(_subtitle_cues(t, int(a * FPS / sr), int(b * FPS / sr),
                                         scene_for(topic, t, s.get("type", ""))))
    default_scene = scene_for(topic, "")

# 阶段3.5 按需场景预渲染底图：先取真实照片（含主题检索与保底湖景），全部失败才用程序场景；取图共用 90 秒预算，失败只回落不阻塞，实际用图记入 photos_used 台账。
    needed = []
    for sc in [default_scene] + [seg[3] for seg in seg_frames]:
        if sc not in needed:
            needed.append(sc)
    bases, photos_used = {}, {}
    photo_deadline = time.monotonic() + 90
    for sc in needed:
        photo = None
        try:
            photo = images.get_photo(sc, topic=topic, deadline=photo_deadline)
        except Exception:
            photo = None
        used = bool(photo and (photo.get("image") is not None
                                or (photo.get("path") and Path(photo["path"]).exists())))
        bases[sc] = _render_base(sc, photo=photo if used else None)
        if used:
            photos_used[sc] = {k: photo.get(k) for k in
                               ("scene", "title", "artist", "license", "license_url", "page_url", "credit_required")}
            cb(f"配图：{sc} 网络照片《{str(photo.get('title') or '')[:36]}》")
        else:
            cb(f"配图：{sc} 程序化背景")
    sub_font = _load_font(40)
    cache = {}
    codec = _codec()
    vargs = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
             if codec == "libx264" else ["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p"])
    mp4 = out_dir / "video.mp4"
    log = out_dir / "ffmpeg.log"
    cmd = [_ffmpeg(), "-v", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", str(wav), *vargs,
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-shortest", str(mp4)]

# 阶段4 逐帧合成管线：ffmpeg 同时吃 stdin 的原始 RGB 帧与 wav 音频编码为 h264+aac；循环内先定当前场景、需要时开启淡化，再在混合底图上叠嘴型与字幕后写帧。
    cb(f"渲染合成 {total} 帧（{codec}）")
    with open(log, "wb") as logf:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=logf)
        try:
            cur_scene = default_scene
            trans_from_base = trans_to_scene = trans_start = None
            for f in range(total):
                text, scene = _seg_at(seg_frames, f, default_scene)
                desired = scene if text else cur_scene  # 无字幕帧保持上一场景，避免空隙期来回淡化
                if desired != cur_scene:
                    prev_alpha = _transition_alpha(f, trans_start)
                    if prev_alpha is not None and trans_from_base is not None:
                        trans_from_base = Image.blend(trans_from_base, bases[trans_to_scene], prev_alpha)
                    else:
                        trans_from_base = bases[cur_scene]
                    trans_to_scene, trans_start, cur_scene = desired, f, desired
                if text not in cache:
                    cache[text] = _wrap(text, sub_font, SUB_MAX_W)
                alpha = _transition_alpha(f, trans_start)
                if alpha is not None and trans_from_base is not None:
                    blended = Image.blend(trans_from_base, bases[trans_to_scene], alpha)
                    img = render_frame(blended, float(env[f]), cache[text], sub_font)
                else:
                    img = render_frame(bases[cur_scene], float(env[f]), cache[text], sub_font)
                proc.stdin.write(img.tobytes())
                if f % 50 == 0:
                    cb(f"渲染合成 {f}/{total} 帧")
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            proc.wait()
    if proc.returncode != 0 or not mp4.exists():
        raise VideoError("视频合成失败：" + log.read_text("utf-8", "ignore")[:280])

# 阶段5 收尾：写封面，并把实际用到的每张照片元数据落成 image_sources.json 台账（署名可追溯），最后返回产物路径与总时长。
    cover = out_dir / "cover.jpg"
    render_cover(project.get("topic", ""), project.get("audience", ""),
                 project.get("duration", "")).save(cover, "JPEG", quality=90)
    sources = [photos_used[sc] for sc in needed if sc in photos_used]
    if sources:
        (out_dir / "image_sources.json").write_text(
            json.dumps(sources, ensure_ascii=False, indent=2), "utf-8")
    cb("完成")
    return {"mp4": mp4, "cover": cover, "frames": total, "seconds": round(total / FPS, 1), "images": sources}
