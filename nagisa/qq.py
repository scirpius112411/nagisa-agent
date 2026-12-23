"""QQ 私聊（OneBot v11，配合 NapCat 等协议端）。

NapCat 登录一个 QQ 号作为角色本人，用「反向 WebSocket」连到本程序网页的安全入口下：
    wss://<你的域名>/<WEB_SECRET_PATH>/onebot      （带 Authorization: Bearer <QQ_ONEBOT_TOKEN>）
这样协议端不需要开放任何端口，也不需要公网 IP。

和 Telegram / 网页共用同一个角色、同一份记忆：QQ 上的消息记在 QQ_CHAT_ID 这个聊天下
（默认和网页、Telegram 是同一个），所以在哪边聊她都记得。主动消息（想你了、跟进烦心事……）
按 PROACTIVE_CHANNEL 发送，默认 QQ 和 Telegram 两边都发。

QQ 里的命令：
  /译                 看她上一条消息的翻译
  /lang               查看当前设置
  /lang on | off      每条消息后面是否自动附上翻译
  /lang zh | en       翻译成中文还是英文（和网页、Telegram 共用）

注意：用个人 QQ 号挂协议端不符合腾讯的用户协议，有被风控或封号的可能，请用不重要的小号。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import itertools
import json
import logging
import random
import time

from aiohttp import WSMsgType, web

from .core import EXPRS, Character

log = logging.getLogger(__name__)


class QQBot:
    def __init__(self, character: Character, hub=None):
        self.char = character
        self.cfg = character.cfg
        self.mem = character.mem
        self.hub = hub
        self.chat_id = self.cfg.qq_chat_id
        self.ws: web.WebSocketResponse | None = None
        self.self_id = 0
        self.ever = False                 # 启动后连上过没有
        self.changed = time.time()        # 最近一次连上 / 断开的时间（/status 用）
        self._echo = itertools.count(1)
        self._waiting: dict[str, asyncio.Future] = {}
        self._timer: asyncio.Task | None = None
        self._last_user = 0

    @property
    def online(self) -> bool:
        return self.ws is not None and not self.ws.closed

    # ------------------------------------------------------------ 协议端连接（挂在网页服务下）
    async def handle_ws(self, req: web.Request) -> web.StreamResponse:
        token = self.cfg.qq_onebot_token
        got = req.headers.get("Authorization", "").removeprefix("Bearer ").strip() or req.query.get("access_token", "")
        if not token or not hmac.compare_digest(got, token):
            log.warning("QQ：拒绝了一个没有正确 token 的 OneBot 连接")
            return web.Response(status=401)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=32 * 1024 * 1024)
        await ws.prepare(req)
        if self.online:
            await self.ws.close()
        self.ws, self.ever, self.changed = ws, True, time.time()
        self.self_id = int(req.headers.get("X-Self-ID", "0") or 0)
        log.info("QQ 协议端已连接（机器人账号 %s）", self.self_id or "?")
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    p = json.loads(m.data)
                except ValueError:
                    continue
                if "echo" in p and p.get("echo") in self._waiting:
                    fut = self._waiting.pop(p["echo"])
                    if not fut.done():
                        fut.set_result(p)
                elif p.get("post_type") == "message" and p.get("message_type") == "private":
                    asyncio.create_task(self._safe(self._on_private(p)))
        finally:
            if self.ws is ws:
                self.ws, self.changed = None, time.time()
            log.warning("QQ 协议端断开")
        return ws

    async def _action(self, action: str, params: dict, timeout: float = 30) -> dict:
        if not self.online:
            raise RuntimeError("QQ 协议端没有连接")
        echo = f"e{next(self._echo)}"
        fut = asyncio.get_running_loop().create_future()
        self._waiting[echo] = fut
        await self.ws.send_json({"action": action, "params": params, "echo": echo})
        try:
            r = await asyncio.wait_for(fut, timeout)
        finally:
            self._waiting.pop(echo, None)
        if r.get("status") != "ok" and r.get("retcode") not in (0, None):
            raise RuntimeError(f"OneBot {action} 失败：{r.get('message') or r.get('wording') or r}")
        return r

    async def _send_text(self, user_id: int, text: str) -> None:
        await self._action("send_private_msg", {"user_id": user_id,
                                                "message": [{"type": "text", "data": {"text": text}}]})

    async def _typing(self, user_id: int) -> None:
        with contextlib.suppress(Exception):         # NapCat 扩展：显示「对方正在输入」，不支持就算了
            await self._action("set_input_status", {"user_id": user_id, "event_type": 1}, timeout=5)

    def _inline_tr(self) -> bool:
        return self.mem.get_state(self.chat_id, "qq_inline_tr")[0] >= 1

    def _target(self) -> int:
        return self._last_user or min(self.cfg.qq_allowed_users or {0})

    # ------------------------------------------------------------ 发一轮回复（普通回复和主动消息共用）
    async def send_bubbles(self, mid: int, bubbles: list[str], user_id: int | None = None) -> None:
        user_id = user_id or self._target()
        if not user_id:
            raise RuntimeError("QQ_ALLOWED_USERS 没填")
        meta: dict = {}
        want_voice = self.cfg.qq_voice and self.hub is not None
        if self._inline_tr() or want_voice:
            with contextlib.suppress(Exception):
                meta = await self.char.annotate(mid, bubbles, EXPRS)
        items = meta.get("items") or []
        voice_task = asyncio.create_task(self._voice(bubbles, items, meta.get("temper") or 0)) if want_voice else None
        for i, b in enumerate(bubbles):
            t = items[i].get("t", "") if self._inline_tr() and i < len(items) else ""
            if i:
                await self._typing(user_id)
                await asyncio.sleep(min(3.5, 0.6 + len(b) * 0.06) * random.uniform(0.8, 1.2))
            await self._send_text(user_id, b + (f"\n（{t}）" if t else ""))
        if voice_task:
            try:
                audio = await voice_task
                if audio:
                    await self._action("send_private_msg", {"user_id": user_id, "message": [
                        {"type": "record", "data": {"file": "base64://" + base64.b64encode(audio).decode()}}]},
                        timeout=60)
            except Exception:
                log.exception("QQ 语音发送失败（文字已发出）")
        elif not items:
            asyncio.create_task(self._annotate_quiet(mid, bubbles))   # 预先翻好，/译 和网页能直接看

    async def _annotate_quiet(self, mid: int, bubbles: list[str]) -> None:
        with contextlib.suppress(Exception):
            await self.char.annotate(mid, bubbles, EXPRS)

    async def _voice(self, bubbles: list[str], items: list[dict], temper: float) -> bytes | None:
        """整轮回复一条语音：每个气泡用网页同一套缓存合成，MP3 直接首尾相接（协议端负责转成 QQ 的格式）。"""
        out = b""
        for i, b in enumerate(bubbles):
            p = await self.hub.get_for(self.cfg.tts_char, b, items[i] if i < len(items) else None,
                                       temper, timeout=120)
            if p:
                out += p.read_bytes()
        return out or None

    # ------------------------------------------------------------ 收消息
    async def _on_private(self, p: dict) -> None:
        uid = int(p.get("user_id") or 0)
        if uid not in self.cfg.qq_allowed_users:
            log.warning("QQ：忽略非白名单用户 %s", uid)
            return
        self._last_user = uid
        self.mem.set_state(self.chat_id, "seen_qq", 1.0)       # 记一下你最近在 QQ 说过话（主动消息发哪边用）
        segs = p.get("message")
        if isinstance(segs, str):                                # 协议端设成了字符串格式
            segs = [{"type": "text", "data": {"text": p.get("raw_message") or segs}}]
        text = "".join(s.get("data", {}).get("text", "") for s in segs or [] if s.get("type") == "text").strip()
        if text.startswith(("/", "／")) and len(text) < 40:
            await self._command(uid, text.lstrip("/／").strip())
            return
        ts = float(p.get("time") or time.time())
        added = False
        for s in segs or []:
            t, d = s.get("type"), s.get("data") or {}
            if t == "image":
                url = d.get("url") or d.get("file", "")
                if self.cfg.llm_vision and url.startswith("http"):
                    try:
                        data = await self._download(url)
                        self.char.add_user_image(self.chat_id, data, text, ts)
                        added, text = True, ""
                        continue
                    except Exception:
                        log.exception("QQ 图片下载失败")
                self.mem.add(self.chat_id, "user", "［写真を送った］", ts); added = True
            elif t == "record":
                self.mem.add(self.chat_id, "user", "［ボイスメッセージ（聞けない）］", ts); added = True
            elif t == "face" and not text:
                self.mem.add(self.chat_id, "user", "［スタンプ］", ts); added = True
        if text:
            mid = self.mem.add(self.chat_id, "user", text, ts)
            asyncio.create_task(self.char.translate_user_message(self.chat_id, mid, text))
            added = True
        if added:
            self._schedule(uid)

    async def _download(self, url: str) -> bytes:
        import httpx
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.content

    async def _command(self, uid: int, cmd: str) -> None:
        args = cmd.split()
        head = args[0].lower() if args else ""
        if head in ("译", "訳", "tr"):
            rows = [r for r in self.mem.history(self.chat_id, 0, 30) if r[1] == "assistant"]
            if not rows:
                await self._send_text(uid, "[System] 还没有她的消息"); return
            mid, _, content, _ = rows[-1]
            bubbles = [b for b in content.split("\n\n") if b.strip()]
            meta = self.mem.get_meta([mid]).get(mid) or {}
            lang = self.mem.get_settings(self.chat_id).get("reply_lang", "zh")
            if not meta.get("items") or meta.get("lang", lang) != lang:
                meta = await self.char.annotate(mid, bubbles, EXPRS, keep=meta or None)
            lines = [it.get("t", "") for it in meta.get("items", []) if it.get("t")]
            await self._send_text(uid, "\n".join(lines) or "[System] 这条暂时翻译不出来")
        elif head == "lang":
            sub = args[1].lower() if len(args) > 1 else ""
            if sub in ("on", "off"):
                self.mem.set_state(self.chat_id, "qq_inline_tr", 1.0 if sub == "on" else 0.0)
            elif sub in ("zh", "en"):
                self.mem.set_setting(self.chat_id, "reply_lang", sub)
            elif sub:
                await self._send_text(uid, "[System] 用法：/lang on|off　/lang zh|en"); return
            s = self.mem.get_settings(self.chat_id)
            await self._send_text(uid, f"[System] 自动附翻译：{'开' if self._inline_tr() else '关'}　"
                                       f"翻译语言：{'中文' if s['reply_lang'] == 'zh' else '英文'}\n"
                                       "/lang on|off 切换自动翻译，/lang zh|en 切换语言，/译 看上一条")
        else:
            await self._send_text(uid, "[System] 命令：/译　/lang")

    # ------------------------------------------------------------ 回复（防抖 + 和 Telegram 共用锁）
    def _schedule(self, uid: int) -> None:
        if self._timer and not self._timer.done():
            self._timer.cancel()
        self._timer = asyncio.create_task(self._run(uid, self.cfg.debounce_seconds))

    async def _run(self, uid: int, delay: float) -> None:
        await asyncio.sleep(delay)
        self._timer = None
        await self._typing(uid)
        async with self.char.lock(self.chat_id):
            rounds = 0
            while self.mem.has_unanswered(self.chat_id) and rounds < 3:
                rounds += 1
                try:
                    mid, bubbles = await self.char.reply_full(self.chat_id)
                except Exception as exc:
                    log.exception("QQ 生成失败")
                    with contextlib.suppress(Exception):
                        await self._send_text(uid, f"⚠️ 生成失败：{str(exc)[:200]}")
                    return
                try:
                    await self.send_bubbles(mid, bubbles, uid)
                except Exception:
                    log.exception("QQ 发送失败（回复已写入记忆，网页和 Telegram 里能看到）")
        with contextlib.suppress(Exception):
            await self.char.maintain(self.chat_id)

    async def _safe(self, coro) -> None:
        try:
            await coro
        except Exception:
            log.exception("QQ 消息处理失败")
