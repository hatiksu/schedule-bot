import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession

import bot
import modules
from modules import homewidget


@pytest.mark.parametrize("fail_startup", [False, True])
def test_shutdown_closes_resources(monkeypatch, tmp_path, fail_startup):
    async def scenario():
        background_stopped = asyncio.Event()
        handler_stopped = asyncio.Event()

        async def worker(stopped):
            try:
                await asyncio.Future()
            finally:
                assert bot.db.conn is not None
                stopped.set()

        async def startup(_bot):
            await bot.db.connect()
            modules._tasks.append(asyncio.create_task(worker(background_stopped)))
            await homewidget.start_server()
            port = homewidget._runner.addresses[0][1]
            async with ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/") as response:
                    assert response.status == 200
            if fail_startup:
                raise RuntimeError("startup failed")

        async def poll(self, _bot, *, close_bot_session):
            assert not close_bot_session
            asyncio.create_task(worker(handler_stopped))
            await asyncio.sleep(0)

        async def close_session():
            assert bot.db.conn is None

        session = SimpleNamespace(close=AsyncMock(side_effect=close_session))
        monkeypatch.setattr(bot, "BOT_TOKEN", "test-token")
        monkeypatch.setattr(bot, "Bot", lambda *args, **kwargs: SimpleNamespace(session=session))
        monkeypatch.setattr(bot.db, "path", str(tmp_path / "test.sqlite"))
        monkeypatch.setattr(modules, "on_startup", startup)
        monkeypatch.setattr(modules, "setup", lambda dp: None)
        monkeypatch.setattr(bot.Dispatcher, "start_polling", poll)
        # A truthy port that binds to an ephemeral port in aiohttp.
        monkeypatch.setattr(homewidget, "WEB_PORT", "0")

        if fail_startup:
            with pytest.raises(RuntimeError, match="startup failed"):
                await bot.main()
        else:
            await bot.main()
            assert handler_stopped.is_set()
        assert background_stopped.is_set()
        assert modules._tasks == []
        assert homewidget._runner is None
        assert bot.db.conn is None
        session.close.assert_awaited_once()

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))


@pytest.mark.skipif(os.name == "nt", reason="aiogram installs asyncio signal handlers on POSIX")
@pytest.mark.parametrize("stop_signal", ["SIGINT", "SIGTERM"])
def test_real_dispatcher_stops_on_signal(stop_signal):
    script = """
import asyncio
import os
import signal
import sys
from unittest.mock import AsyncMock
import bot

async def polling(self, **kwargs):
    os.kill(os.getpid(), getattr(signal, sys.argv[1]))
    await asyncio.Future()

bot.BOT_TOKEN = "123456:fake-token"
bot.modules.setup = lambda dp: None
bot.modules.on_startup = AsyncMock()
bot.Dispatcher._polling = polling
asyncio.run(bot.main(bot._arm_shutdown_watchdog))
"""
    result = subprocess.run([sys.executable, "-c", script, stop_signal], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert "Polling stopped" in result.stderr
    assert "Bot resources closed" in result.stderr


def test_watchdog_exits_if_cleanup_stalls():
    script = """
import asyncio
import bot

async def stall():
    bot.SHUTDOWN_TIMEOUT = 0.1
    bot._arm_shutdown_watchdog()
    await asyncio.Future()

asyncio.run(stall())
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 1
    assert "Shutdown timed out" in result.stderr
