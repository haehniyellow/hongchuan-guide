import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

API_KEY = os.getenv("LLM_API_KEY", "")
BASE_URL = os.getenv("LLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
MODEL = os.getenv("LLM_MODEL", "glm-4.7-flash")
DB_PATH = Path(os.getenv("DB_PATH", str(ROOT / "data" / "app.db")))
# S3 视频
TTS_VOICE = os.getenv("TTS_VOICE", "zh-CN-XiaoxiaoNeural")
VIDEOS_DIR = Path(os.getenv("VIDEOS_DIR", str(ROOT / "data" / "videos")))
IMAGES_DIR = Path(os.getenv("IMAGES_DIR", str(ROOT / "data" / "images")))
