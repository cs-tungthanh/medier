"""Drive the routers with fake updates and record what the bot would send."""

import logging
from datetime import datetime
from itertools import count

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import SendMessage, SendVideo
from aiogram.types import Chat, Message, MessageEntity, Update, User

from medier.bot import build_ignored_router, build_router
from medier.config import Settings
from medier.video import TELEGRAM_VIDEO_LIMIT, VideoError

OWNER = 111
STRANGER = 999
TIKTOK = "https://vm.tiktok.com/ZMabc/"


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent: list[SendMessage | SendVideo] = []

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        if isinstance(method, SendVideo):
            assert method.video.path.is_file()
            assert method.thumbnail.path.is_file()
        return Message(
            message_id=2,
            date=datetime.now(),
            chat=Chat(id=method.chat_id, type="private"),
            text=method.text if isinstance(method, SendMessage) else None,
        )

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


@pytest.fixture
def make_bot(monkeypatch):
    """make_bot(allowed) -> send(user_id, text, entities=None, chat_type="private") returning this update's replies."""

    def factory(allowed: str = str(OWNER)):
        monkeypatch.setenv("BOT_TOKEN", "123:abc")
        monkeypatch.setenv("ALLOWED_USER_IDS", allowed)
        session = RecordingSession()
        bot = Bot("123:abc", session=session)
        dp = Dispatcher()
        dp.include_router(build_router(Settings(_env_file=None)))
        dp.include_router(build_ignored_router())
        update_ids = count(1)

        async def send(user_id, text, entities=None, chat_type="private"):
            session.sent.clear()  # only report replies to this update
            chat_id = user_id if chat_type == "private" else -100
            msg = Message(
                message_id=1,
                date=datetime.now(),
                chat=Chat(id=chat_id, type=chat_type),
                from_user=User(id=user_id, is_bot=False, first_name="x"),
                text=text,
                entities=entities,
            )
            await dp.feed_update(bot, Update(update_id=next(update_ids), message=msg))
            return [m.text if isinstance(m, SendMessage) else m for m in session.sent]

        return send

    return factory


@pytest.fixture
def send(make_bot):
    return make_bot()


def _url(text):
    start = text.index("http")
    return [MessageEntity(type="url", offset=start, length=len(text) - start)]


async def test_start(send):
    assert "Instagram or TikTok" in (await send(OWNER, "/start"))[0]


async def test_tiktok_sends_streaming_video_and_cleans_up(send, monkeypatch):
    def prepare_video(_download, url, folder):
        assert url == TIKTOK
        (folder / "video.mp4").write_bytes(b"video")
        (folder / "thumbnail.jpg").write_bytes(b"jpeg")
        return {"width": 720, "height": 1280, "duration": 12}

    monkeypatch.setattr("medier.video._prepare_video", prepare_video)
    (video,) = await send(OWNER, TIKTOK, _url(TIKTOK))

    assert isinstance(video, SendVideo)
    assert video.supports_streaming
    assert (video.width, video.height, video.duration) == (720, 1280, 12)
    assert video.thumbnail.path.parent == video.video.path.parent
    assert not video.video.path.parent.exists()


async def test_oversized_tiktok_gets_limit_message_and_is_cleaned_up(send, monkeypatch):
    folders = []

    def prepare_video(_download, _url, folder):
        folders.append(folder)
        with (folder / "video.mp4").open("wb") as video:
            video.truncate(TELEGRAM_VIDEO_LIMIT + 1)
        return {"width": 720, "height": 1280, "duration": 12}

    monkeypatch.setattr("medier.video._prepare_video", prepare_video)

    assert await send(OWNER, TIKTOK, _url(TIKTOK)) == ["This TikTok video exceeds Telegram's 50 MB upload limit."]
    assert len(folders) == 1
    assert not folders[0].exists()


async def test_tiktok_failure_cleans_up_and_omits_url_from_log(send, monkeypatch, caplog):
    folders = []

    def fail(_url, folder):
        folders.append(folder)
        (folder / "source.mp4.part").touch()
        raise VideoError("secret URL")

    monkeypatch.setattr("medier.bot.download_tiktok", fail)
    (reply,) = await send(OWNER, TIKTOK, _url(TIKTOK))

    assert "couldn't send that TikTok video" in reply
    assert len(folders) == 1
    assert not folders[0].exists()
    assert "secret URL" not in caplog.text


async def test_unsupported_link(send):
    text = "https://youtube.com/watch?v=1"
    assert await send(OWNER, text, _url(text)) == ["That link isn't supported yet."]


async def test_plain_text_gets_help(send):
    assert "Instagram or TikTok" in (await send(OWNER, "hi"))[0]


async def test_replies_are_per_update(send):
    assert len(await send(OWNER, "/start")) == 1
    url = "https://instagram.com/p/Cxyz/"
    assert await send(OWNER, url, _url(url)) == ["Got your instagram link. Downloading isn't built yet, coming soon."]


async def test_stranger_is_ignored_and_logged(send, caplog):
    caplog.set_level(logging.INFO)
    assert await send(STRANGER, "/start") == []
    assert f"ignored message from user id={STRANGER}" in caplog.text


async def test_stranger_with_supported_link_is_ignored(send, caplog):
    caplog.set_level(logging.INFO)
    assert await send(STRANGER, TIKTOK, _url(TIKTOK)) == []
    assert "request platform" not in caplog.text


@pytest.mark.parametrize("chat_type", ["group", "supergroup"])
async def test_owner_in_group_is_ignored(send, chat_type, caplog):
    caplog.set_level(logging.INFO)
    assert await send(OWNER, TIKTOK, _url(TIKTOK), chat_type=chat_type) == []
    assert f"in {chat_type} chat" in caplog.text


async def test_empty_allowlist_answers_nobody(make_bot):
    send = make_bot(allowed="")
    assert await send(OWNER, "/start") == []
    assert await send(OWNER, TIKTOK, _url(TIKTOK)) == []


async def test_request_log_has_no_url(send, caplog):
    caplog.set_level(logging.INFO)
    text = "https://www.instagram.com/p/Cxyz/?token=SECRET123"
    await send(OWNER, text, _url(text))
    assert f"request platform=instagram user={OWNER}" in caplog.text
    assert "SECRET123" not in caplog.text
