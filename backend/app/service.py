"""业务编排层：把检索、大模型、核查、存储与视频合成串成闭环。

讲解路线第 2 站（全场核心）。建稿链：检索资料 → 大模型生成 → 逐句核查/重写回路 → 落库；
改句链：编辑 → 重新核查；出片链：闸门检查 → 后台线程合成 → 状态轮询落库。
"""
import threading

from . import config, db, llm, retrieval, verifier, video

# 核查不通过时最多让大模型重写 2 次；PASSED 为两种「可直接出片」的核查状态。
MAX_RETRY = 2
PASSED = {"通过", "重写后通过"}


class NeedMaterial(Exception):
    pass


# 大小模型联动回路（全场最核心的函数）：单句先核查，通过即返回；
# 不通过只把该句所引资料+原因喂回大模型重写，再重新核查，往复至多 MAX_RETRY 次；
# 仍不过标记「未通过」，留给用户修改或人工放行，绝不自动蒙混过关。
def _verify_loop(sent, sources):
    """核查单句；未通过则带原因让大模型重写，最多 MAX_RETRY 次。"""
    status, reason = verifier.verify(sent, sources)
    if status == "通过":
        return sent["text"], "通过", "", 0
    cited_ids = set(sent.get("source_ids") or [])
    cited = [s for s in sources if s["id"] in cited_ids]
    text = sent["text"]
    retries = 0
    while retries < MAX_RETRY:
        text, _ = llm.rewrite(text, reason, cited)
        retries += 1
        status, reason = verifier.verify({**sent, "text": text}, sources)
        if status == "通过":
            return text, "重写后通过", "", retries
    return text, "未通过", reason, retries


# 建稿主流程五步：1)按主题检索 2)补充资料须带来源链接并置顶为 U1 3)无资料直接拒绝（不让大模型自由发挥）
# 4)大模型生成整稿 5)逐句进核查回路后落库，返回带 mock 标记的完整项目。
def create_script(topic, audience, duration, material="", material_url=""):
    sources = retrieval.search(topic)
    if material.strip():
        if not material_url.strip().startswith(("http://", "https://")):
            raise NeedMaterial("补充资料需要附来源链接（http 或 https 开头）")
        sources = [{"id": "U1", "title": "用户补充资料", "url": material_url.strip(),
                    "content": material.strip()}] + sources
    if not sources:
        raise NeedMaterial("资料库里没有这个主题，请补充资料和来源链接")
    sentences, mocked = llm.generate(topic, audience, duration, sources)
    checked = []
    for s in sentences:
        text, status, reason, retries = _verify_loop(s, sources)
        checked.append({**s, "text": text, "status": status, "reason": reason, "retries": retries})
    return {**db.save_project(topic, audience, duration, sources, checked), "mock": mocked}


# 改句即重新核查；改完清零人工放行标记(released=0)，须重新走核查或再次放行。
def update_sentence(sid, text):
    row = db.get_sentence(sid)
    if not row:
        return None
    sources = db.get_project(row["project_id"])["sources"]
    status, reason = verifier.verify(
        {"text": text, "source_ids": row["source_ids"], "type": row["type"]}, sources)
    db.set_sentence(sid, text, status, reason)
    return {"id": sid, "text": text, "status": status, "reason": reason, "released": 0}


# 人工放行开关：只改标记、不改核查状态本身（函数内 docstring 有说明），页面徽章与出片闸门都看它。
def set_release(sid, released):
    """用户确认放行（或撤销放行）一句，做标记。放行不改变核查状态，仅作人工标记。"""
    row = db.get_sentence(sid)
    if not row:
        return None
    db.set_release(sid, released)
    return {"id": sid, "released": 1 if released else 0,
            "status": row["status"], "reason": row["reason"], "text": row["text"]}


class VideoBlocked(Exception):
    pass


# 出片闸门：空稿拒绝；任一句「未通过且未放行」拒绝并点名句号；已放行的未通过句允许合成。
def assert_can_generate(project):
    """docs/05：存在未通过的句子不能生成；F5：已人工放行的未通过句允许生成。"""
    if not project:
        raise VideoBlocked("项目不存在")
    sentences = project.get("sentences") or []
    if not sentences:
        raise VideoBlocked("没有可合成的句子")
    bad = [s for s in sentences if s.get("status") not in PASSED and not s.get("released")]
    if bad:
        idx = "、".join(str(s.get("idx", 0) + 1) for s in bad[:6])
        raise VideoBlocked(f"存在未通过且未放行的句子（第 {idx} 句），请先修改、删除或人工放行")


# 视频合成守护线程体：状态机落库——合成中（进度回调实时写库）→ 完成（记相对路径）/ 失败（截断错误信息）。
def _run_video(vid, project):
    out_dir = config.VIDEOS_DIR / str(vid)
    try:
        db.update_video(vid, status="合成中", progress="准备…", error="")
        result = video.build_video(project, out_dir,
                                   progress_cb=lambda m: db.update_video(vid, progress=m))
        db.update_video(vid, status="完成", progress="完成", error="",
                        path=str(result["mp4"].relative_to(config.ROOT)),
                        cover=str(result["cover"].relative_to(config.ROOT)))
    except Exception as e:  # noqa: BLE001
        db.update_video(vid, status="失败", progress="", error=str(e)[:300])


# 创建视频任务：先过闸门再建任务行并起线程，接口立即返回，前端转入轮询。
def create_video(project_id):
    project = db.get_project(project_id)
    assert_can_generate(project)
    vid = db.create_video(project_id)
    threading.Thread(target=_run_video, args=(vid, project), daemon=True).start()
    return get_video(vid)


# 读取任务行；完成时补下载/封面 URL 供前端成片区直接使用。
def get_video(vid):
    row = db.get_video(vid)
    if not row:
        return None
    out = dict(row)
    if row["status"] == "完成":
        out["mp4_url"] = f"/api/videos/{vid}/download"
        out["cover_url"] = f"/api/videos/{vid}/cover"
    return out
