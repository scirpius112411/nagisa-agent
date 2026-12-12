"""SQLite 记忆：消息原文、滚动摘要、关于用户的长期事实。

三层结构：
  messages(summarized=0) → 原文进上下文
  summary               → 旧消息压缩后的要约
  facts                 → 跨会话保留的用户事实
重置 = 清空这三张表中该 chat 的数据；人格和原作知识在 prompts/ 里，不受影响。
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,            -- user / assistant
    content TEXT NOT NULL,
    ts REAL NOT NULL,
    summarized INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages(chat_id, summarized, id);
CREATE TABLE IF NOT EXISTS summary (
    chat_id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS experiences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    kind TEXT NOT NULL,             -- shared / character
    text TEXT NOT NULL,
    ts REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'conversation'
);
CREATE INDEX IF NOT EXISTS idx_exp_chat ON experiences(chat_id, kind, id);
CREATE TABLE IF NOT EXISTS relationship_state (
    chat_id INTEGER PRIMARY KEY,
    state TEXT NOT NULL DEFAULT '初次认识',
    notes TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proactive_settings (
    chat_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    quiet_start INTEGER NOT NULL DEFAULT 23,
    quiet_end INTEGER NOT NULL DEFAULT 8,
    daily_limit INTEGER NOT NULL DEFAULT 1,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proactive_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    event_key TEXT NOT NULL,
    status TEXT NOT NULL,            -- generated / sent / failed
    content TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    sent REAL,
    UNIQUE(chat_id, event_key)
);
CREATE TABLE IF NOT EXISTS daily_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    created REAL NOT NULL,
    UNIQUE(chat_id, day, kind, text)
);
CREATE INDEX IF NOT EXISTS idx_daily_events ON daily_events(chat_id, day, id);
CREATE TABLE IF NOT EXISTS char_state (
    chat_id INTEGER NOT NULL,
    key TEXT NOT NULL,              -- 例：temper（苛立ち値）
    value REAL NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (chat_id, key)
);
CREATE TABLE IF NOT EXISTS settings (
    chat_id INTEGER PRIMARY KEY,
    reply_lang TEXT NOT NULL DEFAULT 'zh',   -- 她的回复旁边显示的翻译语言：zh / en
    user_lang TEXT NOT NULL DEFAULT 'ja',    -- 你发的消息旁边显示的翻译语言：ja / en / zh / off
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS location (
    chat_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,             -- Open-Meteo 返回的地名，供 /location 展示
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    tz TEXT,
    set_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS weather_cache (
    chat_id INTEGER NOT NULL,
    day TEXT NOT NULL,              -- YYYY-MM-DD（按 location.tz 或会话时区）
    fetched_at REAL NOT NULL,
    payload TEXT NOT NULL,          -- JSON：condition/temp_max/temp_min/precip_prob
    PRIMARY KEY (chat_id, day)
);
CREATE TABLE IF NOT EXISTS followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    text TEXT NOT NULL,             -- 事情本身，日语短句，供拼进自发消息话题
    created_at REAL NOT NULL,
    due_at REAL NOT NULL,
    asked_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending'   -- pending / asked / dropped / done
);
CREATE TABLE IF NOT EXISTS message_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id INTEGER NOT NULL,
    old_content TEXT NOT NULL,
    new_content TEXT NOT NULL,
    source TEXT NOT NULL,          -- web / telegram
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS message_meta (
    msg_id INTEGER PRIMARY KEY,     -- messages.id
    data TEXT NOT NULL,             -- JSON：{"items":[{"zh":..., "expr":...}], "source":"web"}
    created REAL NOT NULL
);
"""


@dataclass
class Row:
    id: int
    role: str
    content: str
    ts: float


