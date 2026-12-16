"""S3 配音：edge-tts 逐句合成 mp3，并用 ffmpeg 解码为单声道 PCM 供音量包络使用。

edge-tts 免费但需要能访问微软服务；失败时抛 TTSError，由上层记为视频任务失败。
ffmpeg 用 imageio-ffmpeg 自带的静态可执行文件，无需系统安装。
"""
import asyncio
import subprocess
import wave
from pathlib import Path

import numpy as np

from . import config

SAMPLE_RATE = 24000  # edge-tts 默认输出 24kHz 单声道 mp3


class TTSError(Exception):
    pass


def ffmpeg_exe():
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


async def _save(text, out_mp3, voice):
    import edge_tts

    await edge_tts.Communicate(text, voice).save(str(out_mp3))


def synth(text, out_mp3, voice=None):
    """把一句合成到 mp3；网络或依赖问题抛 TTSError。"""
    text = (text or "").strip()
    if not text:
        raise TTSError("空句子无法配音")
    voice = voice or config.TTS_VOICE
    out_mp3 = Path(out_mp3)
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(_save(text, out_mp3, voice))
    except Exception as e:  # noqa: BLE001
        raise TTSError(f"配音失败（edge-tts 需能访问微软服务）：{e}") from e
    if not out_mp3.exists() or out_mp3.stat().st_size == 0:
        raise TTSError("配音失败：未生成音频")
    return out_mp3


def decode_pcm(mp3_path, sr=SAMPLE_RATE):
    """用 ffmpeg 把音频解码为单声道 float32 PCM（-1..1），返回 (pcm, sr)。"""
    cmd = [ffmpeg_exe(), "-v", "error", "-i", str(mp3_path),
           "-f", "s16le", "-ac", "1", "-ar", str(sr), "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise TTSError(f"音频解码失败：{proc.stderr.decode('utf-8', 'ignore')[:200]}")
    pcm = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    return pcm, sr


def write_wav(pcm, path, sr=SAMPLE_RATE):
    """把 float32 PCM 写成 16-bit 单声道 WAV。"""
    ints = (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(ints.tobytes())
    return Path(path)
