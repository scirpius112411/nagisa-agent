"""Telegram 前端（aiogram 3，长轮询）。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatAction, ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from . import status as status_mod, weather as weather_mod
from .core import EXPRS, Character
from .tts import TTSHub

log = logging.getLogger(__name__)


class NagisaBot:
    def __init__(self, character: Character):
        self.char = character
        self.cfg = character.cfg
        self.mem = character.mem
        session = AiohttpSession(proxy=self.cfg.tg_proxy) if self.cfg.tg_proxy else None
        self.bot = Bot(self.cfg.tg_token, session=session)
        character.tg = self.bot                # /status 检查 Telegram 用
        self.dp = Dispatcher()
        self._timers: dict[int, asyncio.Task] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._proactive_task: asyncio.Task | None = None
        # 和网页共用同一个 hub（同一个任务队列），否则网页那边的预合成永远到不了 worker
        self.hub = TTSHub(self.cfg.data_dir / "tts_cache", self.cfg.tts_version) if self.cfg.tts_token else None
        self.dp.include_router(self._router())

    # ------------------------------------------------------------ 语音预合成 + 翻译
    async def _finish_assistant_message(self, chat_id: int, msg_id: int, bubbles: list[str]) -> None:
        """Telegram / 主动消息发出去之后，后台把表情标注好，并趁闲置算力把语音预先合成好。
        翻译仍然是惰性的（用户点开网页时才生成），这里只预热语音。"""
        if not bubbles or not msg_id:
            return
        try:
            meta = await self.char.annotate(msg_id, bubbles, EXPRS)
        except Exception:
            log.exception("后台标注失败")
            return
        if self.hub is None:
            return
        items = meta.get("items") or []
        temper = meta.get("temper") or 0
        for idx, b in enumerate(bubbles):
            with contextlib.suppress(Exception):
                await self.hub.get_for(self.cfg.tts_char, b, items[idx] if idx < len(items) else None,
                                       temper, timeout=90)

    def _allowed(self, msg: Message) -> bool:
        return (msg.chat.type == ChatType.PRIVATE and msg.from_user is not None
                and msg.from_user.id in self.cfg.allowed_users)

    # ------------------------------------------------------------ routes
    def _router(self) -> Router:
        r = Router()

        @r.message(Command("id"))
        async def cmd_id(msg: Message):
            # 只在白名单为空（初次配置）时回应陌生人，之后对外完全静默
            if self._allowed(msg) or not self.cfg.allowed_users:
                await msg.answer(f"你的 user id：{msg.from_user.id}\n填进 .env 的 ALLOWED_USERS 后重启。")

        @r.message(Command("status"))
        async def cmd_status(msg: Message):
            if self._allowed(msg):
                await msg.answer("[System] 当前状态\n" + status_mod.render(await status_mod.collect(self.char, self.hub)))

        @r.message(Command("memory"))
        async def cmd_memory(msg: Message):
            if not self._allowed(msg):
                return
            cid = msg.chat.id
            facts = self.mem.facts(cid)
            lines = ["【长期事实】"] + ([f"#{i} {t}" for i, t in facts] or ["（无）"])
            lines += ["", "【对话摘要】", self.mem.get_summary(cid) or "（无）",
                      "", "【共同经历】"]
            experiences = self.mem.experiences(cid)
            lines += [f"- {text}" for _, text, _ in experiences] or ["（无）"]
            enabled, start, end, limit = self.mem.get_proactive(cid)
            lines += ["", f"【主动消息】{'开启' if enabled else '关闭'}，安静时段 {start:02d}:00–{end:02d}:00，每日上限 {limit}",
                      f"未压缩消息：{len(self.mem.recent(cid))} 条"]
            await msg.answer("\n".join(lines))

        @r.message(Command("forget"))
        async def cmd_forget(msg: Message, command: CommandObject):
            if not self._allowed(msg):
                return
            arg = (command.args or "").strip().lstrip("#")
            if not arg.isdigit():
                await msg.answer("用法：/forget <事实编号>，编号见 /memory")
                return
            ok = self.mem.remove_fact_id(msg.chat.id, int(arg))
            await msg.answer("已删除。" if ok else "没有这个编号。")

        @r.message(Command("reset"))
        async def cmd_reset(msg: Message, command: CommandObject):
            if not self._allowed(msg):
                return
            if (command.args or "").strip() != "confirm":
                await msg.answer("⚠️ 将清空全部聊天记录、摘要、长期事实和约定，无法恢复。\n"
                                 "只想去掉测试对话的话，请在服务器上用：\n"
                                 "python -m nagisa.admin exclude <起始#>-<结束#>\n"
                                 "（编号见 /export）\n\n"
                                 "确实要全部清空：/reset confirm")
                return
            self._cancel(msg.chat.id)
            self.mem.reset(msg.chat.id)
            await msg.answer("已恢复到初始状态。")

        @r.message(Command("export"))
        async def cmd_export(msg: Message):
            if not self._allowed(msg):
                return
            rows = self.mem.export_full(msg.chat.id)
            text = "\n\n".join(
                f"#{mid} [{datetime.fromtimestamp(ts, self.char.tz):%Y-%m-%d %H:%M}]"
                f"{' [已排除]' if ex else ''} "
                f"{'你' if role == 'user' else '渚'}：{c}" for mid, role, c, ts, ex in rows)
            data = (text or "（空）").encode("utf-8")
            name = f"nagisa-{datetime.now(self.char.tz):%Y%m%d-%H%M}.txt"
            await msg.answer_document(BufferedInputFile(data, name))

        @r.message(Command("exclude", "include"))
        async def cmd_exclude(msg: Message, command: CommandObject):
            """在手机上隔离测试消息。编号见 /export。改动前自动备份数据库。"""
            if not self._allowed(msg):
                return
            args = (command.args or "").split()
            ranges = []
            try:
                for a in args:
                    a = a.replace("#", "")
                    for d in "—–－〜~ー":       # 日语输入法会把 - 换成这些
                        a = a.replace(d, "-")
                    x, _, y = a.partition("-")
                    ranges.append((int(x), int(y or x)))
            except ValueError:
                ranges = []
            if not ranges:
                await msg.answer(f"[System] 用法：/{command.command} 41-44 64-69（编号见 /export）")
                return
            d = self.cfg.data_dir / "backups"
            d.mkdir(exist_ok=True)
            dest = d / f"nagisa-{datetime.now(self.char.tz):%Y%m%d-%H%M%S-%f}-{command.command}.db"
            self.mem.backup(dest)
            on = command.command == "exclude"
            n = sum(self.mem.set_excluded(msg.chat.id, a, b, on) for a, b in ranges)
            await msg.answer(f"[System] {'排除' if on else '恢复'}了 {n} 条消息，已备份到 {dest.name}。\n"
                             "若这些消息已被压进摘要，需要在服务器上执行 resummarize。")

        @r.message(Command("start"))
        async def cmd_start(msg: Message):
            if not self._allowed(msg):
                return
            if not self.mem.recent(msg.chat.id) and not self.mem.get_summary(msg.chat.id):
                # 第一次见面：让她自己打招呼
                self.mem.add(msg.chat.id, "user", "（はじめてメッセージアプリでつながった。渚から挨拶する）")
                self._schedule(msg.chat.id, delay=0.5)

        @r.message(Command("proactive"))
        async def cmd_proactive(msg: Message, command: CommandObject):
            if not self._allowed(msg):
                return
            arg = (command.args or "status").strip().lower()
            if arg in ("on", "开启", "开"):
                self.mem.set_proactive(msg.chat.id, True,
                                       self.cfg.proactive_quiet_start,
                                       self.cfg.proactive_quiet_end,
                                       self.cfg.proactive_daily_limit)
                await msg.answer("[System] 主动消息：ON")
            elif arg in ("off", "关闭", "关"):
                self.mem.set_proactive(msg.chat.id, False)
                await msg.answer("[System] 主动消息：OFF")
            elif arg.startswith("now"):
                # 立刻让她主动发一条（测试 / 录素材用）：不看安静时段和每日上限；默认发到设定的渠道
                where = arg.split()[1] if len(arg.split()) > 1 else ""
                await msg.answer("[System] 好，让她现在主动发一条……")
                asyncio.create_task(self._proactive_now(msg.chat.id, where))
            elif arg == "status":
                enabled, start, end, limit = self.mem.get_proactive(msg.chat.id)
                state = "开启" if enabled else "关闭"
                await msg.answer(f"[System] 主动消息：{state}\n安静时段：{start:02d}:00–{end:02d}:00\n每日上限：{limit}")
            else:
                await msg.answer("[System] 用法：/proactive on | off | status | now [qq|tg]")

        @r.message(Command("location"))
        async def cmd_location(msg: Message, command: CommandObject):
            if not self._allowed(msg):
                return
            arg = (command.args or "").strip()
            if not arg or arg.lower() == "status":
                loc = self.mem.get_location(msg.chat.id)
                await msg.answer(f"[System] 当前地点：{loc['name']}" if loc else "[System] 未设置地点。用法：/location 城市名 或 /location off")
                return
            if arg.lower() == "off":
                self.mem.clear_location(msg.chat.id)
                await msg.answer("[System] 已清除地点，不再获取天气。")
                return
            place = await weather_mod.geocode(arg)
            if not place:
                await msg.answer(f"[System] 没找到「{arg}」，换个写法试试（比如加上国家/省份）。")
                return
            self.mem.set_location(msg.chat.id, place["name"], place["lat"], place["lon"], place.get("tz"))
            await msg.answer(f"[System] 地点已设为：{place['name']}。如果不对，重新 /location 一次。")

        @r.message(Command("lang"))
        async def cmd_lang(msg: Message, command: CommandObject):
            if not self._allowed(msg):
                return
            args = (command.args or "").split()
            settings = self.mem.get_settings(msg.chat.id)
            if not args:
                await msg.answer(f"[System] 她的回复翻译：{settings['reply_lang']}　我发的消息翻译：{settings['user_lang']}\n"
                                  "用法：/lang reply zh|en　/lang mine ja|en|zh|off")
                return
            if len(args) == 2 and args[0] == "reply" and args[1] in ("zh", "en"):
                self.mem.set_setting(msg.chat.id, "reply_lang", args[1])
                await msg.answer(f"[System] 她的回复翻译已设为：{args[1]}")
            elif len(args) == 2 and args[0] == "mine" and args[1] in ("ja", "en", "zh", "off"):
                self.mem.set_setting(msg.chat.id, "user_lang", args[1])
                await msg.answer(f"[System] 我发的消息翻译已设为：{args[1]}")
            else:
                await msg.answer("[System] 用法：/lang reply zh|en　/lang mine ja|en|zh|off")

        @r.edited_message(F.text)
        async def on_edited(msg: Message):
            """你在 Telegram 里改了自己发的消息：同步改记录（不重新生成她的回复）。"""
            if not self._allowed(msg):
                return
            hit = self.mem.by_tg_id(msg.chat.id, msg.message_id)
            if not hit or hit[1]:            # 找不到，或者已经压进摘要了
                return
            self.mem.edit_message(msg.chat.id, hit[0], msg.text, "telegram", drop_replies=False)
            asyncio.create_task(self.char.translate_user_message(msg.chat.id, hit[0], msg.text))

        @r.message(F.text.startswith("/"))
        async def unknown_cmd(msg: Message):
            if self._allowed(msg):
                await msg.answer("命令：/status /memory /forget /export /exclude /include /proactive /location /lang /reset /id")

        @r.message()
        async def on_message(msg: Message):
            if not self._allowed(msg):
                return
            if msg.photo and self.cfg.llm_vision:
                try:
                    buf = await self.bot.download(msg.photo[-1])     # 最大尺寸（Telegram 压过，通常 ≤1280px）
                    self.char.add_user_image(msg.chat.id, buf.read(), msg.caption or "",
                                             msg.date.timestamp())
                    self._schedule(msg.chat.id)
                    return
                except Exception:
                    log.exception("图片下载/保存失败，退回文字描述")
            content = _describe(msg)
            if content is None:
                return
            uid = self.mem.add(msg.chat.id, "user", content, msg.date.timestamp(), tg_msg_id=msg.message_id)
            self.mem.set_state(msg.chat.id, "seen_tg", 1.0)
            if msg.text:    # 纯文字才翻译；贴图/图片等描述性文本不翻译
                asyncio.create_task(self.char.translate_user_message(msg.chat.id, uid, content))
            self._schedule(msg.chat.id)

        return r

    # ------------------------------------------------------------ reply loop
    def _schedule(self, chat_id: int, delay: float | None = None) -> None:
        """防抖：用户连发几条时，等停下来再一起回复。"""
        self._cancel(chat_id)
        d = self.cfg.debounce_seconds if delay is None else delay
        self._timers[chat_id] = asyncio.create_task(self._run(chat_id, d))

    def _cancel(self, chat_id: int) -> None:
        t = self._timers.pop(chat_id, None)
        if t and not t.done():
            t.cancel()

    async def _run(self, chat_id: int, delay: float) -> None:
        await asyncio.sleep(delay)
        lock = self.char.lock(chat_id)
        # 拿到锁之后，这个任务就不再受防抖取消影响，避免回复发一半被打断
        self._timers.pop(chat_id, None)
        async with lock:
            rounds = 0
            while self.mem.has_unanswered(chat_id) and rounds < 3:
                rounds += 1
                try:
                    async with _typing(self.bot, chat_id):
                        msg_id, bubbles = await self.char.reply_full(chat_id)
                except Exception as exc:
                    log.exception("生成失败")
                    await self.bot.send_message(chat_id, f"⚠️ 生成失败：{str(exc)[:300]}")
                    return
                await self._send_bubbles(chat_id, bubbles)
                asyncio.create_task(self._finish_assistant_message(chat_id, msg_id, bubbles))
        with contextlib.suppress(Exception):
            await self.char.maintain(chat_id)

    def _proactive_targets(self, chat_id: int, where: str = "") -> list[str]:
        """主动消息发到哪些渠道。both（默认）：两边都发；auto：只发你最近说过话的那边。QQ 没连上就只发 Telegram。"""
        qq = getattr(self.char, "qq", None)
        if qq is None or not qq.online or chat_id != self.cfg.qq_chat_id:
            return ["telegram"]
        ch = {"tg": "telegram"}.get(where, where) or self.cfg.proactive_channel
        if ch in ("qq", "telegram"):
            return [ch]
        if ch == "auto":
            newer_qq = self.mem.get_state(chat_id, "seen_qq")[1] > self.mem.get_state(chat_id, "seen_tg")[1]
            return ["qq" if newer_qq else "telegram"]
        return ["telegram", "qq"]

    async def _deliver_proactive(self, chat_id: int, msg_id: int, bubbles: list[str], where: str = "") -> None:
        """同一条主动消息发到各渠道；一边失败不影响另一边，全部失败才算失败。"""
        targets = self._proactive_targets(chat_id, where)
        results = await asyncio.gather(
            *(self.char.qq.send_bubbles(msg_id, bubbles) if t == "qq" else self._send_bubbles(chat_id, bubbles)
              for t in targets), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        for t, r in zip(targets, results):
            if isinstance(r, BaseException):
                log.error("主动消息发到 %s 失败：%r", t, r)
            else:
                log.info("主动消息已发到 %s", t)
        if len(errors) == len(targets):
            raise errors[0]

    async def _send_bubbles(self, chat_id: int, bubbles: list[str]) -> None:
        for i, b in enumerate(bubbles):
            if i > 0:
                # 模拟打字：按长度停顿，带一点随机
                await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
                await asyncio.sleep(min(3.5, 0.6 + len(b) * 0.06) * random.uniform(0.8, 1.2))
            await self.bot.send_message(chat_id, b)

    async def run(self) -> None:
        me = await self.bot.get_me()
        log.info("以 @%s 启动，白名单：%s", me.username, self.cfg.allowed_users or "（空，仅响应 /id）")
        self._proactive_task = asyncio.create_task(self._proactive_loop())
        qq_watch = asyncio.create_task(self._watch_qq()) if getattr(self.char, "qq", None) else None
        web_runner = None
        if self.cfg.web_enabled:
            from .web import start_web
            web_runner = await start_web(self.char, self.hub)
        try:
            await self.dp.start_polling(self.bot, allowed_updates=["message", "edited_message"])
        finally:
            if web_runner is not None:
                await web_runner.cleanup()
            if qq_watch:
                qq_watch.cancel()
            if self._proactive_task:
                self._proactive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._proactive_task

    async def _watch_qq(self, interval: float = 60, grace: int = 5) -> None:
        """QQ 掉线超过 grace 次检查就在 Telegram 提醒一次（多半是被腾讯踢下线、要重新扫码），恢复后再说一声。"""
        missed, warned = 0, False
        while True:
            await asyncio.sleep(interval)
            text = ""
            if self.char.qq.online:
                missed = 0
                if warned:
                    text = "[System] QQ 已恢复连接。"
            else:
                missed += 1
                if missed >= grace and not warned:
                    text = "[System] QQ 掉线了，可能需要给 NapCat 重新扫码登录。恢复前主动消息只发 Telegram。"
            if text:
                try:
                    await self.bot.send_message(self.cfg.qq_chat_id, text)
                    warned = not warned
                except Exception as exc:
                    log.warning("QQ 状态提醒发送失败：%r", exc)

    async def _proactive_now(self, chat_id: int, where: str = "") -> None:
        """手动触发一条主动消息：跳过时间和次数限制，但照常记入记忆。"""
        try:
            async with self.char.lock(chat_id):
                topic = self.char.pick_proactive_topic(chat_id)
                bubbles = await self.char.proactive_message(chat_id, topic)
                if not bubbles:
                    return
                content = "\n\n".join(bubbles)
                msg_id = self.mem.add(chat_id, "assistant", content, bubbles=len(bubbles))
                await self._deliver_proactive(chat_id, msg_id, bubbles, where)
                self.mem.add_daily_event(chat_id, datetime.now(self.char.tz).date().isoformat(),
                                         "proactive", content, "proactive", msg_id)
            asyncio.create_task(self._finish_assistant_message(chat_id, msg_id, bubbles))
        except Exception:
            log.exception("手动主动消息失败")

    async def _proactive_loop(self) -> None:
        """Low-frequency, persisted scheduler. Disabled per user by default."""
        while True:
            await asyncio.sleep(self.cfg.proactive_interval_seconds)
            for chat_id in self.mem.proactive_chats():
                if chat_id not in self.cfg.allowed_users:
                    continue
                with contextlib.suppress(Exception):
                    await self._maybe_proactive(chat_id)

    async def _maybe_proactive(self, chat_id: int) -> None:
        enabled, quiet_start, quiet_end, daily_limit = self.mem.get_proactive(chat_id)
        if not enabled or daily_limit <= 0:
            return
        now = datetime.now(self.char.tz)
        in_quiet = ((quiet_start <= now.hour < quiet_end) if quiet_start < quiet_end
                    else (now.hour >= quiet_start or now.hour < quiet_end))
        if in_quiet:
            return
        if self.mem.proactive_count(chat_id, f"daily:{now:%Y-%m-%d}") >= daily_limit:
            return
        last = self.mem.last_ts(chat_id)
        if last and time.time() - last < 12 * 3600:
            return
        event_key = f"daily:{now:%Y-%m-%d}:{now.hour // 6}"
        if not self.mem.claim_proactive(chat_id, event_key):
            return
        followup = self.mem.due_followup(chat_id)
        try:
            if followup:
                topic = "followup"
                bubbles = await self.char.followup_message(chat_id, followup)
            else:
                topic = self.char.pick_proactive_topic(chat_id)
                self.mem.set_proactive_topic(chat_id, event_key, topic)
                bubbles = await self.char.proactive_message(chat_id, topic)
            content = "\n\n".join(bubbles)
            enabled_now, *_ = self.mem.get_proactive(chat_id)
            if not enabled_now or not bubbles:
                self.mem.finish_proactive(chat_id, event_key, content, False)
                return
            # 和普通回复走同一个发送器：按气泡发，带打字间隔。发到哪些渠道见 _proactive_targets
            msg_id = self.mem.add(chat_id, "assistant", content, bubbles=len(bubbles))
            await self._deliver_proactive(chat_id, msg_id, bubbles)
            self.mem.add_daily_event(chat_id, datetime.now(self.char.tz).date().isoformat(),
                                     "proactive", content, "proactive", msg_id)
            self.mem.finish_proactive(chat_id, event_key, content, True)
            asyncio.create_task(self._finish_assistant_message(chat_id, msg_id, bubbles))
            if followup:
                self.mem.mark_followup(followup["id"], "asked", next_due_at=time.time() + 24 * 3600)
        except Exception as exc:
            self.mem.finish_proactive(chat_id, event_key, str(exc)[:200], False)
            log.exception("主动消息失败")


@contextlib.asynccontextmanager
async def _typing(bot: Bot, chat_id: int):
    """生成期间持续显示「正在输入」（Telegram 的状态 5 秒后自动消失）。"""
    async def loop():
        while True:
            with contextlib.suppress(Exception):
                await bot.send_chat_action(chat_id, ChatAction.TYPING)
            await asyncio.sleep(4)
    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()


def _describe(msg: Message) -> str | None:
    """把非文字消息转成她能理解的描述。目前不接视觉/语音识别。"""
    if msg.text:
        return msg.text
    cap = f" {msg.caption}" if msg.caption else ""
    if msg.sticker:
        return f"[スタンプ {msg.sticker.emoji or ''}]"
    if msg.photo:
        return f"[写真]{cap}"
    if msg.voice or msg.audio:
        return "[ボイスメッセージ（渚には聞けない）]"
    if msg.video or msg.video_note or msg.animation:
        return f"[動画]{cap}"
    if msg.document:
        return f"[ファイル]{cap}"
    if msg.location:
        return "[位置情報]"
    return None