class Memory:
    def __init__(self, path: Path):
        # 单进程单线程（asyncio 主循环）访问，查询都是毫秒级，同步 sqlite3 足够
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        # Existing v1 facts remain user memories. These columns are additive and
        # make the migration safe for the already deployed database.
        for statement in (
            "ALTER TABLE facts ADD COLUMN kind TEXT NOT NULL DEFAULT 'user'",
            "ALTER TABLE facts ADD COLUMN source TEXT NOT NULL DEFAULT 'conversation'",
            "ALTER TABLE facts ADD COLUMN confidence TEXT NOT NULL DEFAULT 'confirmed'",
            # v2.1.1
            "ALTER TABLE messages ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE messages ADD COLUMN bubbles INTEGER",
            "ALTER TABLE daily_events ADD COLUMN source TEXT NOT NULL DEFAULT 'conversation'",
            "ALTER TABLE daily_events ADD COLUMN msg_id INTEGER",
            "ALTER TABLE proactive_events ADD COLUMN topic TEXT NOT NULL DEFAULT ''",
            # v2.4：用户发来的图片（data/images/ 下的文件名）
            "ALTER TABLE messages ADD COLUMN image TEXT",
            # v2.6：消息编辑 / Telegram 编辑同步
            "ALTER TABLE messages ADD COLUMN edited INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE messages ADD COLUMN tg_msg_id INTEGER",
        ):
            try:
                self.db.execute(statement)
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise

    # ---- messages ----
    def add(self, chat_id: int, role: str, content: str, ts: float | None = None,
            bubbles: int | None = None, image: str | None = None,
            tg_msg_id: int | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO messages(chat_id, role, content, ts, bubbles, image, tg_msg_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, role, content, ts or time.time(), bubbles, image, tg_msg_id),
        )
        return int(cur.lastrowid)

    # ---- v2.6：编辑 ----
    def editable_ids(self, chat_id: int) -> set[int]:
        """可编辑 = 最近一轮里用户发的消息（末尾她的回复之前那一串用户消息；
        或者还没被回复的末尾用户消息）。已进摘要的、被排除的不算。"""
        rows = self.db.execute(
            "SELECT id, role, summarized FROM messages WHERE chat_id=? AND excluded=0 "
            "ORDER BY id DESC LIMIT 40", (chat_id,)).fetchall()
        out, i = set(), 0
        while i < len(rows) and rows[i][1] == "assistant":
            i += 1
        while i < len(rows) and rows[i][1] == "user":
            mid, _, summ = rows[i]
            content = self.db.execute("SELECT content FROM messages WHERE id=?", (mid,)).fetchone()[0]
            if not summ and not (content.startswith("（") and content.endswith("）")):
                out.add(mid)
            i += 1
        return out

    def edited_ids(self, ids: list[int]) -> set[int]:
        if not ids:
            return set()
        q = ",".join("?" * len(ids))
        return {r[0] for r in self.db.execute(
            f"SELECT id FROM messages WHERE edited=1 AND id IN ({q})", ids)}

    def edit_message(self, chat_id: int, msg_id: int, new: str, source: str,
                     drop_replies: bool) -> list[int]:
        """改写一条用户消息。drop_replies=True 时删掉它之后她的回复（准备重新生成），
        返回被删的消息 id。旧内容写进 message_edits，可追溯。"""
        old = self.db.execute("SELECT content FROM messages WHERE chat_id=? AND id=? AND role='user'",
                              (chat_id, msg_id)).fetchone()
        if not old:
            raise KeyError(msg_id)
        dropped: list[int] = []
        self.db.execute("BEGIN")
        try:
            self.db.execute("INSERT INTO message_edits(msg_id, old_content, new_content, source, ts) "
                            "VALUES (?,?,?,?,?)", (msg_id, old[0], new, source, time.time()))
            self.db.execute("UPDATE messages SET content=?, edited=1 WHERE id=?", (new, msg_id))
            self.db.execute("DELETE FROM message_meta WHERE msg_id=?", (msg_id,))
            if drop_replies:
                dropped = [r[0] for r in self.db.execute(
                    "SELECT id FROM messages WHERE chat_id=? AND id>? AND role='assistant'",
                    (chat_id, msg_id))]
                if dropped:
                    q = ",".join("?" * len(dropped))
                    self.db.execute(f"DELETE FROM message_meta WHERE msg_id IN ({q})", dropped)
                    self.db.execute(f"DELETE FROM daily_events WHERE msg_id IN ({q})", dropped)
                    self.db.execute(f"DELETE FROM messages WHERE id IN ({q})", dropped)
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return dropped

    def by_tg_id(self, chat_id: int, tg_msg_id: int) -> tuple | None:
        return self.db.execute(
            "SELECT id, summarized FROM messages WHERE chat_id=? AND tg_msg_id=? AND role='user'",
            (chat_id, tg_msg_id)).fetchone()

    def export_rows(self, chat_id: int, since: float = 0.0) -> list[tuple]:
        return self.db.execute(
            "SELECT id, role, content, ts, image, edited FROM messages "
            "WHERE chat_id=? AND excluded=0 AND ts>=? ORDER BY id", (chat_id, since)).fetchall()

    def images_for(self, ids: list[int]) -> dict[int, str]:
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        return {i: f for i, f in self.db.execute(
            f"SELECT id, image FROM messages WHERE image IS NOT NULL AND id IN ({q})", ids)}

    # ---- 角色状态（苛立ち等）----
    def get_state(self, chat_id: int, key: str) -> tuple[float, float]:
        row = self.db.execute("SELECT value, ts FROM char_state WHERE chat_id=? AND key=?",
                              (chat_id, key)).fetchone()
        return (float(row[0]), float(row[1])) if row else (0.0, 0.0)

    def set_state(self, chat_id: int, key: str, value: float) -> None:
        self.db.execute("INSERT INTO char_state(chat_id, key, value, ts) VALUES (?,?,?,?) "
                        "ON CONFLICT(chat_id, key) DO UPDATE SET value=excluded.value, ts=excluded.ts",
                        (chat_id, key, value, time.time()))

    def recent(self, chat_id: int) -> list[Row]:
        cur = self.db.execute(
            "SELECT id, role, content, ts FROM messages "
            "WHERE chat_id=? AND summarized=0 AND excluded=0 ORDER BY id",
            (chat_id,),
        )
        return [Row(*r) for r in cur.fetchall()]

    def last_ts(self, chat_id: int, before_id: int | None = None) -> float | None:
        q = "SELECT ts FROM messages WHERE chat_id=? AND excluded=0"
        args: list = [chat_id]
        if before_id is not None:
            q += " AND id<?"
            args.append(before_id)
        r = self.db.execute(q + " ORDER BY id DESC LIMIT 1", args).fetchone()
        return r[0] if r else None

    def add_reply(self, chat_id: int, after_id: int, content: str,
                  bubbles: int | None = None) -> int:
        """写入回复，并保证它排在「生成时看到的最后一条消息」之后。

        生成期间用户又发来的消息（id > after_id）会被挪到回复后面，
        这样历史顺序和 Telegram 里看到的一致，下一轮也能正确识别它们未被回复。"""
        late = self.db.execute(
            "SELECT role, content, ts, bubbles, excluded, image, tg_msg_id, edited, id FROM messages "
            "WHERE chat_id=? AND id>? ORDER BY id",
            (chat_id, after_id),
        ).fetchall()
        self.db.execute("BEGIN")
        try:
            self.db.execute("DELETE FROM messages WHERE chat_id=? AND id>?", (chat_id, after_id))
            new_id = self.add(chat_id, "assistant", content, bubbles=bubbles)
            for role, c, ts, b, ex, img, tg, ed, old_id in late:
                mid = self.add(chat_id, role, c, ts, bubbles=b, image=img, tg_msg_id=tg)
                self.db.execute("UPDATE messages SET excluded=?, edited=? WHERE id=?", (ex, ed, mid))
                self.db.execute("UPDATE message_meta SET msg_id=? WHERE msg_id=?", (mid, old_id))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return new_id

    def recent_bubble_counts(self, chat_id: int, n: int = 6) -> list[int]:
        rows = self.db.execute(
            "SELECT content, bubbles FROM messages WHERE chat_id=? AND role='assistant' "
            "AND excluded=0 ORDER BY id DESC LIMIT ?", (chat_id, n)).fetchall()
        out = []
        for content, b in rows:
            out.append(b if b else len([x for x in content.split("\n\n") if x.strip()]))
        return out[::-1]

    def active_timestamps(self, chat_id: int) -> list[float]:
        return [r[0] for r in self.db.execute(
            "SELECT ts FROM messages WHERE chat_id=? AND role='user' AND excluded=0",
            (chat_id,)).fetchall()]

    # ---- 测试数据隔离 ----
    def set_excluded(self, chat_id: int, first_id: int, last_id: int, excluded: bool) -> int:
        cur = self.db.execute(
            "UPDATE messages SET excluded=? WHERE chat_id=? AND id BETWEEN ? AND ?",
            (int(excluded), chat_id, first_id, last_id))
        return cur.rowcount

    def list_messages(self, chat_id: int, from_id: int = 0, limit: int = 50) -> list[tuple]:
        return self.db.execute(
            "SELECT id, role, content, ts, summarized, excluded FROM messages "
            "WHERE chat_id=? AND id>=? ORDER BY id LIMIT ?", (chat_id, from_id, limit)).fetchall()

    def unsummarize_all(self, chat_id: int) -> int:
        """重建摘要用：清空摘要，让未排除的消息重新进入整理队列。"""
        self.db.execute("DELETE FROM summary WHERE chat_id=?", (chat_id,))
        cur = self.db.execute(
            "UPDATE messages SET summarized=0 WHERE chat_id=? AND excluded=0", (chat_id,))
        return cur.rowcount

    def backup(self, dest: Path) -> None:
        out = sqlite3.connect(dest)
        with out:
            self.db.backup(out)
        out.close()

    # ---- 网页：历史与附加信息（翻译、表情） ----
    def history(self, chat_id: int, after_id: int = 0, limit: int = 60) -> list[tuple]:
        """返回 (id, role, content, ts)。after_id=0 时取最近 limit 条，否则取 after_id 之后的。"""
        if after_id:
            rows = self.db.execute(
                "SELECT id, role, content, ts FROM messages WHERE chat_id=? AND excluded=0 "
                "AND id>? ORDER BY id LIMIT ?", (chat_id, after_id, limit)).fetchall()
            return rows
        rows = self.db.execute(
            "SELECT id, role, content, ts FROM messages WHERE chat_id=? AND excluded=0 "
            "ORDER BY id DESC LIMIT ?", (chat_id, limit)).fetchall()
        return rows[::-1]

    def get_message(self, chat_id: int, msg_id: int) -> tuple | None:
        return self.db.execute(
            "SELECT id, role, content, ts FROM messages WHERE chat_id=? AND id=? AND excluded=0",
            (chat_id, msg_id)).fetchone()

    # ---- 翻译语言设置 ----
    def get_settings(self, chat_id: int) -> dict:
        row = self.db.execute("SELECT reply_lang, user_lang FROM settings WHERE chat_id=?",
                              (chat_id,)).fetchone()
        return {"reply_lang": row[0], "user_lang": row[1]} if row else {"reply_lang": "zh", "user_lang": "ja"}

    def set_setting(self, chat_id: int, key: str, value: str) -> None:
        assert key in ("reply_lang", "user_lang")
        cur = self.get_settings(chat_id)
        cur[key] = value
        self.db.execute(
            "INSERT INTO settings(chat_id, reply_lang, user_lang, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET reply_lang=excluded.reply_lang, "
            "user_lang=excluded.user_lang, updated_at=excluded.updated_at",
            (chat_id, cur["reply_lang"], cur["user_lang"], time.time()))

    # ---- 地点 / 天气 ----
    def set_location(self, chat_id: int, name: str, lat: float, lon: float, tz: str | None) -> None:
        self.db.execute(
            "INSERT INTO location(chat_id, name, lat, lon, tz, set_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name, lat=excluded.lat, "
            "lon=excluded.lon, tz=excluded.tz, set_at=excluded.set_at",
            (chat_id, name, lat, lon, tz, time.time()))

    def get_location(self, chat_id: int) -> dict | None:
        row = self.db.execute("SELECT name, lat, lon, tz FROM location WHERE chat_id=?",
                              (chat_id,)).fetchone()
        return {"name": row[0], "lat": row[1], "lon": row[2], "tz": row[3]} if row else None

    def clear_location(self, chat_id: int) -> None:
        self.db.execute("DELETE FROM location WHERE chat_id=?", (chat_id,))
        self.db.execute("DELETE FROM weather_cache WHERE chat_id=?", (chat_id,))

    def get_weather_cache(self, chat_id: int, day: str) -> dict | None:
        row = self.db.execute("SELECT payload FROM weather_cache WHERE chat_id=? AND day=?",
                              (chat_id, day)).fetchone()
        return json.loads(row[0]) if row else None

    def set_weather_cache(self, chat_id: int, day: str, payload: dict) -> None:
        self.db.execute(
            "INSERT INTO weather_cache(chat_id, day, fetched_at, payload) VALUES (?,?,?,?) "
            "ON CONFLICT(chat_id, day) DO UPDATE SET fetched_at=excluded.fetched_at, "
            "payload=excluded.payload",
            (chat_id, day, time.time(), json.dumps(payload, ensure_ascii=False)))

    # ---- 待跟进（烦心事）----
    def add_followup(self, chat_id: int, text: str, due_at: float) -> int:
        cur = self.db.execute(
            "INSERT INTO followups(chat_id, text, created_at, due_at) VALUES (?,?,?,?)",
            (chat_id, text, time.time(), due_at))
        return int(cur.lastrowid)

    def due_followup(self, chat_id: int) -> dict | None:
        """最早到期、还没问过两次的一条；没有就 None。"""
        row = self.db.execute(
            "SELECT id, text, asked_count FROM followups "
            "WHERE chat_id=? AND status IN ('pending','asked') AND due_at<=? AND asked_count<2 "
            "ORDER BY due_at LIMIT 1",
            (chat_id, time.time())).fetchone()
        return {"id": row[0], "text": row[1], "asked_count": row[2]} if row else None

    def mark_followup(self, fid: int, status: str, next_due_at: float | None = None) -> None:
        if status == "asked" and next_due_at is not None:
            self.db.execute(
                "UPDATE followups SET status='asked', asked_count=asked_count+1, due_at=? WHERE id=?",
                (next_due_at, fid))
        else:
            self.db.execute("UPDATE followups SET status=? WHERE id=?", (status, fid))

    def chat_of(self, msg_id: int) -> int:
        row = self.db.execute("SELECT chat_id FROM messages WHERE id=?", (msg_id,)).fetchone()
        return int(row[0]) if row else 0

    def set_meta(self, msg_id: int, data: dict) -> None:
        import json
        self.db.execute(
            "INSERT INTO message_meta(msg_id, data, created) VALUES (?,?,?) "
            "ON CONFLICT(msg_id) DO UPDATE SET data=excluded.data",
            (msg_id, json.dumps(data, ensure_ascii=False), time.time()))

    def get_meta(self, ids: list[int]) -> dict[int, dict]:
        import json
        if not ids:
            return {}
        q = ",".join("?" * len(ids))
        return {mid: json.loads(d) for mid, d in self.db.execute(
            f"SELECT msg_id, data FROM message_meta WHERE msg_id IN ({q})", ids).fetchall()}

    def last_id(self, chat_id: int) -> int:
        r = self.db.execute("SELECT MAX(id) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()
        return int(r[0] or 0)

    def chats(self) -> list[int]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT chat_id FROM messages")]

    def has_unanswered(self, chat_id: int) -> bool:
        r = self.db.execute(
            "SELECT role FROM messages WHERE chat_id=? AND excluded=0 ORDER BY id DESC LIMIT 1",
            (chat_id,)
        ).fetchone()
        return bool(r and r[0] == "user")

    def mark_summarized(self, chat_id: int, up_to_id: int) -> None:
        self.db.execute(
            "UPDATE messages SET summarized=1 WHERE chat_id=? AND id<=?", (chat_id, up_to_id)
        )

    # ---- summary ----
    def get_summary(self, chat_id: int) -> str:
        r = self.db.execute("SELECT text FROM summary WHERE chat_id=?", (chat_id,)).fetchone()
        return r[0] if r else ""

    def set_summary(self, chat_id: int, text: str) -> None:
        self.db.execute(
            "INSERT INTO summary(chat_id, text, updated) VALUES (?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET text=excluded.text, updated=excluded.updated",
            (chat_id, text, time.time()),
        )

    # ---- facts ----
    def facts(self, chat_id: int) -> list[tuple[int, str]]:
        return self.db.execute(
            "SELECT id, text FROM facts WHERE chat_id=? ORDER BY id", (chat_id,)
        ).fetchall()

    def user_memories(self, chat_id: int) -> list[tuple[int, str]]:
        return self.db.execute(
            "SELECT id, text FROM facts WHERE chat_id=? AND kind='user' ORDER BY id",
            (chat_id,),
        ).fetchall()

    def add_fact(self, chat_id: int, text: str) -> None:
        self.db.execute(
            "INSERT INTO facts(chat_id, text, ts) VALUES (?,?,?)", (chat_id, text, time.time())
        )

    def add_experience(self, chat_id: int, kind: str, text: str,
                       source: str = "conversation") -> None:
        if kind not in ("shared", "character"):
            raise ValueError("invalid experience kind")
        self.db.execute(
            "INSERT INTO experiences(chat_id, kind, text, ts, source) VALUES (?,?,?,?,?)",
            (chat_id, kind, text, time.time(), source),
        )

    def experiences(self, chat_id: int, limit: int = 8) -> list[tuple[str, str, float]]:
        return self.db.execute(
            "SELECT kind, text, ts FROM experiences WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()[::-1]

    def relationship(self, chat_id: int) -> tuple[str, str]:
        row = self.db.execute(
            "SELECT state, notes FROM relationship_state WHERE chat_id=?", (chat_id,)
        ).fetchone()
        return row if row else ("初次认识", "")

    def set_relationship(self, chat_id: int, state: str, notes: str = "") -> None:
        self.db.execute(
            "INSERT INTO relationship_state(chat_id,state,notes,updated) VALUES (?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET state=excluded.state, notes=excluded.notes, updated=excluded.updated",
            (chat_id, state, notes, time.time()),
        )

    def get_proactive(self, chat_id: int) -> tuple[bool, int, int, int]:
        row = self.db.execute(
            "SELECT enabled, quiet_start, quiet_end, daily_limit FROM proactive_settings WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if not row:
            return False, 23, 8, 1
        return bool(row[0]), int(row[1]), int(row[2]), int(row[3])

    def set_proactive(self, chat_id: int, enabled: bool, quiet_start: int = 23,
                      quiet_end: int = 8, daily_limit: int = 1) -> None:
        self.db.execute(
            "INSERT INTO proactive_settings(chat_id,enabled,quiet_start,quiet_end,daily_limit,updated) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET enabled=excluded.enabled, "
            "quiet_start=excluded.quiet_start, quiet_end=excluded.quiet_end, "
            "daily_limit=excluded.daily_limit, updated=excluded.updated",
            (chat_id, int(enabled), quiet_start % 24, quiet_end % 24, max(0, daily_limit), time.time()),
        )

    def proactive_chats(self) -> list[int]:
        return [r[0] for r in self.db.execute(
            "SELECT chat_id FROM proactive_settings WHERE enabled=1"
        ).fetchall()]

    def proactive_count(self, chat_id: int, day_prefix: str) -> int:
        return int(self.db.execute(
            "SELECT COUNT(*) FROM proactive_events WHERE chat_id=? AND event_key LIKE ? AND status='sent'",
            (chat_id, day_prefix + "%"),
        ).fetchone()[0])

    def claim_proactive(self, chat_id: int, event_key: str) -> bool:
        try:
            self.db.execute(
                "INSERT INTO proactive_events(chat_id,event_key,status,created) VALUES (?,?,?,?)",
                (chat_id, event_key, "generated", time.time()),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def finish_proactive(self, chat_id: int, event_key: str, content: str,
                         sent: bool) -> None:
        self.db.execute(
            "UPDATE proactive_events SET status=?, content=?, sent=? WHERE chat_id=? AND event_key=?",
            ("sent" if sent else "failed", content, time.time() if sent else None,
             chat_id, event_key),
        )

    def daily_events(self, chat_id: int, day: str) -> list[tuple[str, str]]:
        return self.db.execute(
            "SELECT kind, text FROM daily_events WHERE chat_id=? AND day=? ORDER BY id",
            (chat_id, day),
        ).fetchall()

    def daily_events_full(self, chat_id: int, days: list[str]) -> list[tuple]:
        """(day, kind, text, source, msg_id)，按日期、写入顺序。"""
        if not days:
            return []
        q = ",".join("?" * len(days))
        return self.db.execute(
            f"SELECT day, kind, text, source, msg_id FROM daily_events "
            f"WHERE chat_id=? AND day IN ({q}) ORDER BY day, id",
            (chat_id, *days)).fetchall()

    def add_daily_event(self, chat_id: int, day: str, kind: str, text: str,
                        source: str = "conversation", msg_id: int | None = None) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO daily_events(chat_id,day,kind,text,created,source,msg_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, day, kind, text, time.time(), source, msg_id),
        )

    def recent_proactive_topics(self, chat_id: int, n: int = 3) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT topic FROM proactive_events WHERE chat_id=? AND status='sent' AND topic!='' "
            "ORDER BY id DESC LIMIT ?", (chat_id, n)).fetchall()]

    def set_proactive_topic(self, chat_id: int, event_key: str, topic: str) -> None:
        self.db.execute("UPDATE proactive_events SET topic=? WHERE chat_id=? AND event_key=?",
                        (topic, chat_id, event_key))

    def remove_fact_text(self, chat_id: int, text: str) -> None:
        self.db.execute("DELETE FROM facts WHERE chat_id=? AND text=?", (chat_id, text))

    def remove_fact_id(self, chat_id: int, fact_id: int) -> bool:
        cur = self.db.execute("DELETE FROM facts WHERE chat_id=? AND id=?", (chat_id, fact_id))
        return cur.rowcount > 0

    # ---- reset ----
    def reset(self, chat_id: int) -> None:
        self.db.execute("DELETE FROM message_meta WHERE msg_id IN "
                        "(SELECT id FROM messages WHERE chat_id=?)", (chat_id,))
        for table in ("messages", "summary", "facts", "experiences", "relationship_state",
                      "proactive_settings", "proactive_events", "daily_events"):
            self.db.execute(f"DELETE FROM {table} WHERE chat_id=?", (chat_id,))

    def export(self, chat_id: int, include_excluded: bool = False) -> list[tuple]:
        q = "SELECT role, content, ts FROM messages WHERE chat_id=?"
        if not include_excluded:
            q += " AND excluded=0"
        return self.db.execute(q + " ORDER BY id", (chat_id,)).fetchall()

    def export_full(self, chat_id: int) -> list[tuple]:
        return self.db.execute(
            "SELECT id, role, content, ts, excluded FROM messages WHERE chat_id=? ORDER BY id",
            (chat_id,)).fetchall()
