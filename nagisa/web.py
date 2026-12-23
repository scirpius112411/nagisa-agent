"""网页前端（aiohttp，和 Telegram bot 跑在同一个进程、同一个事件循环里，共用记忆和锁）。

所有路径都挂在安全入口 /<WEB_SECRET_PATH>/ 下面，其余一律 404。
nginx 只监听 Cloudflare 回源，本服务只监听 127.0.0.1。
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from aiohttp import web

from . import status as status_mod, weather as weather_mod
from .core import Character, EXPRS
from .tts import TTSHub
from .webauth import RateLimiter, check_session, make_session, verify_password

log = logging.getLogger(__name__)

COOKIE = "ng_s"
MAX_AUDIO = 4 * 1024 * 1024
STATIC = Path(__file__).parent / "webui"
MAX_TEXT = 1000

_SEC_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
_CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def build_app(char: Character, hub: TTSHub | None = None) -> web.Application:
    cfg = char.cfg
    secret = cfg.web_secret_path
    if not (secret and cfg.web_password_hash and cfg.web_session_secret and cfg.web_chat_id):
        raise SystemExit("WEB_ENABLED=on 但 WEB_SECRET_PATH / WEB_PASSWORD_HASH / "
                         "WEB_SESSION_SECRET / WEB_CHAT_ID 未配置齐，先运行 admin web-setup")
    base = f"/{secret}"
    chat = cfg.web_chat_id
    mem = char.mem
    limiter = RateLimiter()
    assets = cfg.web_assets_dir.resolve()
    # hub 由调用方（bot.py）传入并与 Telegram 侧共用，没传才自己建一个（独立进程/测试场景）
    if hub is None:
        hub = TTSHub(cfg.data_dir / "tts_cache", cfg.tts_version) if cfg.tts_token else None

    # ---------------------------------------------------------------- helpers
    def client_ip(req: web.Request) -> str:
        # nginx 用 real_ip 模块把 CF-Connecting-IP 还原后放进 X-Real-IP
        return req.headers.get("X-Real-IP") or req.remote or "?"

    def authed(req: web.Request) -> bool:
        return check_session(req.cookies.get(COOKIE), cfg.web_session_secret)

    def need_auth(handler):
        async def wrapped(req: web.Request):
            if not authed(req):
                return web.json_response({"error": "auth"}, status=401)
            if req.method == "POST" and req.headers.get("X-Requested-With") != "nagisa":
                return web.json_response({"error": "csrf"}, status=403)
            return await handler(req)
        return wrapped

    def manifest(name: str) -> dict:
        try:
            return json.loads((assets / name / "manifest.json").read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def serialize(rows) -> list[dict]:
        metas = mem.get_meta([r[0] for r in rows])     # 用户消息也可能有翻译 meta
        editable = mem.editable_ids(chat)
        edited = mem.edited_ids([r[0] for r in rows])
        out = []
        for mid, role, content, ts in rows:
            if role == "user" and content.startswith("（") and content.endswith("）"):
                continue   # 程序插入的旁白（如 /start），不显示
            out.append({
                "id": mid, "role": role, "ts": ts,
                "bubbles": [b for b in content.split("\n\n") if b.strip()] if role == "assistant"
                           else [content],
                "meta": metas.get(mid),
                "editable": mid in editable,
                "edited": mid in edited,
            })
        return out

    # ---------------------------------------------------------------- pages
    async def index(req: web.Request):
        resp = web.FileResponse(STATIC / "index.html")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = _CSP
        return resp

    async def redirect_slash(req: web.Request):
        raise web.HTTPFound(base + "/")

    # ---------------------------------------------------------------- auth
    async def login(req: web.Request):
        ip = client_ip(req)
        wait = limiter.blocked(ip)
        if wait:
            return web.json_response({"error": "locked", "wait": int(wait)}, status=429)
        try:
            body = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = {}
        pw = str(body.get("password", ""))[:200]
        # scrypt 很慢，放进线程池，避免卡住 bot 的事件循环
        ok = await asyncio.get_running_loop().run_in_executor(
            None, verify_password, pw, cfg.web_password_hash)
        if not ok:
            limiter.fail(ip)
            log.warning("网页登录失败：%s", ip)
            await asyncio.sleep(1.0)
            return web.json_response({"error": "bad"}, status=403)
        limiter.ok(ip)
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, make_session(cfg.web_session_secret), path=base + "/",
                        max_age=30 * 86400, httponly=True, secure=cfg.web_cookie_secure, samesite="Strict")
        return resp

    async def logout(req: web.Request):
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path=base + "/")
        return resp

    async def session(req: web.Request):
        return web.json_response({"authed": authed(req), "name": cfg.char_name, "short": cfg.char_short})

    # ---------------------------------------------------------------- api
    async def state(req: web.Request):
        return web.json_response({
            "sprites": manifest("sprites"),
            "bg": manifest("bg"),
            "exprs": EXPRS,
            "char": {"id": cfg.char_id, "name": cfg.char_name, "short": cfg.char_short},
            "messages": serialize(mem.history(chat, 0, 60)),
            "last_id": mem.last_id(chat),
            "tts": bool(hub and hub.online()),
        }, headers={"Cache-Control": "no-store"})

    async def poll(req: web.Request):
        char.web_seen = time.time()
        try:
            after = int(req.query.get("after", "0"))
        except ValueError:
            after = 0
        return web.json_response({"messages": serialize(mem.history(chat, after, 50)),
                                  "busy": char.lock(chat).locked(),
                                  "tts": bool(hub and hub.online())},
                                 headers={"Cache-Control": "no-store"})

    async def send(req: web.Request):
        try:
            body = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "json"}, status=400)
        text = str(body.get("text", "")).strip()
        image = body.get("image")              # 可选：前端压缩后的 data:image/...;base64,...
        img_bytes = None
        if image:
            try:
                head, b64 = str(image).split(",", 1)
                if not head.startswith("data:image/"):
                    raise ValueError
                img_bytes = base64.b64decode(b64, validate=True)
            except Exception:
                return web.json_response({"error": "image"}, status=400)
        if (not text and not img_bytes) or len(text) > MAX_TEXT:
            return web.json_response({"error": "length"}, status=400)
        if text.startswith("/") and not img_bytes:
            # Telegram 命令在网页里没有意义，别当成聊天发给角色
            return web.json_response({"error": "command"}, status=400)
        after = mem.last_id(chat)
        async with char.lock(chat):
            if img_bytes:
                try:
                    char.add_user_image(chat, img_bytes, text)
                except ValueError:
                    return web.json_response({"error": "image"}, status=400)
            else:
                uid = mem.add(chat, "user", text)
                asyncio.create_task(char.translate_user_message(chat, uid, text))
            err = await reply_loop()
            if err:
                return err
        asyncio.create_task(_maintain(char, chat))
        return web.json_response({"messages": serialize(mem.history(chat, after, 50))})

    async def reply_loop():
        rounds = 0
        while mem.has_unanswered(chat) and rounds < 3:
            rounds += 1
            try:
                msg_id, bubbles = await char.reply_full(chat)
            except Exception as exc:
                log.exception("网页生成失败")
                return web.json_response({"error": "llm", "detail": str(exc)[:200]}, status=502)
            await char.annotate(msg_id, bubbles, EXPRS)
        return None

    async def edit(req: web.Request):
        """改最近一轮里自己发的消息，删掉她原来的回复，按新内容重新回答。"""
        try:
            body = await req.json()
            msg_id = int(body.get("id", 0))
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, AttributeError):
            return web.json_response({"error": "json"}, status=400)
        text = str(body.get("text", "")).strip()
        if not text or len(text) > MAX_TEXT:
            return web.json_response({"error": "length"}, status=400)
        if text.startswith("/"):
            return web.json_response({"error": "command"}, status=400)
        async with char.lock(chat):
            if msg_id not in mem.editable_ids(chat):
                return web.json_response({"error": "not_editable"}, status=409)
            char.undo_last_rating(chat)
            mem.edit_message(chat, msg_id, text, "web", drop_replies=True)
            asyncio.create_task(char.translate_user_message(chat, msg_id, text))
            err = await reply_loop()
            if err:
                return err
        return web.json_response({"messages": serialize(mem.history(chat, 0, 60)), "reload": True})

    async def export_md(req: web.Request):
        """导出聊天记录（Markdown）。?days=N 只导最近 N 天，0 / 不填 = 全部。"""
        try:
            days = max(0, int(req.query.get("days", "0")))
        except ValueError:
            days = 0
        tz = char.tz
        since = time.time() - days * 86400 if days else 0.0
        rows = mem.export_rows(chat, since)
        metas = mem.get_meta([r[0] for r in rows])
        now = datetime.now(tz)
        out = [f"# {cfg.char_name} との会話記録", "",
               f"導出：{now:%Y-%m-%d %H:%M}（{'全期間' if not days else f'直近 {days} 日'}、{len(rows)} 件）", ""]
        day = None
        for mid, role, content, ts, image, edited_flag in rows:
            if role == "user" and content.startswith("（") and content.endswith("）"):
                continue
            t = datetime.fromtimestamp(ts, tz)
            if t.date() != day:
                day = t.date()
                out += ["", f"## {day:%Y-%m-%d}（{'月火水木金土日'[day.weekday()]}）", ""]
            who = cfg.char_short if role == "assistant" else "あなた"
            mark = "（編集済み）" if edited_flag else ""
            out.append(f"**{t:%H:%M} {who}**{mark}  ")
            meta = metas.get(mid) or {}
            if role == "assistant":
                bubbles = [b for b in content.split("\n\n") if b.strip()]
                items = meta.get("items") or []
                for i, b in enumerate(bubbles):
                    out.append(b.replace("\n", "  \n") + "  ")
                    tr = items[i].get("t", "") if i < len(items) else ""
                    if tr:
                        out.append(f"> {tr}  ")
            else:
                out.append(content.replace("\n", "  \n") + "  ")
                if meta.get("t"):
                    out.append(f"> {meta['t']}  ")
            out.append("")
        name = f"{cfg.char_id}-chat-{now:%Y%m%d-%H%M}.md"
        return web.Response(text="\n".join(out), content_type="text/markdown", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{name}"',
                                     "Cache-Control": "no-store"})

    async def annotate(req: web.Request):
        """Telegram 或主动消息产生的回复没有翻译，前端看到时再补。"""
        try:
            msg_id = int((await req.json()).get("id", 0))
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, AttributeError):
            return web.json_response({"error": "id"}, status=400)
        row = mem.get_message(chat, msg_id)
        if not row:
            return web.json_response({"error": "id"}, status=404)
        existing = mem.get_meta([msg_id]).get(msg_id)
        lang = mem.get_settings(chat).get("reply_lang", "zh")
        if existing and (row[1] != "assistant" or existing.get("lang", lang) == lang):
            return web.json_response({"id": msg_id, "meta": existing})
        if row[1] == "assistant":           # 没有翻译，或者翻译语言换了：重新翻译（表情保持不变）
            bubbles = [b for b in row[2].split("\n\n") if b.strip()]
            meta = await char.annotate(msg_id, bubbles, EXPRS, keep=existing)
        else:
            meta = await char.translate_user_message(chat, msg_id, row[2]) or {}
        return web.json_response({"id": msg_id, "meta": meta})

    async def settings_get(req: web.Request):
        return web.json_response(mem.get_settings(chat))

    async def settings_post(req: web.Request):
        try:
            body = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "json"}, status=400)
        for key, allowed in (("reply_lang", ("zh", "en")), ("user_lang", ("ja", "en", "zh", "off"))):
            if key in body:
                if body[key] not in allowed:
                    return web.json_response({"error": key}, status=400)
                mem.set_setting(chat, key, body[key])
        return web.json_response(mem.get_settings(chat))

    async def location_get(req: web.Request):
        return web.json_response(mem.get_location(chat) or {})

    async def location_post(req: web.Request):
        try:
            body = await req.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({"error": "json"}, status=400)
        query = str(body.get("query", "")).strip()
        if not query:
            mem.clear_location(chat)
            return web.json_response({})
        place = await weather_mod.geocode(query[:100])
        if not place:
            return web.json_response({"error": "not_found"}, status=404)
        mem.set_location(chat, place["name"], place["lat"], place["lon"], place.get("tz"))
        return web.json_response(mem.get_location(chat))

    async def asset(req: web.Request):
        kind = req.match_info["kind"]
        rel = req.match_info["path"]
        root = (assets / kind).resolve()
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file() \
                or target.suffix.lower() not in (".webp", ".png", ".json", ".ogg", ".wav", ".mp3"):
            raise web.HTTPNotFound()
        resp = web.FileResponse(target)
        # 游戏素材：只给登录后的本人，禁止任何共享缓存（包括 Cloudflare）
        resp.headers["Cache-Control"] = "private, max-age=86400"
        resp.headers["CDN-Cache-Control"] = "no-store"
        return resp

    # ---------------------------------------------------------------- 语音
    async def tts_audio(req: web.Request):
        """前端按（消息, 第几个气泡）取语音；没缓存就派给家里的 worker 合成，最多等 90 秒。"""
        if hub is None:
            return web.json_response({"error": "disabled"}, status=404)
        try:
            msg_id, idx = int(req.match_info["mid"]), int(req.match_info["idx"])
        except ValueError:
            raise web.HTTPNotFound()
        row = mem.get_message(chat, msg_id)
        if not row or row[1] != "assistant":
            raise web.HTTPNotFound()
        bubbles = [b for b in row[2].split("\n\n") if b.strip()]
        if not 0 <= idx < len(bubbles):
            raise web.HTTPNotFound()
        meta = mem.get_meta([msg_id]).get(msg_id) or {}
        items = meta.get("items") or []
        item = items[idx] if idx < len(items) else None
        if not re.search(r"[\u3040-\u30ff]", bubbles[idx]):      # 没有假名（模型误答成中文等）：日语模型念出来是乱码，不合成
            return web.json_response({"error": "not_japanese"}, status=422)
        path = await hub.get_for(cfg.tts_char, bubbles[idx], item, meta.get("temper") or 0, timeout=90)
        if path is None:
            return web.json_response({"error": "offline" if not hub.online() else "timeout"},
                                     status=503)
        ctype = "audio/mpeg" if path.suffix == ".mp3" else "audio/wav"
        resp = web.FileResponse(path, headers={"Content-Type": ctype})
        resp.headers["Cache-Control"] = "private, max-age=86400"
        resp.headers["CDN-Cache-Control"] = "no-store"
        marks = hub.marks(path)
        if marks:
            resp.headers["X-Seg-Marks"] = marks
        return resp

    def worker_ok(req: web.Request) -> bool:
        auth = req.headers.get("Authorization", "")
        return bool(hub) and hmac.compare_digest(auth, f"Bearer {cfg.tts_token}")

    async def worker_next(req: web.Request):
        if not worker_ok(req):
            raise web.HTTPNotFound()          # 对外表现得和不存在一样
        job = await hub.next_job(25)
        if job is None:
            return web.Response(status=204)
        return web.json_response(job)

    async def worker_result(req: web.Request):
        if not worker_ok(req):
            raise web.HTTPNotFound()
        if (req.content_length or 0) > MAX_AUDIO:
            return web.json_response({"error": "too large"}, status=413)
        data = await req.read()
        ok = hub.complete(req.match_info["jid"], data if req.query.get("error") is None else None,
                          req.query.get("marks", "")[:200])
        return web.json_response({"ok": ok})

    async def tts_status(req: web.Request):
        return web.json_response(hub.status() if hub else {"online": False, "disabled": True})

    async def frontends(req: web.Request):
        """命令行查状态（nagisa-agent status）。令牌由会话密钥推导，对外表现得和不存在一样。"""
        want = f"Bearer {status_mod.status_key(cfg.web_session_secret)}"
        if not hmac.compare_digest(req.headers.get("Authorization", "").encode(), want.encode()):
            raise web.HTTPNotFound()
        return web.json_response({"items": await status_mod.collect(char, hub)})

    # ---------------------------------------------------------------- wiring
    @web.middleware
    async def headers_mw(req: web.Request, handler):
        resp = await handler(req)
        for k, v in _SEC_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp

    app = web.Application(middlewares=[headers_mw], client_max_size=MAX_AUDIO)
    app.router.add_get(base, redirect_slash)
    app.router.add_get(base + "/", index)
    app.router.add_post(base + "/api/login", login)
    app.router.add_post(base + "/api/logout", logout)
    app.router.add_get(base + "/api/session", session)
    app.router.add_get(base + "/api/state", need_auth(state))
    app.router.add_get(base + "/api/poll", need_auth(poll))
    app.router.add_post(base + "/api/send", need_auth(send))
    app.router.add_post(base + "/api/annotate", need_auth(annotate))
    app.router.add_post(base + "/api/edit", need_auth(edit))
    app.router.add_get(base + "/api/export.md", need_auth(export_md))
    app.router.add_get(base + "/api/settings", need_auth(settings_get))
    app.router.add_post(base + "/api/settings", need_auth(settings_post))
    app.router.add_get(base + "/api/location", need_auth(location_get))
    app.router.add_post(base + "/api/location", need_auth(location_post))
    app.router.add_get(base + r"/assets/{kind:sprites|bg|voice}/{path:.+}", need_auth(asset))
    app.router.add_get(base + r"/api/tts/{mid:\d+}/{idx:\d+}.mp3", need_auth(tts_audio))
    app.router.add_get(base + "/api/tts/status", need_auth(tts_status))
    app.router.add_get(base + "/api/status", frontends)
    # worker 接口：不走 Cookie，用 Bearer 令牌
    app.router.add_get(base + "/worker/next", worker_next)
    app.router.add_post(base + r"/worker/result/{jid:\d+}", worker_result)
    # QQ 协议端（NapCat 等）的反向 WebSocket：用 QQ_ONEBOT_TOKEN 鉴权
    qq = getattr(char, "qq", None)
    if qq is not None:
        app.router.add_get(base + "/onebot", qq.handle_ws)
    return app


async def _maintain(char: Character, chat: int) -> None:
    try:
        await char.maintain(chat)
    except Exception:
        log.exception("记忆整理失败")


async def start_web(char: Character, hub: TTSHub | None = None) -> web.AppRunner:
    app = build_app(char, hub)
    runner = web.AppRunner(app, access_log=None)   # 不记访问日志：路径里有安全入口
    await runner.setup()
    site = web.TCPSite(runner, char.cfg.web_host, char.cfg.web_port)
    await site.start()
    char.web_started = time.time()
    log.info("网页已启动：http://%s:%s/<secret>/", char.cfg.web_host, char.cfg.web_port)
    return runner


