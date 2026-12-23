"""配置：从环境变量 / .env 读取。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """极简 .env 解析，避免多一个依赖。已存在的环境变量优先。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        os.environ.setdefault(key, val)


def _int_list(s: str) -> set[int]:
    return {int(x) for x in s.replace(" ", "").split(",") if x}


@dataclass
class Config:
    tg_token: str
    allowed_users: set[int]
    tg_proxy: str | None

    llm_provider: str          # "deepseek" / "openai"（任何 OpenAI 兼容接口）/ "anthropic"
    llm_base_url: str
    llm_api_key: str
    llm_model: str             # 对话用
    llm_aux_model: str         # 摘要/事实抽取用，可用便宜的模型
    llm_max_tokens: int
    llm_temperature: float
    llm_proxy: str | None
    llm_thinking: bool         # 仅 deepseek：是否开思考模式（默认关，角色扮演不需要）

    data_dir: Path
    timezone: str
    debounce_seconds: float
    summarize_threshold: int   # 未摘要消息超过这个数就触发整理
    summarize_batch: int       # 每次把最旧的多少条压进摘要
    proactive_enabled: bool = False
    proactive_interval_seconds: int = 900
    proactive_daily_limit: int = 1
    proactive_quiet_start: int = 23
    proactive_quiet_end: int = 8
    # ---- Web 前端 ----
    web_enabled: bool = False
    web_host: str = "127.0.0.1"
    web_port: int = 8780
    web_public_url: str = ""           # 外网网址，例如 https://chat.example.com；只给 /status 检查外网用
    web_secret_path: str = ""          # 安全入口，例如 k7Qx9...，访问 https://域名/<它>/
    web_password_hash: str = ""        # 由 python -m nagisa.admin web-setup 生成
    web_session_secret: str = ""
    web_chat_id: int = 0               # 网页和哪个 Telegram 聊天共用记忆
    web_assets_dir: Path = Path("/opt/nagisa/assets")
    web_cookie_secure: bool = True     # 本地内网 http 测试时设 WEB_COOKIE_SECURE=off
    # ---- 语音（W3）----
    tts_token: str = ""                # 家里 tts_worker 的访问令牌；留空 = 关闭语音
    tts_char: str = "nagisa"           # 网页当前角色对应 worker 里的哪个模型
    tts_version: str = "nagisa-e140"   # 换模型时改，旧缓存自动失效
    llm_vision: bool = True
    temper_enabled: bool = True
    char_id: str = "nagisa"
    # ---- QQ（OneBot v11 反向 WebSocket，配合 NapCat）----
    qq_onebot_token: str = ""             # 协议端连过来时带的 token；留空 = 不开 QQ
    qq_allowed_users: frozenset = frozenset()   # 允许聊天的 QQ 号
    qq_chat_id: int = 0                   # QQ 消息记在哪个聊天下；默认和 Telegram / 网页共用记忆
    qq_voice: bool = False                # 每轮回复后再发一条语音
    proactive_channel: str = "both"       # 主动消息：both 两边都发 / telegram / qq / auto（只发你最近说话的那边）
    char_name: str = "古河渚"
    char_short: str = "渚"
    char_tone: str = "丁寧で少し控えめな"
    # 辅助调用（翻译/表情/评分/摘要）可单独走另一家服务商；空 = 和主对话相同
    llm_aux_provider: str = ""
    llm_aux_base_url: str = ""
    llm_aux_api_key: str = ""
    prompts_dir: Path = field(default_factory=lambda: Path(__file__).parent / "prompts")

    @classmethod
    def load(cls) -> "Config":
        root = Path(os.environ.get("NAGISA_HOME", Path(__file__).resolve().parent.parent))
        _load_dotenv(root / ".env")
        def e(key: str, default=None):
            """空值（.env 里写了 KEY= 但没填）按没设置处理，用默认值。"""
            v = os.environ.get(key)
            return v if v not in (None, "") else default

        provider = e("LLM_PROVIDER", "openai").lower()
        default_base = {
            "anthropic": "https://api.anthropic.com",
            "deepseek": "https://api.deepseek.com",
        }.get(provider, "https://api.openai.com/v1")
        if provider not in ("anthropic", "deepseek", "openai"):
            raise SystemExit(f"未知 LLM_PROVIDER: {provider}")
        model = e("LLM_MODEL", "") or ("deepseek-flash" if provider == "deepseek" else "")
        if not model:
            raise SystemExit("LLM_MODEL 未设置")
        token = e("TG_TOKEN", "")
        if not token and not e("NAGISA_WEBONLY"):
            raise SystemExit("TG_TOKEN 未设置（只用网页的话用 python -m nagisa.webonly 启动）")

        data_dir = Path(e("DATA_DIR", str(root / "data")))
        data_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            tg_token=token,
            allowed_users=_int_list(e("ALLOWED_USERS", "")),
            tg_proxy=e("TG_PROXY") or None,
            llm_provider=provider,
            llm_base_url=e("LLM_BASE_URL", default_base).rstrip("/"),
            llm_api_key=e("LLM_API_KEY", ""),
            llm_model=model,
            llm_aux_model=e("LLM_AUX_MODEL", "") or model,
            llm_max_tokens=int(e("LLM_MAX_TOKENS", "600")),
            llm_temperature=float(e("LLM_TEMPERATURE", "0.8")),
            llm_vision=e("LLM_VISION", "on").lower() in ("on", "1", "true"),
            temper_enabled=e("TEMPER", "on").lower() in ("on", "1", "true"),
            llm_proxy=e("LLM_PROXY") or None,
            llm_thinking=e("LLM_THINKING", "off").lower() in ("on", "1", "true"),
            llm_aux_provider=(e("LLM_AUX_PROVIDER", "") or "").lower(),
            llm_aux_base_url=(e("LLM_AUX_BASE_URL", "") or {"deepseek": "https://api.deepseek.com",
                              "anthropic": "https://api.anthropic.com"}.get(
                              (e("LLM_AUX_PROVIDER", "") or "").lower(), "")).rstrip("/"),
            llm_aux_api_key=e("LLM_AUX_API_KEY", ""),
            data_dir=data_dir,
            timezone=e("TIMEZONE", "Asia/Taipei"),
            debounce_seconds=float(e("DEBOUNCE_SECONDS", "3")),
            summarize_threshold=int(e("SUMMARIZE_THRESHOLD", "40")),
            summarize_batch=int(e("SUMMARIZE_BATCH", "20")),
            proactive_enabled=e("PROACTIVE_ENABLED", "off").lower() in ("on", "1", "true"),
            proactive_interval_seconds=max(300, int(e("PROACTIVE_INTERVAL_SECONDS", "900"))),
            proactive_daily_limit=max(0, int(e("PROACTIVE_DAILY_LIMIT", "1"))),
            proactive_quiet_start=int(e("PROACTIVE_QUIET_START", "23")) % 24,
            proactive_quiet_end=int(e("PROACTIVE_QUIET_END", "8")) % 24,
            web_enabled=e("WEB_ENABLED", "off").lower() in ("on", "1", "true"),
            web_host=e("WEB_HOST", "127.0.0.1"),
            web_port=int(e("WEB_PORT", "8780")),
            web_public_url=e("WEB_PUBLIC_URL", "").rstrip("/"),
            web_secret_path=e("WEB_SECRET_PATH", "").strip("/"),
            web_password_hash=e("WEB_PASSWORD_HASH", ""),
            web_session_secret=e("WEB_SESSION_SECRET", ""),
            web_chat_id=int(e("WEB_CHAT_ID", "0") or 0) or min(_int_list(e("ALLOWED_USERS", "")) or {0}),
            web_assets_dir=Path(e("WEB_ASSETS_DIR", str(root / "assets"))),
            web_cookie_secure=e("WEB_COOKIE_SECURE", "on").lower() in ("on", "1", "true"),
            tts_token=e("TTS_WORKER_TOKEN", ""),
            tts_char=e("TTS_CHAR", "nagisa"),
            tts_version=e("TTS_VERSION", "nagisa-e140"),
            qq_onebot_token=e("QQ_ONEBOT_TOKEN", ""),
            qq_allowed_users=frozenset(_int_list(e("QQ_ALLOWED_USERS", ""))),
            qq_chat_id=int(e("QQ_CHAT_ID", "0") or 0) or int(e("WEB_CHAT_ID", "0") or 0) or min(_int_list(e("ALLOWED_USERS", "")) or {1}),
            qq_voice=e("QQ_VOICE", "off").lower() in ("on", "1", "true"),
            proactive_channel=e("PROACTIVE_CHANNEL", "both").lower(),
            char_id=e("CHAR_ID", "nagisa"),
            char_name=e("CHAR_NAME", "古河渚"),
            char_short=e("CHAR_SHORT", "渚"),
            char_tone=e("CHAR_TONE", "丁寧で少し控えめな"),
            prompts_dir=Path(e("PROMPTS_DIR", str(root / "nagisa" / "prompts"))),
        )


