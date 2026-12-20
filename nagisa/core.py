"""角色核心：组装 prompt、调用 LLM、整理回复、维护记忆。与前端（Telegram/桌面）无关。

v2.1.1（程序层修复，人格 prompt 未改动）：
- 历史消息带日期分隔，摘要/事实/日常事件全部使用绝对日期
- 日常事件在压缩前抽取并持久化，带来源（conversation/proactive）和消息 id
- 气泡：动态提示最近回复的气泡分布，消除对历史双气泡的模仿；不做随机拆句
- 演剧时间线由 timeline.json 驱动（可选）；关系等级按活跃天数计算
- 测试消息可标记为 excluded，不进上下文、不进摘要
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .config import Config
from .llm import LLM, Msg
from .memory import Memory
from . import weather as weather_mod

log = logging.getLogger(__name__)

EXPRS = ["normal", "smile", "happy", "shy", "worried", "sad", "serious", "surprised", "angry"]

_LANG_NAMES = {"zh": "簡体字中国語", "en": "英語", "ja": "日本語", "off": None}

TEMPER_MAX = 3.0
TEMPER_DECAY_SEC = 20 * 60      # 不再踩雷时，每 20 分钟消 1 级
IMAGE_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"RIFF": "image/webp"}
IMAGE_MAX_BYTES = 4 * 1024 * 1024

MAX_BUBBLES = 6
WEEKDAYS = "月火水木金土日"

# 主动消息的话题类别（只是类别，具体内容由人格 prompt 决定）
PROACTIVE_TOPICS = {
    "drama": "演劇部の練習や準備で今日あった小さなこと",
    "bakery": "古河パンや店の手伝いのこと",
    "family": "家族（秋生・早苗）とのちょっとしたやりとり",
    "commute": "坂道や帰り道で見かけたもの",
    "weather": "今日の天気や季節の変化",
    "promise": "ユーザーとの約束や、前に話した話題の続き",
    "small_fail": "今日の小さな失敗や、少しうれしかったこと",
}


class Character:
    def __init__(self, cfg: Config, llm: LLM, memory: Memory):
        self.cfg = cfg
        self.llm = llm
        # 辅助调用（翻译/表情/评分/摘要）可以走另一家：例如主对话 Gemini、辅助 DeepSeek
        self.aux = (LLM(cfg.llm_aux_provider, cfg.llm_aux_base_url, cfg.llm_aux_api_key, cfg.llm_proxy)
                    if cfg.llm_aux_provider else llm)
        self.mem = memory
        self.tz = ZoneInfo(cfg.timezone)
        p = cfg.prompts_dir

        def read(preferred: str, legacy: str) -> str:
            path = p / preferred
            if not path.is_file():
                path = p / legacy
            return path.read_text("utf-8")

        topics_file = p / "proactive_topics.json"
        self.topics = (json.loads(topics_file.read_text("utf-8")) if topics_file.is_file()
                       else dict(PROACTIVE_TOPICS))
        self.static_prompt = "\n\n".join([
            "## システム上の基本規則\n"
            "安全、正確さ、ユーザーの意思とプライバシーを優先する。"
            "保存された事実と推測を混同しない。知らないことは知らないと言う。",
            "## Persona\n" + read("persona_v2_1.md", "persona_v2.md"),
            "## Canon\n" + read("canon_v2_1.md", "canon_v2.md"),
            "## Relationship\n" + read("relationship_v2_1.md", "relationship.md"),
            "## Agency\n" + read("agency_v2_1.md", "agency.md"),
        ])
        self.summarize_tpl = read("summarize_v2_1.md", "summarize_v2.md")
        self.facts_tpl = (p / "facts.md").read_text("utf-8")
        self.timeline = _load_timeline(p / "timeline.json")
        self._locks: dict[int, "asyncio.Lock"] = {}

    def lock(self, chat_id: int) -> "asyncio.Lock":
        """Telegram 和网页共用：同一个聊天同一时间只生成一条回复。"""
        import asyncio
        return self._locks.setdefault(chat_id, asyncio.Lock())

    # ------------------------------------------------------------ time helpers
    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.tz)

    def _today(self) -> date:
        return datetime.now(self.tz).date()

    # ------------------------------------------------------------ reply
    async def reply(self, chat_id: int, user_hint: str = "") -> list[str]:
        """基于当前记忆生成一次回复，返回气泡列表，并把回复写入记忆。"""
        _, bubbles = await self.reply_full(chat_id)
        return bubbles

    async def reply_full(self, chat_id: int) -> tuple[int, list[str]]:
        """同 reply，但同时返回回复写入后的消息 id（网页要用它挂翻译和表情）。"""
        rows = self.mem.recent(chat_id)
        if not rows:
            return 0, []
        seen_upto = rows[-1].id
        history = self._history(rows)
        dynamic = self._dynamic_prompt(chat_id, rows)

        raw = await self.llm.chat(
            model=self.cfg.llm_model,
            system_static=self.static_prompt,
            system_dynamic=dynamic,
            messages=history,
            max_tokens=self.cfg.llm_max_tokens,
            temperature=self.cfg.llm_temperature,
        )
        bubbles = postprocess(raw) or ["…"]
        msg_id = self.mem.add_reply(chat_id, seen_upto, "\n\n".join(bubbles), bubbles=len(bubbles))
        if self.cfg.temper_enabled:
            start = _latest_user_run_index(rows)
            user_text = "" if start is None else "\n".join(
                r.content for r in rows[start:] if r.role == "user")
            self._rating = asyncio.create_task(self.rate_offense(chat_id, user_text, bubbles))
        asyncio.create_task(self._refresh_weather(chat_id))
        return msg_id, bubbles

    def undo_last_rating(self, chat_id: int) -> None:
        """用户改了最近一轮的消息：撤回那一轮的踩雷评分，按新内容重新评。"""
        rating = getattr(self, "_rating", None)
        if rating and not rating.done():
            rating.cancel()
        prev, _ = self.mem.get_state(chat_id, "temper_prev")
        self.mem.set_state(chat_id, "temper", prev)

    # ------------------------------------------------------------ 苛立ち（踩雷累积）
    def temper(self, chat_id: int) -> float:
        value, ts = self.mem.get_state(chat_id, "temper")
        if value <= 0:
            return 0.0
        return max(0.0, value - (time.time() - ts) / TEMPER_DECAY_SEC)

    async def rate_offense(self, chat_id: int, user_text: str, bubbles: list[str]) -> int:
        """回复之后再评一次：用户刚才那句踩雷有多重（0–3）。结果只影响之后的回复。
        用和主对话相同的人格前缀 → 命中 DeepSeek 前缀缓存，几乎不花钱。"""
        if not user_text.strip():
            return 0
        prompt = _OFFENSE_TPL.replace("{user}", user_text[:800]).replace(
            "{reply}", "\n".join(bubbles)[:800])
        level = 0
        try:
            raw = await self.aux.chat(
                model=self.cfg.llm_aux_model,
                system_static=self.static_prompt,
                system_dynamic="（ここからは会話ではなく判定タスク。JSON だけを出力する。）",
                messages=[Msg("user", prompt)], max_tokens=60, temperature=0.0)
            level = int(_json_obj(raw).get("level", 0))
        except Exception:
            log.exception("踩雷评级失败")
            return 0
        level = min(3, max(0, level))
        now = self.temper(chat_id)
        new = max(0.0, now - 0.5) if level == 0 else min(TEMPER_MAX, now + level)
        self.mem.set_state(chat_id, "temper_prev", now)   # 编辑消息时用来撤回这一轮的评分
        self.mem.set_state(chat_id, "temper", new)
        log.info("苛立ち %.1f → %.1f（本次 %d）", now, new, level)
        return level

    # ------------------------------------------------------------ 天気（ユーザーが設定した場所）
    async def _refresh_weather(self, chat_id: int) -> None:
        loc = self.mem.get_location(chat_id)
        if not loc:
            return
        tz = loc.get("tz") or self.cfg.timezone
        try:
            today = datetime.now(ZoneInfo(tz)).date().isoformat()
        except Exception:
            today = self._today().isoformat()
        if self.mem.get_weather_cache(chat_id, today):
            return
        try:
            data = await weather_mod.fetch_today(loc["lat"], loc["lon"], tz)
        except Exception:
            log.exception("天気取得失败")
            return
        if data:
            self.mem.set_weather_cache(chat_id, today, data)

    def _weather_line(self, chat_id: int) -> str:
        loc = self.mem.get_location(chat_id)
        if not loc:
            return ""
        tz = loc.get("tz") or self.cfg.timezone
        try:
            today = datetime.now(ZoneInfo(tz)).date().isoformat()
        except Exception:
            today = self._today().isoformat()
        w = self.mem.get_weather_cache(chat_id, today)
        if not w:
            return ""
        extra = f"、降水確率{w['precip_prob']}%" if w.get("precip_prob") is not None else ""
        return (f"- ユーザーの今いる場所（{loc['name']}）の今日の天気：{w['condition']}、"
                f"最高{w['temp_max']}℃・最低{w['temp_min']}℃{extra}。"
                "自然に話に出してもいいし、出さなくてもいい。毎回天気の話で返信を始めない。")

    # ------------------------------------------------------------ 心配事フォローアップ
    async def followup_message(self, chat_id: int, followup: dict) -> list[str]:
        dynamic = self._dynamic_prompt(chat_id, self.mem.recent(chat_id)) + (
            "\n\n## 今回の自発メッセージ（フォローアップ）\n"
            f"これはユーザーへの返信ではなく、{self.cfg.char_short}が自分から送るメッセージ。"
            f"少し前にユーザーが話していたこと：「{followup['text']}」。"
            "それについて、それとなく様子を聞く。深刻に蒸し返さない。説教しない。"
            "相手が話したくなさそうな流れになったら、それ以上掘り下げない。"
            "食事や体調を気遣う挨拶から始めない。返信を強要しない。毎回質問で終わらせない。"
            "送る理由がなければ空文字だけを返す。"
        )
        raw = await self.llm.chat(
            model=self.cfg.llm_model,
            system_static=self.static_prompt,
            system_dynamic=dynamic,
            messages=[Msg("user", "（自発メッセージを検討する）")],
            max_tokens=min(self.cfg.llm_max_tokens, 300),
            temperature=self.cfg.llm_temperature,
        )
        return postprocess(raw)

    # ------------------------------------------------------------ 图片
    def add_user_image(self, chat_id: int, data: bytes, caption: str = "",
                       ts: float | None = None) -> int:
        """保存用户发来的图片，作为一条用户消息记入历史。不支持的格式抛 ValueError。"""
        mime = next((m for sig, m in IMAGE_TYPES.items() if data.startswith(sig)), None)
        if not mime or len(data) > IMAGE_MAX_BYTES:
            raise ValueError("unsupported image")
        folder = self.cfg.data_dir / "images"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000)}.{mime.split('/')[1]}"
        (folder / name).write_bytes(data)
        text = "［写真を送った］" + (f"\n{caption.strip()}" if caption.strip() else "")
        return self.mem.add(chat_id, "user", text, ts, image=name)

    # ------------------------------------------------------------ 网页：翻译 + 表情
    async def annotate(self, msg_id: int, bubbles: list[str], exprs: list[str], keep: dict | None = None) -> dict:
        """一次辅助调用：每个气泡的译文 + 表情标签。失败时返回只有表情的兜底结果。
        译文语言取该 chat 的 reply_lang 设置（默认中文）。"""
        chat_id = self.mem.chat_of(msg_id)
        lang = self.mem.get_settings(chat_id).get("reply_lang", "zh") if chat_id else "zh"
        lang_name = _LANG_NAMES.get(lang) or _LANG_NAMES["zh"]
        allowed = exprs or ["normal"]
        listing = "\n".join(f"{i + 1}. {b}" for i, b in enumerate(bubbles))
        prompt = (_ANNOTATE_TPL.replace("{char_name}", self.cfg.char_name).replace("{tone}", self.cfg.char_tone)
                  .replace("{exprs}", " / ".join(allowed))
                  .replace("{bubbles}", listing).replace("{lang}", lang_name))
        items = []
        for attempt in range(2):                      # 译文还是日文（模型偷懒照抄）就再试一次
            try:
                raw = await self.aux.chat(
                    model=self.cfg.llm_aux_model,
                    system_static="あなたは JSON だけを出力する翻訳・注釈ツールです。",
                    system_dynamic="",
                    messages=[Msg("user", prompt + (_STRICT.replace("{lang}", lang_name) if attempt else ""))],
                    max_tokens=1000, temperature=0.2,
                )
                items = []
                for it in _json_obj(raw).get("items", [])[: len(bubbles)]:
                    if not isinstance(it, dict):
                        continue
                    expr = it.get("expr") if it.get("expr") in allowed else "normal"
                    item = {"t": str(it.get("t", "")).strip()[:500], "expr": expr}
                    segs = _parse_segs(bubbles[len(items)], it.get("segs"), allowed, expr)
                    if segs:
                        item["segs"] = segs
                    items.append(item)
            except Exception:
                log.exception("翻译/表情标注失败")
            if not any(_untranslated(b, it["t"], lang) for b, it in zip(bubbles, items)):
                break
        for b, it in zip(bubbles, items):
            if _untranslated(b, it["t"], lang):
                it["t"] = ""                          # 宁可留空，也不把日文原文当译文显示
        while len(items) < len(bubbles):
            items.append({"t": "", "expr": items[-1]["expr"] if items else "normal"})
        if keep and keep.get("items"):              # 只换翻译语言：表情和句中切换点保持原样，立绘和语音不会变
            for it, old in zip(items, keep["items"]):
                it["expr"] = old.get("expr", it["expr"])
                if old.get("segs"):
                    it["segs"] = old["segs"]
                else:
                    it.pop("segs", None)
        data = {"items": items, "lang": lang}
        if self.cfg.temper_enabled:
            rating = getattr(self, "_rating", None)
            if rating and not rating.done():          # 让本轮踩雷也算进表情/语音，最多等 4 秒
                try:
                    await asyncio.wait_for(asyncio.shield(rating), 4)
                except Exception:
                    pass
            data["temper"] = round(self.temper(chat_id))
        self.mem.set_meta(msg_id, data)
        return data

    async def translate_user_message(self, chat_id: int, msg_id: int, text: str) -> dict | None:
        """按该 chat 的 user_lang 设置，惰性翻译用户自己发的消息（off 则不翻）。"""
        settings = self.mem.get_settings(chat_id)
        lang = settings.get("user_lang", "off")
        lang_name = _LANG_NAMES.get(lang)
        if not lang_name or not text.strip():
            return None
        prompt = (f"以下はユーザーがチャットで送った文です。自然な{lang_name}に翻訳してください。"
                  f"説明や注釈は付けない。JSON だけを出力：{{\"t\": \"...\"}}\n\n【文】\n{text[:800]}")
        t = ""
        for attempt in range(2):
            try:
                raw = await self.aux.chat(
                    model=self.cfg.llm_aux_model,
                    system_static="あなたは JSON だけを出力する翻訳ツールです。",
                    system_dynamic="",
                    messages=[Msg("user", prompt + (_STRICT.replace("{lang}", lang_name) if attempt else ""))],
                    max_tokens=400, temperature=0.2,
                )
                t = str(_json_obj(raw).get("t", "")).strip()[:800]
            except Exception:
                log.exception("用户消息翻译失败")
                return None
            if t and t.strip() != text.strip():
                break
        if not t or t.strip() == text.strip():
            return None
        data = {"t": t, "lang": lang}
        self.mem.set_meta(msg_id, data)
        return data

    def _history(self, rows) -> list[Msg]:
        """把消息转成 LLM 历史；日期变化处插入日期标记，让模型知道「哪一天说的」。"""
        out: list[Msg] = []
        prev_day: date | None = None
        for r in rows:
            d = self._local(r.ts).date()
            content = r.content
            if d != prev_day:
                content = f"{_day_marker(d)}\n{content}"
                prev_day = d
            out.append(Msg(r.role, content))
        if self.cfg.llm_vision:
            start = _latest_user_run_index(rows)
            if start is not None:
                files = self.mem.images_for([r.id for r in rows[start:]])
                for i, r in enumerate(rows[start:], start):
                    f = files.get(r.id)
                    path = self.cfg.data_dir / "images" / f if f else None
                    if path and path.is_file():
                        data = path.read_bytes()
                        mime = next((m for sig, m in IMAGE_TYPES.items() if data.startswith(sig)),
                                    "image/jpeg")
                        out[i].images = [(mime, base64.b64encode(data).decode())]
        return out

    def _dynamic_prompt(self, chat_id: int, rows) -> str:
        now = datetime.now(self.tz)
        today = now.date()
        parts = [
            "## いまの状況",
            f"- 現在時刻：{_fmt_day(today)} {now:%H:%M}",
            "- 会話履歴の〔日付〕は、その日のやりとりの始まりを示す。"
            "〔日付〕が今日でない発言の「今日」「さっき」は、その日のことであって今日のことではない。"
            "返信に〔日付〕は書かない。",
        ]
        first_new = _first_of_latest_user_run(rows)
        prev = self.mem.last_ts(chat_id, before_id=first_new) if first_new is not None else None
        if prev:
            parts.append(f"- 前回のやりとりから：{_humanize(time.time() - prev)}"
                         f"（前回は{_fmt_day(self._local(prev).date())}）")
        elif first_new is not None and not self.mem.get_summary(chat_id):
            parts.append("- これがユーザーとの最初のやりとり")
        if self.cfg.temper_enabled:
            t = round(self.temper(chat_id))
            if t >= 1:
                parts.append(f"- あなたの現在の苛立ち：Lv{t}/3（ここまでの積み重ね。Persona の怒りの段階に従う。"
                             "今回のメッセージが謝罪や話題転換でも、Lv が高いうちは一瞬で上機嫌には戻らない）")
        weather_line = self._weather_line(chat_id)
        if weather_line:
            parts.append(weather_line)

        facts = self.mem.facts(chat_id)
        if facts:
            parts.append("\n## ユーザーについて覚えていること（本人が話したこと）")
            parts += [f"- {t}" for _, t in facts]

        summary = self.mem.get_summary(chat_id)
        if summary:
            parts.append("\n## これまでの会話のまとめ（日付は絶対日付）")
            parts.append(summary)

        parts.append(f"\n## ユーザーとの関係\n- {self._relationship(chat_id)}")
        _, notes = self.mem.relationship(chat_id)
        if notes:
            parts.append(f"- メモ：{notes}")

        experiences = self.mem.experiences(chat_id)
        if experiences:
            parts.append("\n## 積み重なった経験")
            parts += [f"- {'共同体験' if kind == 'shared' else self.cfg.char_short + 'の日常'}"
                      f"（{_fmt_day(self._local(ts).date())}）：{text}"
                      for kind, text, ts in experiences]

        timeline = self._timeline_section(today)
        if timeline:
            parts.append(timeline)

        days = [(today - timedelta(days=1)).isoformat(), today.isoformat()]
        daily = self.mem.daily_events_full(chat_id, days)
        if daily:
            parts.append(f"\n## {self.cfg.char_short}が実際に話した最近の日常（同じ日の内容は変えない）")
            for day, _kind, text, source, _mid in daily:
                label = "今日" if day == today.isoformat() else "昨日"
                via = "（自分から送ったメッセージ）" if source == "proactive" else ""
                parts.append(f"- {label} {_fmt_day(date.fromisoformat(day))}{via}：{text}")

        parts.append("\n## 返信のしかた")
        parts.append(
            "チャットのメッセージとして返す。吹き出しを分けるときは空行で区切る。"
            "地の文・ト書き・Markdown は書かない。")
        parts.append(self._bubble_hint(chat_id, rows))
        return "\n".join(p for p in parts if p)

    def _bubble_hint(self, chat_id: int, rows) -> str:
        """历史里的气泡数会被模型模仿。把最近的分布摆出来，并按这次输入给出合适范围。"""
        counts = self.mem.recent_bubble_counts(chat_id, 6)
        lines = []
        if len(counts) >= 4:
            lines.append(f"- 直近の返信の吹き出し数：{'、'.join(map(str, counts))}")
            if len(set(counts)) == 1:
                lines.append(f"- 最近ずっと{counts[0]}つに分けている。これは癖になっているだけなので、"
                             f"今回は内容に合わせて{counts[0]}以外の数を選ぶ。")
        last_user = next((r.content for r in reversed(rows) if r.role == "user"), "")
        if len(last_user.strip()) <= 6:
            lines.append("- 今回のユーザーの発言は短い。返事も1つの短い吹き出しで十分なことが多い。")
        return "\n".join(lines)

    def _relationship(self, chat_id: int) -> str:
        days = {self._local(ts).date() for ts in self.mem.active_timestamps(chat_id)}
        level = _relationship_level(len(days))
        self.mem.set_relationship(chat_id, level, self.mem.relationship(chat_id)[1])
        return f"{level}（話した日数：{len(days)}日）"

    def _timeline_section(self, today: date) -> str:
        tl = self.timeline
        if not tl:
            return ""
        lines = ["\n## 演劇部の現在地（固定。日によって段階を前後させない）"]
        if tl.get("stage"):
            lines.append(f"- 現在の段階：{tl['stage']}")
        for x in tl.get("done", []):
            lines.append(f"- すでに済んだこと：{x}")
        for x in tl.get("not_yet", []):
            lines.append(f"- まだ起きていないこと：{x}")
        practice = _practice_for(tl, today)
        if practice:
            lines.append(f"- 今の練習の状態：{practice}")
        return "\n".join(lines)

    # ------------------------------------------------------------ memory upkeep
    async def maintain(self, chat_id: int) -> None:
        """未摘要消息过多时：先抽取渚说过的日常（防止压缩后遗忘），再压摘要、抽事实。"""
        rows = self.mem.recent(chat_id)
        if len(rows) <= self.cfg.summarize_threshold:
            return
        batch = rows[: self.cfg.summarize_batch]
        while batch and batch[-1].role != "assistant" and len(batch) < len(rows) - 2:
            batch.append(rows[len(batch)])
        transcript = self._transcript(batch)
        today = _fmt_day(self._today())

        try:
            daily_raw = await self.aux.chat(
                model=self.cfg.llm_aux_model,
                system_static="あなたは JSON だけを出力する抽出器です。",
                system_dynamic="",
                messages=[Msg("user", _DAILY_TPL.replace("{transcript}", transcript).replace("{name}", self.cfg.char_name).replace("{short}", self.cfg.char_short))],
                max_tokens=800, temperature=0.0,
            )
            summary = await self.aux.chat(
                model=self.cfg.llm_aux_model,
                system_static="あなたは正確で簡潔な記録係です。",
                system_dynamic="",
                messages=[Msg("user", _fill(self.summarize_tpl,
                    previous_summary=self.mem.get_summary(chat_id) or "（なし）",
                    transcript=transcript) + _SUMMARY_RULES.replace("{today}", today).replace("{short}", self.cfg.char_short))],
                max_tokens=1600, temperature=0.2,
            )
            known = self.mem.facts(chat_id)
            facts_raw = await self.aux.chat(
                model=self.cfg.llm_aux_model,
                system_static="あなたは JSON だけを出力する抽出器です。",
                system_dynamic="",
                messages=[Msg("user", _fill(self.facts_tpl,
                    known_facts="\n".join(f"- {t}" for _, t in known) or "（なし）",
                    transcript=transcript) + _FACT_RULES.replace("{today}", today))],
                max_tokens=600, temperature=0.0,
            )
            worry_raw = await self.aux.chat(
                model=self.cfg.llm_aux_model,
                system_static="あなたは JSON だけを出力する抽出器です。",
                system_dynamic="",
                messages=[Msg("user", _WORRY_TPL.replace("{transcript}", transcript))],
                max_tokens=400, temperature=0.0,
            )
        except Exception:
            log.exception("记忆整理失败，下次再试")
            return

        by_id = {r.id: r for r in batch}
        for item in _parse_daily(daily_raw):
            r = by_id.get(item["msg"])
            if r is None or r.role != "assistant":
                continue   # 只记录渚自己说过的话，日期取消息时间戳，不信模型给的日期
            self.mem.add_daily_event(chat_id, self._local(r.ts).date().isoformat(),
                                     "said", item["text"], "conversation", r.id)

        summary = summary.strip()
        if summary and _looks_truncated(summary):
            # 被 max_tokens 截断的摘要会丢掉后半段记忆：不覆盖旧摘要，也不标记压缩，下次重试
            log.warning("摘要疑似被截断（结尾：%r），本次放弃", summary[-20:])
            return
        if summary:
            self.mem.set_summary(chat_id, _strip_relative_warning(summary))
        for t in _parse_facts(facts_raw, "remove"):
            self.mem.remove_fact_text(chat_id, t)
        existing = {t for _, t in self.mem.facts(chat_id)}
        for t in _parse_facts(facts_raw, "add"):
            if t not in existing:
                self.mem.add_fact(chat_id, t)
        self.mem.mark_summarized(chat_id, batch[-1].id)
        log.info("chat %s: 压缩了 %d 条消息", chat_id, len(batch))
        for w in _parse_worries(worry_raw):
            delay = random.uniform(18, 30) * 3600 if w["severity"] == "small" else random.uniform(48, 72) * 3600
            self.mem.add_followup(chat_id, w["text"], time.time() + delay)

    def _transcript(self, rows) -> str:
        return "\n".join(
            f"[#{r.id} {self._local(r.ts):%Y-%m-%d}（{WEEKDAYS[self._local(r.ts).weekday()]}）"
            f"{self._local(r.ts):%H:%M}] {'ユーザー' if r.role == 'user' else self.cfg.char_short}：{r.content}"
            for r in rows)

    # ------------------------------------------------------------ proactive
    def pick_proactive_topic(self, chat_id: int) -> str:
        recent = set(self.mem.recent_proactive_topics(chat_id, 3))
        pool = [k for k in self.topics if k not in recent] or list(self.topics)
        if "promise" in pool and not self.mem.facts(chat_id):
            pool.remove("promise")
        return random.choice(pool or list(self.topics))

    async def proactive_message(self, chat_id: int, topic: str) -> list[str]:
        """生成一次低频主动消息，返回气泡列表（空列表 = 这次不发）。调度和权限在 bot.py。"""
        dynamic = self._dynamic_prompt(chat_id, self.mem.recent(chat_id)) + (
            "\n\n## 今回の自発メッセージ\n"
            f"これはユーザーへの返信ではなく、{self.cfg.char_short}が自分から送るメッセージ。"
            f"話題のきっかけ：{self.topics.get(topic, '今日の小さな出来事')}。"
            "上の「最近の日常」や会話と矛盾させない。食事や体調を気遣う挨拶から始めない。"
            "返信を求めない。罪悪感を与えない。毎回質問で終わらせない。"
            "送る理由がなければ空文字だけを返す。"
        )
        raw = await self.llm.chat(
            model=self.cfg.llm_model,
            system_static=self.static_prompt,
            system_dynamic=dynamic,
            messages=[Msg("user", "（自発メッセージを検討する）")],
            max_tokens=min(self.cfg.llm_max_tokens, 300),
            temperature=self.cfg.llm_temperature,
        )
        return postprocess(raw)


# ------------------------------------------------------------ prompts (程序层附加规则)
_SUMMARY_RULES = """

