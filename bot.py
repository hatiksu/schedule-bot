import asyncio
import logging
import os
from contextlib import AsyncExitStack
from threading import Timer
from collections.abc import Callable

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import modules
from config import BOT_TOKEN
from modules.updater import run_update
from utils.core import db


SHUTDOWN_TIMEOUT = 15
log = logging.getLogger(__name__)


def _arm_shutdown_watchdog() -> None:
    def exit_on_timeout() -> None:
        # Logging can itself be blocked when the process is stuck.
        try:
            os.write(2, b"Shutdown timed out; forcing process exit\n")
        finally:
            os._exit(1)

    watchdog = Timer(SHUTDOWN_TIMEOUT, exit_on_timeout)
    watchdog.daemon = True
    # Leave it armed through asyncio.run's executor drain and interpreter exit.
    watchdog.start()


async def _cancel_remaining_tasks(preexisting: set[asyncio.Task]) -> None:
    tasks = asyncio.all_tasks() - preexisting - {asyncio.current_task()}
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def main(on_shutdown: Callable[[], None] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан — создай .env по примеру .env.example")

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    preexisting = asyncio.all_tasks()
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(bot.session.close)
        cleanup.push_async_callback(db.close)
        # Includes in-flight aiogram handlers and jobs spawned by handlers.
        cleanup.push_async_callback(_cancel_remaining_tasks, preexisting)
        cleanup.push_async_callback(modules.on_shutdown)
        try:
            dp = Dispatcher(db=db, run_update=run_update)
            modules.setup(dp)
            await modules.on_startup(bot)
            await dp.start_polling(bot, close_bot_session=False)
        finally:
            if on_shutdown is not None:
                on_shutdown()
            log.info("Closing bot resources")
    log.info("Bot resources closed")


if __name__ == "__main__":
    asyncio.run(main(_arm_shutdown_watchdog))
