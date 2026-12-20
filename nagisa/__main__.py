import asyncio
import logging

from .bot import NagisaBot
from .config import Config
from .core import Character
from .llm import LLM
from .memory import Memory


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    cfg = Config.load()
    llm = LLM(cfg.llm_provider, cfg.llm_base_url, cfg.llm_api_key, cfg.llm_proxy,
              thinking=cfg.llm_thinking)
    mem = Memory(cfg.data_dir / "nagisa.db")
    char = Character(cfg, llm, mem)
    try:
        if cfg.tg_token:
            nb = NagisaBot(char)
            tasks = [nb.run()]
            if cfg.qq_onebot_token:
                from .qq import QQBot
                char.qq = QQBot(char, nb.hub)       # 网页启动时会挂上 /onebot 入口
            await asyncio.gather(*tasks)
        else:                               # 没有 Telegram：只跑网页（+ QQ）
            from .webonly import main as web_main
            await web_main()
    finally:
        await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
