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
import re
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

# 人名读音：pyopenjtalk 的词典不认识 CLANNAD 角色名（「杏」会读成 あんず）。
# 只改送去合成的文本，屏幕上照样显示汉字。改了这张表，相关句子的缓存键会跟着变，自动重新合成。
READINGS = [
    (r"杏(?![仁子])", "きょう"),          # 杏仁・杏子（あんず）这类真正的词不动
    (r"藤林", "ふじばやし"),
    (r"椋", "りょう"),
    (r"朋也", "ともや"),
    (r"岡崎", "おかざき"),
    (r"春原", "すのはら"),
    (r"陽平", "ようへい"),
    (r"智代", "ともよ"),
    (r"風子", "ふうこ"),
    (r"伊吹", "いぶき"),
    (r"公子", "こうこ"),
    (r"秋生", "あきお"),
    (r"早苗", "さなえ"),
    (r"芳野", "よしの"),
    (r"汐", "うしお"),
    (r"一ノ瀬", "いちのせ"),
    (r"宮沢", "みやざわ"),
    (r"有紀寧", "ゆきね"),
    (r"幸村", "こうむら"),
    (r"古河", "ふるかわ"),
]
_READINGS = [(re.compile(a), b) for a, b in READINGS]


def tts_text(text: str) -> str:
    for pat, kana in _READINGS:
        text = pat.sub(kana, text)
    return text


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
        self.last_ok = 0.0                      # 上次成功收到音频的时间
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

    async def get_for(self, char: str, text: str, item: dict | None, temper: float = 0,
                      timeout: float = 40) -> Path | None:
        """按标注取语音：气泡中途换表情（segs）时分段合成，每段用自己的语气。网页和 bot 预热都走这里，缓存键一致。"""
        def fix(e):
            e = e or "normal"
            return "angry_max" if e == "angry" and temper >= 3 else e
        item = item or {}
        cuts = [s for s in (item.get("segs") or []) if isinstance(s, dict) and 0 < int(s.get("i", 0)) < len(text)]
        if not cuts:
            return await self.get(char, text, fix(item.get("expr")), timeout)
        parts, start, expr = [], 0, item.get("expr")
        for s in sorted(cuts, key=lambda s: s["i"]):
            parts.append((text[start:s["i"]], fix(expr))); start, expr = int(s["i"]), s.get("expr")
        parts.append((text[start:], fix(expr)))
        parts = [(t, e) for t, e in parts if t.strip()]
        return await self.get(char, text, parts[0][1], timeout, parts=parts if len(parts) > 1 else None)

    def marks(self, p: Path) -> str:
        """分段音频里每段的起始秒数（逗号分隔）；没有就是空串。"""
        m = p.with_suffix(".marks")
        return m.read_text().strip() if m.is_file() else ""

    async def get(self, char: str, text: str, expr: str, timeout: float = 40,
                  parts: list[tuple[str, str]] | None = None) -> Path | None:
        """返回音频文件路径；worker 离线或超时返回 None。"""
        text = tts_text(text)
        if parts:
            parts = [(tts_text(t), e) for t, e in parts]
            spec = []
            for t, e in parts:
                st, w = STYLE_MAP.get(e or "normal", STYLE_MAP["normal"])
                spec.append({"text": t, "style": st, "weight": w})
            raw = f"{self.version}|{char}|segs|" + "|".join(f"{x['style']}:{x['weight']}:{x['text']}" for x in spec)
            h = hashlib.sha1(raw.encode()).hexdigest()[:24]
            style, weight = spec[0]["style"], spec[0]["weight"]
        else:
            h, style, weight = self.key(char, text, expr)
            spec = None
        p = self.path(h)
        if p.is_file():
            return p
        if not self.online():
            return None
        fut = self.pending.get(h)
        if fut is None:
            fut = asyncio.get_running_loop().create_future()
            self.pending[h] = fut
            job = {"hash": h, "char": char, "text": text, "style": style, "weight": weight, "t": time.time()}
            if spec:
                job["parts"] = spec          # 旧 worker 不认识这个字段，会整句合成，照样能用
            await self.queue.put(job)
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
        job["sent"] = time.time()
        self.jobs[jid] = job
        return {"id": jid, **{k: job[k] for k in ("char", "text", "style", "weight", "parts") if k in job}}

    def complete(self, jid: str, data: bytes | None, marks: str = "") -> bool:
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
            self.last_ok = time.time()
            if marks and job.get("parts") and all(_isnum(x) for x in marks.split(",")):
                final.with_suffix(".marks").write_text(marks)
        else:
            log.warning("TTS 任务 %s 返回的不是音频（%s 字节），丢弃", jid, len(data or b""))
        self._resolve(job["hash"])
        self._prune()
        return True

    def status(self) -> dict:
        # worker 半路退出时，它手上的任务不会有结果：之后又合成成功过、或已超过 10 分钟的，不再算
        now = time.time()
        live = [j["sent"] for j in self.jobs.values() if j["sent"] > self.last_ok - 90 and now - j["sent"] < 600]
        return {"online": self.online(), "queued": self.queue.qsize(), "running": len(live),
                "stuck": sum(now - t > 90 and t > self.last_ok for t in live)}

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
            f.with_suffix(".marks").unlink(missing_ok=True)


def _is_mp3(data: bytes | None) -> bool:
    if not data or len(data) < 64:
        return False
    if data[:3] == b"ID3":
        return True
    return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0      # MPEG 帧同步字






def _isnum(x: str) -> bool:
    try:
        return 0 <= float(x) < 600
    except ValueError:
        return False
