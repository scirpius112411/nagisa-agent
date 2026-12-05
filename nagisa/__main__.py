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
    try:
        await NagisaBot(Character(cfg, llm, mem)).run()
    finally:
        await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
