import numpy as np

from app import service, video


def _proj(sentences):
    return {"topic": "红船", "audience": "青少年", "duration": "约 1 分钟", "sentences": sentences}


def test_blocks_unreleased_fail():
    p = _proj([{"idx": 0, "status": "通过"}, {"idx": 1, "status": "未通过", "released": 0}])
    try:
        service.assert_can_generate(p)
        assert False, "未通过且未放行应被阻止"
    except service.VideoBlocked:
        pass


def test_blocks_unchecked():
    try:
        service.assert_can_generate(_proj([{"idx": 0, "status": "未核查"}]))
        assert False, "未核查应被阻止"
    except service.VideoBlocked:
        pass


def test_allows_released_fail():
    p = _proj([{"idx": 0, "status": "通过"}, {"idx": 1, "status": "未通过", "released": 1}])
    service.assert_can_generate(p)


def test_allows_all_passed():
    p = _proj([{"idx": 0, "status": "通过"}, {"idx": 1, "status": "重写后通过"}])
    service.assert_can_generate(p)


def test_blocks_empty():
    try:
        service.assert_can_generate(_proj([]))
        assert False, "空稿件应被阻止"
    except service.VideoBlocked:
        pass


def test_envelope_length_and_range():
    sr, fps = 24000, 25
    pcm = np.zeros(int(2.0 * sr), dtype=np.float32)
    pcm[int(0.5 * sr):int(1.0 * sr)] = 0.5
    env = video.envelope(pcm, sr, fps)
    assert len(env) == int(2.0 * fps)
    assert 0.0 <= env.min() and env.max() <= 1.0 + 1e-6
    assert env[int(0.7 * fps)] > 0.5
    assert env[int(1.5 * fps)] == 0.0


def test_render_frame_size():
    img = video.render_frame(video._render_base(), 0.6, ["测试字幕"], video._load_font(40))
    assert img.size == (1280, 720) and img.mode == "RGB"


def test_render_cover_size():
    img = video.render_cover("红船精神是怎么来的", "青少年", "约 1 分钟")
    assert img.size == (1280, 720) and img.mode == "RGB"


def test_wrap_max_lines():
    lines = video._wrap("这是一段非常非常长的字幕文字用来测试换行是否被限制在三行以内啊啊啊啊", video._load_font(40), 720)
    assert 1 <= len(lines) <= 3


def test_scene_for_keywords():
    assert video.scene_for("红船", "会议决定转移到南湖。") == "shikumen"
    assert video.scene_for("红船", "红船精神的内涵是开天辟地。") == "dawn"
    assert video.scene_for("红船", "记住这段历史。", "结尾") == "sunset"
    assert video.scene_for("红船", "南湖上有一条红船。") == "boat"
    assert video.scene_for("中共一大为什么转移到南湖", "这是一句没有关键词的话。") == "shikumen"
    assert video.scene_for("红船精神是怎么来的", "") == "dawn"
    assert video.scene_for("基本陈列红船起航", "") == "boat"
    # 非红船主题无关键词时用中性场景，不再默认红船日常
    assert video.scene_for("普通主题", "普通句子。") == "generic"
    assert video.scene_for("恐龙灭绝的原因", "") == "generic"


def test_scene_bases_size_and_differ():
    bases = {name: video._render_base(name) for name in video.SCENES}
    for img in bases.values():
        assert img.size == (1280, 720) and img.mode == "RGB"
    assert bases["boat"].tobytes() != bases["sunset"].tobytes()
    assert bases["boat"].tobytes() != bases["shikumen"].tobytes()
    assert bases["boat"].tobytes() != bases["dawn"].tobytes()
    # 未知场景回退红船日常而非报错
    assert video._render_base("不存在的场景").size == (1280, 720)


def test_seg_at_switching():
    segs = [(10, 20, "第一句", "boat"), (29, 40, "第二句", "dawn")]
    assert video._seg_at(segs, 15, "boat") == ("第一句", "boat")
    assert video._seg_at(segs, 35, "boat") == ("第二句", "dawn")
    assert video._seg_at(segs, 0, "dawn") == ("", "dawn")
    assert video._seg_at(segs, 25, "dawn") == ("", "dawn")
    assert video._seg_at(segs, 99, "dawn") == ("", "dawn")


def test_transition_alpha():
    n = video.TRANSITION_FRAMES
    assert video._transition_alpha(5, None) is None
    assert video._transition_alpha(9, 10) is None
    vals = [video._transition_alpha(100 + i, 100) for i in range(n)]
    assert all(v is not None and 0 < v < 1 for v in vals)
    assert vals == sorted(vals) and vals[0] < 0.5 < vals[-1]
    assert video._transition_alpha(100 + n, 100) is None


def test_render_base_with_photo_background():
    from PIL import Image

    solid = Image.new("RGB", (400, 300), (10, 220, 30))
    plain = video._render_base("boat")
    with_photo = video._render_base("boat", photo={"image": solid})
    assert with_photo.size == (1280, 720)
    # 全幅背景应为照片色（轻压暗 8% 后仍以绿色为主），原插图区域外也应覆盖
    px = with_photo.getpixel((100, 100))
    assert px[1] > 180 and px[0] < 30 and px[2] < 60
    assert with_photo.getpixel((700, 200))[1] > 180
    assert plain.getpixel((100, 100)) != px
    # 无效 photo 不应报错，仍回落纯场景
    assert video._render_base("boat", photo={"path": "Z:/不存在的图片.jpg"}).size == (1280, 720)
    # 透明 PNG 应垫浅色衬底而不是转成黑底（经 8% 压暗后仍为浅色）
    rgba = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    for x in range(200, 400):
        for y in range(300):
            rgba.putpixel((x, y), (220, 30, 30, 255))
    based = video._render_base("generic", photo={"image": rgba})
    left = based.getpixel((100, 200))
    assert all(v > 200 for v in left)
    right = based.getpixel((700, 200))
    assert right[0] > 180 and right[1] < 60
    # 需要署名时左上角应有深色署名条
    credited = video._render_base("boat", photo={
        "image": solid, "credit_required": True, "artist": "Tester", "license": "CC BY 4.0", "title": "t.jpg"})
    assert credited.getpixel((2, 2)) == (25, 20, 18)


def test_subtitle_cues_complete_long_sentence():
    text = "1919年南北和平谈判，简称和平谈判。是中国在1919年2月20日至5月13日之间，由北京北洋政府与南方护法军政府之间的和平谈判。"
    cues = video._subtitle_cues(text, 0, 250, "boat")
    assert "".join(c[2] for c in cues) == text
    assert len(cues) >= 3
    assert all(len(c[2]) <= video.CUE_MAX_CHARS for c in cues)
    assert cues[0][0] == 0 and cues[-1][1] == 250
    assert all(cues[i][1] == cues[i + 1][0] for i in range(len(cues) - 1))
    assert all(c[3] == "boat" for c in cues)
    # 最后一字幕段必须包含原文结尾，不再被三行上限截断
    assert cues[-1][2].endswith("的和平谈判。")


def test_subtitle_cues_short_sentence_single():
    assert video._subtitle_cues("短句。", 10, 40, "boat") == [(10, 40, "短句。", "boat")]
    assert video._subtitle_cues("", 0, 10, "boat") == []


def test_build_video_empty(tmp_path):
    try:
        video.build_video({"sentences": []}, tmp_path)
        assert False, "空句子应报 VideoError"
    except video.VideoError:
        pass