## 日付の規則（必ず守る）
- 今日は {today}。会話の各行の [#番号 日付 時刻] が、その発言の日付。
- 要約の中で「今日」「昨日」「明日」「来週」「さっき」などの相対表現を使わない。必ず「11/01」「2026-11-07」のような絶対日付に直す。
- {short}がその日の出来事として話した日常は、日付を付けて書く。
- 3日以上前の、その後話題にならなかった一日限りの日常は要約から落とす。
- 約束は、話された日付を基準に絶対日付へ換算して書く。換算できないときは「日付未確定」と書く。
"""

_FACT_RULES = """

## 日付の規則
- 今日は {today}。会話の各行の [#番号 日付] がその発言の日付。
- 予定・約束は、発言日を基準に絶対日付（例：2026-11-07）へ換算して書く。換算できない・曖昧なら「（日付未確定）」を付ける。
- 「来週」「明日」など相対表現のまま保存しない。
- すでに覚えている事実に相対表現（来週・明日など）が含まれていれば、その文言をそのまま remove に入れ、絶対日付に直したものを add に入れる。
"""

_OFFENSE_TPL = """直前のユーザーの発言が、あなた（このキャラクター）の地雷をどれくらい踏んだかを判定する。
Persona に書かれた「本気で怒る対象」「笑って流す冗談」の区別に従うこと。キャラクターの返事も参考にする。

0 = 地雷なし（普通の会話、軽いからかい、謝罪、話題転換）
1 = 軽く踏んだ（失礼な冗談、一回目のネタ。笑いで処理できる）
2 = はっきり踏んだ（同じネタのしつこい繰り返し、本気寄りの侮辱、大切な人や物への悪趣味な発言）
3 = 完全にアウト（大切な人・物を本気で傷つける意図、執拗な悪意）

【ユーザー】
{user}

【キャラクターの返事】
{reply}

JSON だけ：{"level": 0}
"""

def _parse_segs(text, raw, allowed, first):
    """[{"from": 原文片段, "expr"}] → [{"i": 字符位置, "expr"}]，找不到或无意义的丢掉。"""
    if not isinstance(raw, list):
        return []
    out, last_i, last_e = [], 0, first
    for sg in raw[:2]:
        if not isinstance(sg, dict):
            continue
        frag, e = str(sg.get("from", "")).strip(), sg.get("expr")
        if e not in allowed or e == last_e or len(frag) < 2:
            continue
        i = text.find(frag, last_i + 1)
        if i <= 0 or i >= len(text) - 1:
            continue
        out.append({"i": i, "expr": e}); last_i, last_e = i, e
    return out

_ANNOTATE_TPL = """以下は{char_name}がチャットで送った日本語のメッセージです。番号ごとに 1 つの吹き出しです。

それぞれについて：
- t：自然な{lang}訳。{char_name}らしい{tone}口調を保つ。説明や注釈は付けない。
- expr：その吹き出しを言っているときの表情。次の中から 1 つだけ選ぶ：{exprs}
  （smile=穏やかな笑み、happy=はっきり嬉しい/笑う、shy=照れ・恥ずかしい、worried=不安・困惑・ためらい、
    sad=落ち込み・寂しさ、serious=真剣・決意、surprised=驚き、angry=怒り・苛立ち、normal=それ以外）

- segs（省略可）：1 つの吹き出しの途中で気持ちが切り替わるなら付ける（ギャルゲーの立ち絵が台詞の途中で変わるのと同じ）。
  よくある切り替わり：驚き→照れ、困惑→怒り、強がり→本音（照れ・寂しさ）、ツッコミ→笑い、「……」や「っ」「もう！」の後で態度が変わる所。
  例：「えっと……って、それ本当！？」→ expr は worried、segs は「って、それ本当」から surprised。
  例：「はあ？　なんで勝手にもらってくるのよ。」→ expr は surprised、segs は「なんで勝手に」から angry。
  形式：[{"from": "切り替わる位置から始まる原文の一部（そのまま 4〜10 文字）", "expr": "..."}]
  - expr はその吹き出しの最初の表情。segs は 2 つ目以降の表情だけ。1 吹き出しにつき最大 2 個。
  - 同じ気持ちが続く吹き出しには付けない。目安：全体の 3 割前後の吹き出しにだけ付く。

JSON だけを出力：
{"items": [{"t": "...", "expr": "...", "segs": [...]}, ...]}

【メッセージ】
{bubbles}
"""

_WORRY_TPL = """以下はユーザーとキャラクターの会話ログです。
ユーザーが生活の中で話した「悩み・心配事・困りごと」（仕事、学校、人間関係、体調など、まだ解決していないもの）だけを抜き出してください。
世間話・冗談・すでに解決済みのこと・原作の話は対象外。

severity: small = ちょっとした心配（1日以内に軽く聞く）、big = 重めの悩み（2〜3日後に様子を聞く）

出力は JSON のみ：
{"worries": [{"text": "短い日本語一文", "severity": "small" | "big"}, ...]}
なければ {"worries": []}。

【会話】
{transcript}
"""

_DAILY_TPL = """以下は{name}とユーザーの会話ログです。各行の先頭 [#番号 …] はメッセージ番号です。

{short}が「自分の日常の出来事」として語った具体的な内容だけを抜き出してください。
対象：その日に{short}がした／起きたと話したこと（例：昼に何を食べた、どこへ行った、誰と何をした、天気）。
対象外：ユーザーについてのこと、原作設定の説明、気持ちや意見だけの発言、ユーザーが一方的に主張しただけのこと、未来の話。

出力は JSON のみ：
{"events": [{"msg": {short}の発言のメッセージ番号, "text": "短い日本語一文"}, ...]}
なければ {"events": []}。

【会話】
{transcript}
"""


# ------------------------------------------------------------ helpers
_ACTION = re.compile(r"[\*＊][^\*＊\n]{1,40}[\*＊]")
_PAREN_ACTION = re.compile(r"^[ \t]*[（(][^）)]{1,40}[）)][ \t]*", re.M)
_SPEAKER = re.compile(r"^[ \t]*(渚|古河渚|なぎさ|Nagisa|杏|藤林杏|蒼|空門蒼|あお|鴎|久島鴎|かもめ)[ \t]*[:：][ \t]*", re.M)
_MD = re.compile(r"^[ \t]*(#{1,6}[ \t]+|[-*•][ \t]+)", re.M)
_DAY_MARK = re.compile(r"^[ \t]*〔[^〕\n]{1,30}〕[ \t]*\n?", re.M)


def postprocess(text: str) -> list[str]:
    """清理模型常见的跑偏格式，并按空行拆成气泡。不做随机拆分或合并。"""
    text = _DAY_MARK.sub("", text)
    text = _SPEAKER.sub("", text)
    text = _ACTION.sub("", text)
    text = _PAREN_ACTION.sub("", text)
    text = _MD.sub("", text)
    text = text.replace("**", "")
    bubbles = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(bubbles) > MAX_BUBBLES:
        bubbles = bubbles[: MAX_BUBBLES - 1] + ["\n".join(bubbles[MAX_BUBBLES - 1:])]
    return bubbles


def _fmt_day(d: date) -> str:
    return f"{d.year}年{d.month}月{d.day}日（{WEEKDAYS[d.weekday()]}）"


def _day_marker(d: date) -> str:
    return f"〔{_fmt_day(d)}〕"


def _first_of_latest_user_run(rows) -> int | None:
    first = None
    for r in reversed(rows):
        if r.role != "user":
            break
        first = r.id
    return first


def _latest_user_run_index(rows) -> int | None:
    """最后一段连续用户消息在 rows 里的起始下标；最后一条不是用户消息时为 None。"""
    i = len(rows)
    while i > 0 and rows[i - 1].role == "user":
        i -= 1
    return i if i < len(rows) else None


def _humanize(sec: float) -> str:
    if sec < 120:
        return "ついさっき（会話の続き）"
    if sec < 3600:
        return f"約{int(sec // 60)}分"
    if sec < 86400:
        return f"約{int(sec // 3600)}時間"
    return f"約{int(sec // 86400)}日"


def _fill(tpl: str, **kw: str) -> str:
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", v)
    return tpl


def _json_obj(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _parse_facts(raw: str, key: str) -> list[str]:
    vals = _json_obj(raw).get(key, [])
    return [v.strip() for v in vals if isinstance(v, str) and v.strip()][:10]


def _parse_daily(raw: str) -> list[dict]:
    out = []
    for e in _json_obj(raw).get("events", [])[:20]:
        if isinstance(e, dict) and isinstance(e.get("msg"), int) and isinstance(e.get("text"), str):
            if e["text"].strip():
                out.append({"msg": e["msg"], "text": e["text"].strip()[:200]})
    return out


_STRICT = "\n\n【重要】必ず{lang}に翻訳すること。原文（日本語）をそのまま返してはいけない。"
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")


def _untranslated(src: str, t: str, lang: str) -> bool:
    """译文是否其实没翻：和原文一样，或目标是中/英文却还带一堆假名。"""
    if not t:
        return False
    if t.strip() == src.strip() and len(_KANA.findall(src)) >= 2:
        return True
    return lang in ("zh", "en") and len(_KANA.findall(t)) >= 3


def _parse_worries(raw: str) -> list[dict]:
    out = []
    for w in _json_obj(raw).get("worries", [])[:5]:
        if isinstance(w, dict) and isinstance(w.get("text"), str) and w["text"].strip():
            sev = w.get("severity") if w.get("severity") in ("small", "big") else "small"
            out.append({"text": w["text"].strip()[:200], "severity": sev})
    return out


_RELATIVE = re.compile(r"(今日|昨日|明日|来週|先週|さっき)")


def _strip_relative_warning(summary: str) -> str:
    if _RELATIVE.search(summary):
        log.warning("摘要里仍有相对日期表达：%s", _RELATIVE.findall(summary)[:5])
    return summary


def _looks_truncated(text: str) -> bool:
    """日语摘要正常应以句末符号结束；以普通字符结尾多半是被 max_tokens 截断。"""
    return text[-1] not in "。．.！!？?」』）)】…"


def _relationship_level(active_days: int) -> str:
    """按「实际聊过的天数」而不是消息条数，避免一天测试刷满关系。"""
    if active_days <= 1:
        return "知り合ったばかり"
    if active_days <= 4:
        return "少しずつ打ち解けてきた友だち"
    if active_days <= 14:
        return "信頼が育ってきた友だち"
    return "気心の知れた友だち"


def _load_timeline(path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        log.exception("timeline.json 读取失败，忽略")
        return {}
    return data if isinstance(data, dict) else {}


def _practice_for(tl: dict, today: date) -> str:
    """练习进度只随日期单调前进：从 anchor_date 起按天数取最后一个已到达的阶段。"""
    try:
        anchor = date.fromisoformat(tl.get("anchor_date", ""))
    except ValueError:
        return ""
    elapsed = (today - anchor).days
    current = ""
    for step in sorted(tl.get("practice", []), key=lambda s: s.get("day", 0)):
        if isinstance(step, dict) and step.get("day", 0) <= elapsed:
            current = step.get("text", "")
    return current


