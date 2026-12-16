"""FastAPI 应用入口：只负责路由、参数校验与错误翻译，不写业务逻辑。

讲解路线第 1 站。请求进来后先由请求模型校验上限、再翻译领域异常为 HTTP 状态，
真正的生成/核查/合成全部转交 service.py，本文件保持薄层。
"""
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, db, llm, service

app = FastAPI(title="红船数字人讲解工坊")

# 422 中文提示映射：字段→中文名、字段→(最小,最大)字数。与下方各 Field 上限保持一致，改上限要同步。
_FIELD_LABELS = {
    "topic": "讲解主题",
    "audience": "受众和风格",
    "duration": "视频时长",
    "material": "补充资料",
    "material_url": "资料来源链接",
    "text": "句子内容",
}
_FIELD_LIMITS = {
    "topic": (2, 100),
    "audience": (1, 100),
    "duration": (1, 30),
    "material": (None, 5000),
    "material_url": (None, 500),
    "text": (1, 300),
}


# 全局校验错误处理器：把 FastAPI 默认的英文数组式 detail 翻成中文字符串 detail
# （指出字段、上限与当前字数）；前端 formatDetail 对字符串/数组两种格式都兼容。
@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    parts = []
    for err in exc.errors():
        loc = err.get("loc") or ()
        field = str(loc[-1]) if loc else ""
        label = _FIELD_LABELS.get(field, field or "请求内容")
        typ = err.get("type", "")
        ctx = err.get("ctx") or {}
        inp = err.get("input")
        cur = f"，当前 {len(inp)} 字" if isinstance(inp, str) else ""
        if "too_long" in typ:
            max_len = ctx.get("max_length") or _FIELD_LIMITS.get(field, (None, None))[1]
            parts.append(f"{label}最多 {max_len} 字{cur}" if max_len else f"{label}过长{cur}")
        elif "too_short" in typ:
            min_len = ctx.get("min_length") or _FIELD_LIMITS.get(field, (None, None))[0]
            parts.append(f"{label}至少 {min_len} 字{cur}" if min_len else f"{label}过短{cur}")
        elif typ == "missing":
            parts.append(f"{label}不能为空")
        elif "string_type" in typ:
            parts.append(f"{label}应为文本")
        else:
            parts.append(f"{label}不合法：{err.get('msg', '参数错误')}")
    return JSONResponse(status_code=422, content={"detail": "；".join(parts) or "请求参数不合法"})


# 生成稿件请求：长度上限即硬约束（资料 5000 字防 prompt 过长），在入参层先拦一道。
class ScriptRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=100)
    audience: str = Field(min_length=1, max_length=100)
    duration: str = Field(min_length=1, max_length=30)
    material: str = Field("", max_length=5000)
    material_url: str = Field("", max_length=500)


# 改句请求：单句上限 300 字，与前端编辑框计数保持一致。
class SentenceUpdate(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class ReleaseRequest(BaseModel):
    released: bool = True


# 建稿入口：只调 service.create_script 并翻译异常——缺资料 422、大模型错误 502。
@app.post("/api/scripts")
def create_script(req: ScriptRequest):
    try:
        return service.create_script(**req.model_dump())
    except service.NeedMaterial as e:
        raise HTTPException(422, str(e))
    except llm.LLMError as e:
        raise HTTPException(502, str(e))


# 改句入口：保存即触发重新核查（逻辑在 service.update_sentence），句子不存在回 404。
@app.patch("/api/sentences/{sid}")
def update_sentence(sid: int, req: SentenceUpdate):
    out = service.update_sentence(sid, req.text)
    if out is None:
        raise HTTPException(404, "句子不存在")
    return out


# 放行开关入口：只切换人工放行标记，不改核查结论（出片闸门看这个标记）。
@app.patch("/api/sentences/{sid}/release")
def release_sentence(sid: int, req: ReleaseRequest):
    out = service.set_release(sid, req.released)
    if out is None:
        raise HTTPException(404, "句子不存在")
    return out


# 删除句子入口：直接删行。
@app.delete("/api/sentences/{sid}")
def delete_sentence(sid: int):
    if not db.delete_sentence(sid):
        raise HTTPException(404, "句子不存在")
    return {"ok": True}


class VideoRequest(BaseModel):
    project_id: int


# 创建视频任务：先过 service 层出片闸门，通过后后台线程合成，接口立即返回任务号。
@app.post("/api/videos")
def create_video(req: VideoRequest):
    try:
        return service.create_video(req.project_id)
    except service.VideoBlocked as e:
        raise HTTPException(422, str(e))


# 轮询任务状态：前端定时调本接口，完成时返回结果里带下载地址。
@app.get("/api/videos/{vid}")
def get_video(vid: int):
    out = service.get_video(vid)
    if out is None:
        raise HTTPException(404, "视频任务不存在")
    return out


# 文件下载守卫：任务未完成、记录缺路径或文件不存在统一 404，避免下到半成品。
def _ready_file(vid: int, field: str, media: str, name: str):
    row = db.get_video(vid)
    if not row or row["status"] != "完成" or not row[field]:
        raise HTTPException(404, "文件未就绪")
    path = config.ROOT / row[field]
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path), media_type=media, filename=name)


# 成品 MP4 下载入口。
@app.get("/api/videos/{vid}/download")
def download_video(vid: int):
    return _ready_file(vid, "path", "video/mp4", f"hongchuan_{vid}.mp4")


# 封面图下载入口。
@app.get("/api/videos/{vid}/cover")
def download_cover(vid: int):
    return _ready_file(vid, "cover", "image/jpeg", f"hongchuan_{vid}_cover.jpg")
