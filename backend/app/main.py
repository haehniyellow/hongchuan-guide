from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, db, llm, service

app = FastAPI(title="红船数字人讲解工坊")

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


class ScriptRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=100)
    audience: str = Field(min_length=1, max_length=100)
    duration: str = Field(min_length=1, max_length=30)
    material: str = Field("", max_length=5000)
    material_url: str = Field("", max_length=500)


class SentenceUpdate(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class ReleaseRequest(BaseModel):
    released: bool = True


@app.post("/api/scripts")
def create_script(req: ScriptRequest):
    try:
        return service.create_script(**req.model_dump())
    except service.NeedMaterial as e:
        raise HTTPException(422, str(e))
    except llm.LLMError as e:
        raise HTTPException(502, str(e))


@app.patch("/api/sentences/{sid}")
def update_sentence(sid: int, req: SentenceUpdate):
    out = service.update_sentence(sid, req.text)
    if out is None:
        raise HTTPException(404, "句子不存在")
    return out


@app.patch("/api/sentences/{sid}/release")
def release_sentence(sid: int, req: ReleaseRequest):
    out = service.set_release(sid, req.released)
    if out is None:
        raise HTTPException(404, "句子不存在")
    return out


@app.delete("/api/sentences/{sid}")
def delete_sentence(sid: int):
    if not db.delete_sentence(sid):
        raise HTTPException(404, "句子不存在")
    return {"ok": True}


class VideoRequest(BaseModel):
    project_id: int


@app.post("/api/videos")
def create_video(req: VideoRequest):
    try:
        return service.create_video(req.project_id)
    except service.VideoBlocked as e:
        raise HTTPException(422, str(e))


@app.get("/api/videos/{vid}")
def get_video(vid: int):
    out = service.get_video(vid)
    if out is None:
        raise HTTPException(404, "视频任务不存在")
    return out


def _ready_file(vid: int, field: str, media: str, name: str):
    row = db.get_video(vid)
    if not row or row["status"] != "完成" or not row[field]:
        raise HTTPException(404, "文件未就绪")
    path = config.ROOT / row[field]
    if not path.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(path), media_type=media, filename=name)


@app.get("/api/videos/{vid}/download")
def download_video(vid: int):
    return _ready_file(vid, "path", "video/mp4", f"hongchuan_{vid}.mp4")


@app.get("/api/videos/{vid}/cover")
def download_cover(vid: int):
    return _ready_file(vid, "cover", "image/jpeg", f"hongchuan_{vid}_cover.jpg")
