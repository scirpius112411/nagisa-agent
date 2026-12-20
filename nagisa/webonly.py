"""只跑网页（不连 Telegram）：本地 / 内网测试用。

  python -m nagisa.webonly
用独立的 .env 和 DATA_DIR，不要指向服务器上正在用的数据库。
"""
import asyncio
import os
import logging
import sys

from .config import Config
from .core import Character
from .llm import LLM
from .memory import Memory


async def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.environ.setdefault("NAGISA_WEBONLY", "1")       # 网页模式不需要 TG_TOKEN
    cfg = Config.load()
    llm = LLM(cfg.llm_provider, cfg.llm_base_url, cfg.llm_api_key, cfg.llm_proxy, thinking=cfg.llm_thinking)
    mem = Memory(cfg.data_dir / "nagisa.db")
    from .tts import TTSHub
    from .web import start_web
    char = Character(cfg, llm, mem)
    hub = TTSHub(cfg.data_dir / "tts_cache", cfg.tts_version) if cfg.tts_token else None
    if cfg.qq_onebot_token:
        from .qq import QQBot
        char.qq = QQBot(char, hub)
    runner = await start_web(char, hub)
    print(f"\n打开：http://127.0.0.1:{cfg.web_port}/{cfg.web_secret_path}/\n", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
