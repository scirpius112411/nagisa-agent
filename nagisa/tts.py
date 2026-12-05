"""TTS 中转：VPS 不跑模型，家里的机器（tts_worker.py）长轮询来领任务、合成后回传。

- 缓存键 = 角色 + 模型版本 + 风格 + 强度 + 文本 → 同一句话只合成一次，重播永远是同一段音频
  （SBV2 每次合成带随机性，偶尔会出电音；缓存让「这次听着正常」的版本固定下来）
- 同一时间同一句只有一个任务；多个请求等同一个 Future
- worker 离线时请求立即失败，前端退回纯文字
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import os
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)

# 表情 → (风格, 强度)。实测：平常用 Neutral/1；情绪用 3；1–2 之间反而容易崩，不用。
STYLE_MAP = {
    "normal":    ("Neutral", 1.0),
    "smile":     ("smile", 3.0),
    "happy":     ("happy", 3.0),
    "shy":       ("shy", 3.0),
    "worried":   ("worried", 3.0),
    "sad":       ("sad", 3.0),
    "serious":   ("serious", 3.0),
    "surprised": ("surprised", 3.0),
    "angry":     ("angry", 3.0),
    "angry_max": ("angry", float(os.environ.get("TTS_ANGRY_MAX_WEIGHT", "3.0"))),      # 杏专用
}

WORKER_TIMEOUT = 90          # 这么久没来领任务就视为离线
CACHE_LIMIT_BYTES = 500 * 1024 * 1024


class TTSHub:
    def __init__(self, cache_dir: Path, voice_version: str):
        self.cache = cache_dir
        self.cache.mkdir(parents=True, exist_ok=True)
        self.version = voice_version            # 换模型时改它，旧缓存自动失效
        self.queue: asyncio.Queue[dict] = asyncio.Queue()
        self.pending: dict[str, asyncio.Future] = {}
        self.jobs: dict[str, dict] = {}         # job_id -> job（已发给 worker、等待结果）
        self.last_seen = 0.0
        self._ids = itertools.count(1)

    # ---------------------------------------------------------------- 前端侧
    def online(self) -> bool:
        return time.time() - self.last_seen < WORKER_TIMEOUT

    def key(self, char: str, text: str, expr: str) -> tuple[str, str, float]:
        style, weight = STYLE_MAP.get(expr or "normal", STYLE_MAP["normal"])
        raw = f"{self.version}|{char}|{style}|{weight}|{text}"
        return hashlib.sha1(raw.encode()).hexdigest()[:24], style, weight

    def path(self, h: str) -> Path:
        """已缓存的文件（mp3 优先，worker 编码不了 mp3 时会传 wav）；都没有就返回 mp3 路径。"""
        for ext in ("mp3", "wav"):
            p = self.cache / f"{h}.{ext}"
            if p.is_file():
                return p
        return self.cache / f"{h}.mp3"

    async def get(self, char: str, text: str, expr: str, timeout: float = 40) -> Path | None:
        """返回音频文件路径；worker 离线或超时返回 None。"""
        h, style, weight = self.key(char, text, expr)
        p = self.path(h)
        if p.is_file():
            return p
        if not self.online():
            return None
        fut = self.pending.get(h)
        if fut is None:
            fut = asyncio.get_running_loop().create_future()
            self.pending[h] = fut
            await self.queue.put({"hash": h, "char": char, "text": text,
                                  "style": style, "weight": weight, "t": time.time()})
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout)
        except asyncio.TimeoutError:
            return None
        p = self.path(h)                     # 结果可能是 .wav，重新取一次
        return p if p.is_file() else None

    # ---------------------------------------------------------------- worker 侧
    async def next_job(self, wait: float = 25) -> dict | None:
        self.last_seen = time.time()
        try:
            job = await asyncio.wait_for(self.queue.get(), wait)
        except asyncio.TimeoutError:
            return None
        finally:
            self.last_seen = time.time()
        if self.path(job["hash"]).is_file():            # 排队期间已被别的任务生成
            self._resolve(job["hash"])
            return await self.next_job(1)
        if time.time() - job["t"] > 120:                 # 太旧了，前端早放弃了
            self._resolve(job["hash"])
            return await self.next_job(1)
        jid = str(next(self._ids))
        self.jobs[jid] = job
        return {"id": jid, **{k: job[k] for k in ("char", "text", "style", "weight")}}

    def complete(self, jid: str, data: bytes | None) -> bool:
        self.last_seen = time.time()
        job = self.jobs.pop(jid, None)
        if job is None:
            return False
        ext = "mp3" if _is_mp3(data) else "wav" if data and data[:4] == b"RIFF" else None
        if ext:
            final = self.cache / f"{job['hash']}.{ext}"
            tmp = final.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(final)
        else:
            log.warning("TTS 任务 %s 返回的不是音频（%s 字节），丢弃", jid, len(data or b""))
        self._resolve(job["hash"])
        self._prune()
        return True

    def status(self) -> dict:
        return {"online": self.online(), "queued": self.queue.qsize(), "running": len(self.jobs)}

    def _resolve(self, h: str) -> None:
        fut = self.pending.pop(h, None)
        if fut and not fut.done():
            fut.set_result(True)

    def _prune(self) -> None:
        files = sorted([*self.cache.glob("*.mp3"), *self.cache.glob("*.wav")],
                       key=lambda p: p.stat().st_atime)
        total = sum(p.stat().st_size for p in files)
        while files and total > CACHE_LIMIT_BYTES:
            f = files.pop(0)
            total -= f.stat().st_size
            f.unlink(missing_ok=True)


def _is_mp3(data: bytes | None) -> bool:
    if not data or len(data) < 64:
        return False
    if data[:3] == b"ID3":
        return True
    return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0      # MPEG 帧同步字




