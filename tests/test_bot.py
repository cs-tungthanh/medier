"""Drive the router with fake updates and record what the bot would send."""

from datetime import datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, MessageEntity, Update, User

from medier.bot import build_ignored_router, build_router
from medier.config import Settings

OWNER = 111
STRANGER = 999


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent: list[SendMessage] = []

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        return Message(
            message_id=2, date=datetime.now(), chat=Chat(id=method.chat_id, type="private"), text=method.text
        )

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ALLOWED_USER_IDS", str(OWNER))
    session = RecordingSession()
    bot = Bot("123:abc", session=session)
    dp = Dispatcher()
    dp.include_router(build_router(Settings(_env_file=None)))
    dp.include_router(build_ignored_router())

    async def send(user_id, text, entities=None):
        msg = Message(
            message_id=1,
            date=datetime.now(),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="x"),
            text=text,
            entities=entities,
        )
        await dp.feed_update(bot, Update(update_id=1, message=msg))
        return [m.text for m in session.sent]

    return send


def _url(text):
    return [MessageEntity(type="url", offset=text.index("http"), length=len(text) - text.index("http"))]


async def test_stranger_is_ignored_and_logged(harness, caplog):
    caplog.set_level("INFO")
    assert await harness(STRANGER, "/start") == []
    assert f"ignored message from user id={STRANGER}" in caplog.text


async def test_start(harness):
    assert "Instagram or TikTok" in (await harness(OWNER, "/start"))[0]


async def test_supported_link(harness):
    text = "https://vm.tiktok.com/ZMabc/"
    assert await harness(OWNER, text, _url(text)) == ["Got your tiktok link. Downloading isn't built yet, coming soon."]


async def test_unsupported_link(harness):
    text = "https://youtube.com/watch?v=1"
    assert await harness(OWNER, text, _url(text)) == ["That link isn't supported yet."]


async def test_plain_text_gets_help(harness):
    assert "Instagram or TikTok" in (await harness(OWNER, "hi"))[0]
