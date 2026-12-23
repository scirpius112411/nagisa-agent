"""各个前端的当前状态：网站、语音生成、Telegram、QQ。

Telegram 的 /status 和命令行共用这一份检查：
  cd <实例目录> && NAGISA_HOME=$PWD python -m nagisa.status      （nagisa-agent status 就是调它）

每一项都实际探测一次，而不是只看进程在不在：网站真的请求一次首页，Telegram 真的调一次 API，
QQ 去问协议端「账号现在在线吗」（连接还在、账号却已被踢的情况也能看出来）。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import time

ICON = {"ok": "🟢", "warn": "🟡", "bad": "🔴", "off": "⚪"}
STUCK = 90           # 语音任务派出去这么久还没回来，算卡住


def status_key(session_secret: str) -> str:
    """命令行读状态用的令牌：由会话密钥推导，不用多配一项。"""
    return hmac.new(session_secret.encode(), b"nagisa-status", hashlib.sha256).hexdigest()


def ago(ts: float) -> str:
    s = max(0, int(time.time() - ts))
    if s < 60:
        return f"{s} 秒"
    if s < 3600:
        return f"{s // 60} 分钟"
    if s < 86400:
        return f"{s // 3600} 小时 {s % 3600 // 60} 分"
    return f"{s // 86400} 天 {s % 86400 // 3600} 小时"


def _err(e: BaseException) -> str:
    """只给异常类型：完整的报错里可能带着安全入口或 token。"""
    return "超时" if isinstance(e, (asyncio.TimeoutError, TimeoutError)) else type(e).__name__


async def _http(url: str, timeout: float) -> tuple[int, int]:
    import aiohttp
    t = time.monotonic()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=False) as s:
        async with s.get(url, allow_redirects=False) as r:
            await r.read()
            return r.status, int((time.monotonic() - t) * 1000)


async def _web(char) -> tuple[str, str]:
    cfg = char.cfg
    if not getattr(char, "web_started", 0):
        return "off", "未启用"
    host = "127.0.0.1" if cfg.web_host in ("0.0.0.0", "") else "[::1]" if cfg.web_host == "::" else cfg.web_host
    try:
        code, _ = await _http(f"http://{host}:{cfg.web_port}/{cfg.web_secret_path}/", 5)
        if code != 200:
            return "bad", f"本机访问返回 {code}"
    except Exception as e:
        return "bad", f"本机访问失败（{_err(e)}）"
    seen = getattr(char, "web_seen", 0)
    use = "有页面正开着" if seen and time.time() - seen < 60 else f"上次打开在 {ago(seen)}前" if seen else "启动后还没人打开过"
    if not cfg.web_public_url:
        return "ok", f"本机正常（没填 WEB_PUBLIC_URL，未检查外网），{use}"
    try:
        code, ms = await _http(f"{cfg.web_public_url}/{cfg.web_secret_path}/", 8)
    except Exception as e:
        return "bad", f"程序正常，但外网打不开（{_err(e)}），查 nginx / Cloudflare"
    if code != 200:
        return "bad", f"程序正常，但外网返回 {code}，查 nginx / Cloudflare"
    return "ok", f"外网可访问（{ms} ms），{use}"


async def _tts(hub) -> tuple[str, str]:
    if hub is None:
        return "off", "未启用"
    s = hub.status()
    if not s["online"]:
        return "bad", f"worker 离线，最后一次联系在 {ago(hub.last_seen)}前" if hub.last_seen else "worker 离线，程序启动后还没连上过"
    busy = f"正在合成 {s['running']} 句，排队 {s['queued']} 句" if s["running"] or s["queued"] else "空闲"
    if s["stuck"]:
        return "warn", f"worker 在线，但有任务超过 {STUCK} 秒没返回，可能卡住了（{busy}）"
    last = f"，上次合成成功在 {ago(hub.last_ok)}前" if hub.last_ok else "，启动后还没合成过新句子"
    return "ok", f"worker 在线，{busy}{last}"


async def _telegram(char) -> tuple[str, str]:
    bot = getattr(char, "tg", None)
    if bot is None:
        return "off", "未启用"
    t = time.monotonic()
    try:
        me = await asyncio.wait_for(bot.get_me(), 10)
    except Exception as e:
        return "bad", f"连不上 Telegram（{_err(e)}）"
    return "ok", f"@{me.username} 正常（{int((time.monotonic() - t) * 1000)} ms）"


async def _qq(char) -> tuple[str, str]:
    qq = getattr(char, "qq", None)
    if qq is None:
        return "off", "未启用"
    if not qq.online:
        when = f"，已断开 {ago(qq.changed)}" if qq.ever else "，程序启动后还没连上过"
        return "bad", f"协议端未连接{when}，可能要给 NapCat 重新扫码"
    try:
        d = (await qq._action("get_status", {}, timeout=8)).get("data") or {}
    except Exception as e:
        return "warn", f"协议端连着，但没有回应（{_err(e)}）"
    if d.get("online") is False:
        return "bad", "协议端连着，但 QQ 账号已掉线，要重新登录"
    return "ok", f"账号 {qq.self_id or '?'} 在线，已连接 {ago(qq.changed)}"


async def collect(char, hub) -> list[dict]:
    names = ("网站", "语音生成", "Telegram", "QQ")
    got = await asyncio.gather(_web(char), _tts(hub), _telegram(char), _qq(char), return_exceptions=True)
    return [{"name": n, "state": "warn", "detail": f"检查出错（{_err(r)}）"} if isinstance(r, BaseException)
            else {"name": n, "state": r[0], "detail": r[1]} for n, r in zip(names, got)]


def render(items: list[dict]) -> str:
    return "\n".join(f"{ICON.get(i['state'], '🟡')} {i['name']}：{i['detail']}" for i in items)


async def _cli() -> int:
    """从命令行问正在运行的程序。返回 0 = 启用的都正常，1 = 有异常，2 = 问不到。"""
    os.environ.setdefault("NAGISA_WEBONLY", "1")          # 只是读配置，不要求 TG_TOKEN
    from .config import Config
    import aiohttp
    cfg = Config.load()
    host = "127.0.0.1" if cfg.web_host in ("0.0.0.0", "") else "[::1]" if cfg.web_host == "::" else cfg.web_host
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(f"http://{host}:{cfg.web_port}/{cfg.web_secret_path}/api/status",
                             headers={"Authorization": f"Bearer {status_key(cfg.web_session_secret)}"}) as r:
                if r.status != 200:
                    print(f"程序在运行，但不认识状态查询（{r.status}），可能还是旧版本，更新后重启")
                    return 2
                items = json.loads(await r.text())["items"]
    except Exception as e:
        if cfg.tg_token and not cfg.web_enabled:
            print("这个角色没开网页，命令行问不到状态；请在 Telegram 里发 /status")
            return 2
        print(f"🔴 主程序没有响应（{_err(e)}），网站、Telegram、QQ 都不可用")
        return 2
    print(render(items))
    return int(any(i["state"] in ("bad", "warn") for i in items))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(asyncio.run(_cli()))
