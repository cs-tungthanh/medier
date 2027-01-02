"""Drive the routers with fake updates and record what the bot would send."""

import asyncio
import logging
import os
import sqlite3
import subprocess
import threading
from datetime import datetime
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import ClientDecodeError, TelegramBadRequest, TelegramNetworkError
from aiogram.methods import (
    DeleteMessage,
    GetMe,
    SendAnimation,
    SendDocument,
    SendMediaGroup,
    SendMessage,
    SendPhoto,
    SendVideo,
    TelegramMethod,
)
from aiogram.types import Animation, Chat, Document, Message, MessageEntity, PhotoSize, Update, User, Video

from medier.bot import DOWNLOADING, MAX_PARALLEL_DOWNLOADS, build_ignored_router, build_router, startup_identity
from medier.cache import cache_key
from medier.compress import direct_link
from medier.config import Settings
from medier.download import DownloadFailed, Kind, MediaFile, Post
from medier.facebook import download_facebook
from medier.links import classify
from medier.tiktok import Slideshow
from medier.video import TELEGRAM_VIDEO_LIMIT, VideoError, VideoTooLarge

OWNER = 111
STRANGER = 999
TIKTOK = "https://vm.tiktok.com/ZMabc/"
INSTAGRAM = "https://www.instagram.com/reel/Cxyz/"
FACEBOOK = "https://www.facebook.com/reel/123"


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent: list[TelegramMethod] = []
        self.timeouts: list[tuple[str, int | None]] = []
        self.failing: tuple[type[TelegramMethod], ...] = ()
        self.silent = False

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        self.timeouts.append((type(method).__name__, timeout))
        if isinstance(method, self.failing):
            raise TelegramNetworkError(method=method, message="Request timeout error")
        if isinstance(method, DeleteMessage):
            return True
        if isinstance(method, SendVideo):
            # Files must still exist when they are uploaded (cleanup happens afterwards).
            if not isinstance(method.video, str):
                assert method.video.path.is_file()
            if method.thumbnail is not None:
                assert method.thumbnail.path.is_file()
        text = getattr(method, "text", None) or getattr(method, "caption", None)
        reply = Message(message_id=2, date=datetime.now(), chat=Chat(id=method.chat_id, type="private"), text=text)
        size = dict(width=720, height=1280)
        if isinstance(method, SendVideo | SendAnimation):
            fields = dict(file_id="video-id", file_unique_id="unique", duration=3, **size)
            if self.silent or isinstance(method, SendAnimation):
                # Telegram turns a video without sound into an animation, and also reports it as a document.
                media = {"animation": Animation(**fields), "document": Document(**fields)}
            else:
                media = {"video": Video(**fields)}
            return reply.model_copy(update=dict(**media, caption=method.caption))
        if isinstance(method, SendPhoto):
            photo = [PhotoSize(file_id="photo-id", file_unique_id="unique", **size)]
            return reply.model_copy(update={"photo": photo, "caption": method.caption})
        if isinstance(method, SendDocument):
            document = Document(file_id="document-id", file_unique_id="unique")
            return reply.model_copy(update={"document": document, "caption": method.caption})
        if isinstance(method, SendMediaGroup):
            result = []
            for i, item in enumerate(method.media):
                fields = dict(file_id=f"file-{i}", file_unique_id=f"id-{i}", width=720, height=1280)
                media = (
                    {"photo": [PhotoSize(**fields)]} if item.type == "photo" else {"video": Video(**fields, duration=5)}
                )
                result.append(reply.model_copy(update=dict(**media, caption=item.caption)))
            return result
        return reply.as_(bot)  # real responses are bound to the bot, so reply.edit_text() works

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


@pytest.fixture(autouse=True)
def cache_path(monkeypatch, tmp_path):
    path = tmp_path / "cache.sqlite"
    monkeypatch.setenv("CACHE_PATH", str(path))
    return path


@pytest.fixture
def make_bot(monkeypatch):
    """make_bot(allowed) -> send(user_id, text, entities=None, chat_type="private") returning this update's replies."""

    def factory(allowed: str = str(OWNER), fetcher=None):
        monkeypatch.setenv("BOT_TOKEN", "123:abc")
        monkeypatch.setenv("ALLOWED_USER_IDS", allowed)
        session = RecordingSession()
        bot = Bot("123:abc", session=session)
        dp = Dispatcher()
        dp.include_router(build_router(Settings(_env_file=None), fetcher=fetcher or _never_fetch))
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
            replies = session.sent
            # A status that was deleted again is not part of what the user is left with.
            if any(isinstance(m, DeleteMessage) for m in replies):
                replies = [m for m in replies if not isinstance(m, DeleteMessage) and _text(m) != DOWNLOADING]
            # Text for plain messages, the method object for everything else (videos, photos, edits, ...).
            return [m.text if isinstance(m, SendMessage) else m for m in replies]

        send.session = session

        return send

    return factory


def _text(method):
    return getattr(method, "text", None)


async def _never_fetch(url, workdir):
    raise AssertionError("unexpected download")


@pytest.fixture
def send(make_bot):
    return make_bot()


def _url(text):
    start = text.index("http")
    return [MessageEntity(type="url", offset=start, length=len(text) - start)]


async def test_router_passes_configured_browser_to_fetch(monkeypatch):
    seen = []

    async def fake_fetch(url, workdir, *, browser=None):
        seen.append(browser)
        raise DownloadFailed("stop")

    monkeypatch.setattr("medier.download.fetch", fake_fetch)
    monkeypatch.setenv("COOKIES_FROM_BROWSER", "firefox")
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ALLOWED_USER_IDS", str(OWNER))
    dp = Dispatcher()
    # No injected fetcher: this is the wiring the real bot runs.
    dp.include_router(build_router(Settings(_env_file=None)))
    message = Message(
        message_id=1,
        date=datetime.now(),
        chat=Chat(id=OWNER, type="private"),
        from_user=User(id=OWNER, is_bot=False, first_name="x"),
        text=INSTAGRAM,
        entities=_url(INSTAGRAM),
    )
    await dp.feed_update(Bot("123:abc", session=RecordingSession()), Update(update_id=1, message=message))
    assert seen == ["firefox"]


async def test_start(send):
    assert "Instagram, TikTok or Facebook Reel" in (await send(OWNER, "/start"))[0]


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


async def test_facebook_reel_is_sent_as_video(send, monkeypatch):
    def prepare_video(download, url, folder):
        assert (download, url) == (download_facebook, FACEBOOK)
        (folder / "video.mp4").write_bytes(b"video")
        return {"width": 720, "height": 1280, "duration": 12}

    monkeypatch.setattr("medier.video._prepare_video", prepare_video)
    (video,) = await send(OWNER, FACEBOOK, _url(FACEBOOK))
    assert isinstance(video, SendVideo)


async def test_facebook_failure_names_the_reel(send, monkeypatch):
    def fail(*_args):
        raise VideoError

    monkeypatch.setattr("medier.video._prepare_video", fail)
    (reply,) = await send(OWNER, FACEBOOK, _url(FACEBOOK))
    assert reply == "I couldn't send that Facebook reel. Check that it's a public video and try again."


@pytest.mark.parametrize("url", [TIKTOK, FACEBOOK])
async def test_unexpected_video_error_gets_reply_without_leaking(send, monkeypatch, caplog, url):
    def fail(*_args):
        raise TypeError("https://cdn.example/x?token=SECRET")

    monkeypatch.setattr("medier.video._prepare_video", fail)
    with caplog.at_level(logging.DEBUG):
        (reply,) = await send(OWNER, url, _url(url))
    assert reply.startswith("I couldn't send that")
    assert "SECRET" not in caplog.text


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
    assert "Instagram, TikTok or Facebook Reel" in (await send(OWNER, "hi"))[0]


async def test_replies_are_per_update(send):
    assert len(await send(OWNER, "/start")) == 1
    url = "https://youtube.com/watch?v=1"
    assert await send(OWNER, url, _url(url)) == ["That link isn't supported yet."]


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


def _calls(session):
    """(method name, text or caption) for each call the bot made."""
    return [(type(m).__name__, getattr(m, "text", None) or getattr(m, "caption", None)) for m in session.sent]


async def test_instagram_video_is_downloaded_and_sent(make_bot, tmp_path):
    seen = {}

    async def fetcher(url, workdir):
        seen["url"], seen["workdir"] = url, workdir
        assert workdir.is_dir()
        video = workdir / "reel.mp4"
        video.write_bytes(b"mp4")
        return Post([MediaFile(video, Kind.VIDEO, 720, 1280, 15)], uploader="someone")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session) == [
        ("SendMessage", "⏳ Downloading…"),
        ("SendVideo", "@someone"),
        ("DeleteMessage", None),
    ]
    video = send.session.sent[1]
    assert (video.width, video.height, video.duration, video.supports_streaming) == (720, 1280, 15, True)
    assert seen["url"] == INSTAGRAM
    assert not Path(seen["workdir"]).exists(), "working folder must be removed"


async def test_instagram_photo_is_sent_as_photo(make_bot):
    async def fetcher(url, workdir):
        photo = workdir / "p.jpg"
        photo.write_bytes(b"jpg")
        return Post([MediaFile(photo, Kind.PHOTO)])

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert [name for name, _ in _calls(send.session)] == ["SendMessage", "SendPhoto", "DeleteMessage"]


async def test_download_failure_is_shown_to_user(make_bot):
    folders = []

    async def fetcher(url, workdir):
        folders.append(workdir)
        (workdir / "yt_dlp_left").mkdir()  # what a killed cookie reader leaves behind
        (workdir / "yt_dlp_left" / "temporary.sqlite").write_bytes(b"cookies")
        raise DownloadFailed("That post needs a login (private or age-restricted).")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session) == [
        ("SendMessage", "⏳ Downloading…"),
        ("EditMessageText", "❌ That post needs a login (private or age-restricted)."),
    ]
    assert not folders[0].exists()


async def test_unexpected_error_does_not_leak_details(make_bot, caplog):
    caplog.set_level(logging.INFO)

    async def fetcher(url, workdir):
        raise RuntimeError("internal detail while fetching https://cdn/x.jpg?token=SECRET")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session)[-1] == ("EditMessageText", "❌ Something went wrong. Check the bot's log.")
    assert "RuntimeError: internal detail while fetching <url>" in caplog.text
    assert "SECRET" not in caplog.text
    assert "Traceback" not in caplog.text, "tracebacks only at DEBUG"


async def test_oversized_photo_is_sent_as_document(make_bot):
    async def fetcher(url, workdir):
        photo = workdir / "big.jpg"
        photo.write_bytes(b"jpg")
        return Post([MediaFile(photo, Kind.DOCUMENT, 8000, 6000)])

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert [name for name, _ in _calls(send.session)] == ["SendMessage", "SendDocument", "DeleteMessage"]


@pytest.mark.parametrize(("count", "sizes"), [(2, [2]), (10, [10]), (11, [10, 1]), (20, [10, 10])])
async def test_mixed_album(make_bot, count, sizes):
    async def fetcher(url, workdir):
        files = []
        for i in range(count):
            path = workdir / str(i)
            path.write_bytes(b"media")
            files.append(MediaFile(path, Kind.VIDEO if i % 2 else Kind.PHOTO, 720, 1280, 9))
        return Post(files, uploader="owner", caption="a" * 1100)

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    batches = send.session.sent[1:-1]
    groups = [getattr(method, "media", [method]) for method in batches]
    assert list(map(len, groups)) == sizes
    items = [item for group in groups for item in group]
    assert [item.caption for item in items] == [("@owner\n\n" + "a" * 1100)[:1024]] + [None] * (count - 1)
    assert [getattr(item, "media", getattr(item, "photo", None)).path.name for item in items] == list(
        map(str, range(count))
    )
    assert items[1].supports_streaming and items[1].duration == 9


async def test_document_preserves_album_order(make_bot):
    async def fetcher(url, workdir):
        kinds = [Kind.PHOTO, Kind.VIDEO, Kind.DOCUMENT, Kind.PHOTO]
        return Post([MediaFile(workdir / str(i), kind) for i, kind in enumerate(kinds)], caption="once")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session)[1:-1] == [("SendMediaGroup", None), ("SendDocument", None), ("SendPhoto", None)]
    assert send.session.sent[1].media[0].caption == "once"


async def test_long_emoji_caption(make_bot):
    async def fetcher(url, workdir):
        return Post([MediaFile(workdir / "1.jpg", Kind.PHOTO)], uploader="ab", caption="😀" * 1100)

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert send.session.sent[1].caption == ("@ab\n\n" + "😀" * 1100)[:1024]


async def test_skipped_item_note_after_media(make_bot):
    async def fetcher(url, workdir):
        return Post([MediaFile(workdir / "1.jpg", Kind.PHOTO)], skipped=("Item 2 skipped: over 50 MB",))

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session)[1:-1] == [("SendPhoto", None), ("SendMessage", "Item 2 skipped: over 50 MB")]


async def test_unpaired_surrogate_in_caption(make_bot):
    async def fetcher(url, workdir):
        return Post([MediaFile(workdir / "1.jpg", Kind.PHOTO)], caption="hello\ud83d!")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert send.session.sent[1].caption == "hello!"


@pytest.mark.parametrize("link", ["https://www.tiktok.com/@user/photo/123?tracking=1", TIKTOK])
async def test_tiktok_slideshow(send, monkeypatch, link):
    import io
    import json

    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.tiktok import TikTokVMIE

    target = "https://www.tiktok.com/@user/photo/123"
    monkeypatch.setattr(TikTokVMIE, "_request_webpage", lambda *a, **kw: SimpleNamespace(url=target))
    urls = [f"https://cdn/{i}.jpg" for i in range(12)]
    seen = []

    def gallery(cmd, **kwargs):
        assert cmd[-1] == target
        meta = {"user": "user", "desc": "trip", "type": "image"}
        return SimpleNamespace(stdout=json.dumps([[3, url, meta] for url in urls]))

    def read(self, url):
        seen.append(url)
        return io.BytesIO(b"jpeg")

    monkeypatch.setattr("medier.download.subprocess.run", gallery)
    monkeypatch.setattr("medier.download.probe", lambda path: (320, 480, None))
    monkeypatch.setattr(YoutubeDL, "urlopen", read)
    albums = await send(OWNER, link, _url(link))
    assert seen == urls
    assert [len(batch.media) for batch in albums] == [10, 2]
    assert albums[0].media[0].caption == "@user\n\ntrip"
    assert albums[1].media[0].caption is None
    assert not albums[0].media[0].media.path.exists()


@pytest.mark.parametrize(("photos", "method"), [(1, SendPhoto), (2, SendMediaGroup)])
async def test_failed_slideshow_upload_is_not_called_a_video(send, monkeypatch, photos, method):
    def resolve(_url, _folder):
        raise Slideshow("https://www.tiktok.com/@user/photo/123")

    async def fetch_slides(_url, workdir):
        files = []
        for i in range(photos):
            path = workdir / f"{i}.jpg"
            path.write_bytes(b"jpeg")
            files.append(MediaFile(path, Kind.PHOTO))
        return Post(files)

    monkeypatch.setattr("medier.bot.download_tiktok", resolve)
    monkeypatch.setattr("medier.download.fetch_slides", fetch_slides)
    send.session.failing = (method,)
    replies = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert replies[-1] == "The TikTok slideshow upload timed out. Please try again."


@pytest.mark.parametrize(
    ("kinds", "method"),
    [
        ([Kind.PHOTO, Kind.PHOTO], "SendMediaGroup"),
        ([Kind.PHOTO], "SendPhoto"),
        ([Kind.VIDEO], "SendVideo"),
        ([Kind.DOCUMENT], "SendDocument"),
    ],
)
async def test_media_uploads_get_a_longer_timeout(make_bot, kinds, method):
    async def fetcher(url, workdir):
        files = []
        for i, kind in enumerate(kinds):
            path = workdir / str(i)
            path.write_bytes(b"media")
            files.append(MediaFile(path, kind))
        return Post(files)

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert dict(send.session.timeouts)[method] == 300
    assert dict(send.session.timeouts)["SendMessage"] is None  # text keeps the default


async def test_failed_slideshow_download_is_logged_and_not_called_a_video(send, monkeypatch, caplog):
    def resolve(_url, _folder):
        raise Slideshow("https://www.tiktok.com/@user/photo/123")

    monkeypatch.setattr("medier.bot.download_tiktok", resolve)
    monkeypatch.setattr("medier.download.subprocess.run", lambda *_a, **_kw: SimpleNamespace(stdout="[]"))
    caplog.set_level(logging.INFO)
    (reply,) = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert reply.startswith("Couldn't download that TikTok slideshow")
    assert "video" not in reply
    assert "public" not in reply
    assert "slideshow download failed platform=tiktok: Couldn't find any photo" in caplog.text


async def test_oversized_facebook_reel_offers_link_without_logging_it(send, monkeypatch, caplog):
    def skipped(url, folder):
        raise VideoTooLarge(direct_link("https://cdn/clip.mp4?secret=token"))

    monkeypatch.setattr("medier.bot.download_facebook", skipped)
    caplog.set_level(logging.INFO)
    (reply,) = await send(OWNER, FACEBOOK, _url(FACEBOOK))
    assert reply.startswith("This Facebook reel exceeds Telegram's 50 MB upload limit.")
    assert "https://cdn/clip.mp4?secret=token" in reply
    assert "secret" not in caplog.text


async def test_oversized_tiktok_offers_no_link(send, monkeypatch):
    def extract(_self, url, download=True, **_kwargs):
        # yt-dlp returns normally when it skips a file over max_filesize.
        return {"url": "https://example.com/video.mp4"}

    monkeypatch.setattr("medier.tiktok.YoutubeDL.extract_info", extract)
    link = "https://www.tiktok.com/@user/video/123"
    (reply,) = await send(OWNER, link, _url(link))
    assert reply == "This TikTok video exceeds Telegram's 50 MB upload limit."


@pytest.mark.parametrize(("link", "downloader"), [(TIKTOK, "download_tiktok"), (FACEBOOK, "download_facebook")])
async def test_video_uploads_get_the_album_timeout(send, monkeypatch, link, downloader):
    def prepare(_download, _url, folder):
        (folder / "video.mp4").write_bytes(b"mp4")
        return {"width": 160, "height": 320, "duration": 1}

    monkeypatch.setattr("medier.video._prepare_video", prepare)
    await send(OWNER, link, _url(link))
    assert dict(send.session.timeouts)["SendVideo"] == 300


async def test_video_uploads_do_not_hold_a_download_slot(send, monkeypatch):
    prepared, release = [], asyncio.Event()

    def prepare(_download, url, folder):
        prepared.append(url)
        (folder / "video.mp4").write_bytes(b"mp4")
        return {"width": 160, "height": 320, "duration": 1}

    record = send.session.make_request

    async def stalled_upload(bot, method, timeout=None):
        if isinstance(method, SendVideo):
            await release.wait()
        return await record(bot, method, timeout)

    monkeypatch.setattr("medier.video._prepare_video", prepare)
    monkeypatch.setattr(send.session, "make_request", stalled_upload)
    jobs = [asyncio.create_task(send(OWNER, TIKTOK, _url(TIKTOK))) for _ in range(MAX_PARALLEL_DOWNLOADS + 1)]
    try:
        async with asyncio.timeout(5):
            while len(prepared) < len(jobs):
                await asyncio.sleep(0.01)
    finally:
        release.set()
        await asyncio.gather(*jobs)


@pytest.mark.parametrize("url", [TIKTOK, FACEBOOK])
@pytest.mark.parametrize("failing", [False, True])
async def test_video_status_is_posted_first_and_removed(send, monkeypatch, url, failing):
    monkeypatch.setattr("medier.video._prepare_video", _unexpected if failing else _prepare)
    await send(OWNER, url, _url(url))
    calls = _calls(send.session)
    assert calls[0] == ("SendMessage", "⏳ Downloading…")
    assert [name for name, _ in calls] == ["SendMessage", "SendMessage" if failing else "SendVideo", "DeleteMessage"]


@pytest.mark.parametrize("third", [TIKTOK, FACEBOOK])
@pytest.mark.parametrize(
    "holders",
    [
        ["https://www.tiktok.com/@user/photo/1", "https://www.tiktok.com/@user/photo/2"],
        ["https://www.instagram.com/p/one/", "https://www.instagram.com/p/two/"],
    ],
    ids=["slideshows", "instagram"],
)
async def test_video_waits_visibly_while_both_slots_are_held(make_bot, monkeypatch, holders, third):
    assert len(holders) == MAX_PARALLEL_DOWNLOADS
    holding, release, started = [], {url: asyncio.Event() for url in holders}, threading.Event()

    async def stall(url, _workdir):
        holding.append(url)
        await release[url].wait()
        raise DownloadFailed("stop")

    def prepare(_download, url, folder):
        if url in holders:
            raise Slideshow(url)
        started.set()
        return _prepare(_download, url, folder)

    monkeypatch.setattr("medier.video._prepare_video", prepare)
    monkeypatch.setattr("medier.download.fetch_slides", stall)
    send = make_bot(fetcher=stall)
    jobs = []
    try:
        async with asyncio.timeout(5):
            for url in holders:
                jobs.append(asyncio.create_task(send(OWNER, url, _url(url))))
                while url not in holding:
                    await asyncio.sleep(0.01)
            jobs.append(asyncio.create_task(send(OWNER, third, _url(third))))
            # Long enough for an unlimited download to start.
            assert not await asyncio.to_thread(started.wait, 0.2)
            assert _calls(send.session) == [("SendMessage", "⏳ Downloading…")]

            release[holders[0]].set()
            await jobs[-1]
            assert "SendVideo" in [name for name, _ in _calls(send.session)]
            assert not release[holders[1]].is_set()
    finally:
        for event in release.values():
            event.set()
        await asyncio.gather(*jobs)


LONG_LINK = direct_link("https://cdn/" + "a" * 1200 + ".mp4")


async def test_each_skipped_link_gets_its_own_message(make_bot):
    notes = tuple(f"Item {n} skipped: The video exceeds Telegram's 50 MB limit.{LONG_LINK}" for n in (2, 3, 4, 5))

    async def fetcher(url, workdir):
        return Post([MediaFile(workdir / "1.jpg", Kind.PHOTO)], skipped=notes)

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert [text for name, text in _calls(send.session) if name == "SendMessage"][1:] == list(notes)


async def test_each_link_gets_its_own_message_when_every_item_fails(make_bot):
    notes = [f"Item {n} skipped: The video exceeds Telegram's 50 MB limit.{LONG_LINK}" for n in (1, 2, 3, 4)]

    async def fetcher(url, workdir):
        raise DownloadFailed("\n".join(notes))

    send = make_bot(fetcher=fetcher)
    replies = await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert replies[1].text == f"❌ {notes[0]}"
    assert replies[2:] == notes[1:]


async def test_cached_album_survives_restart_without_download(make_bot):
    async def fetcher(url, folder):
        return Post([MediaFile(folder / "a.jpg", Kind.PHOTO), MediaFile(folder / "b.mp4", Kind.VIDEO)], "ab", "trip")

    await make_bot(fetcher=fetcher)(OWNER, INSTAGRAM, _url(INSTAGRAM))
    variant = "https://instagram.com/p/Cxyz?igsh=different"
    (album,) = await make_bot()(OWNER, variant, _url(variant))
    assert [item.media for item in album.media] == ["file-0", "file-1"]
    assert album.media[0].caption == "@ab\n\ntrip"


async def test_stale_file_id_refreshes_and_partial_posts_are_never_cached(make_bot, monkeypatch):
    attempts = []

    async def fetcher(url, folder):
        attempts.append(url)
        path = folder / "v.mp4"
        path.touch()
        skipped = ("Item skipped",) if len(attempts) == 1 else ()
        return Post([MediaFile(path, Kind.VIDEO)], skipped=skipped)

    send = make_bot(fetcher=fetcher)
    for _ in range(2):
        await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert len(attempts) == 2
    (cached,) = await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert cached.video == "video-id"
    original = send.session.make_request

    async def reject_cached(bot, method, timeout=None):
        if isinstance(method, SendVideo) and isinstance(method.video, str):
            raise TelegramBadRequest(method=method, message="wrong file identifier")
        return await original(bot, method, timeout)

    monkeypatch.setattr(send.session, "make_request", reject_cached)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert len(attempts) == 3


def test_cache_keys_isolate_chats_and_platforms():
    link = classify("https://instagram.com/p/123/")
    key = cache_key(link, 1, 2)
    assert key and key != cache_key(link, 1, 3)
    assert key != cache_key(link, 2, 2)
    assert key != cache_key(classify("https://tiktok.com/@ab/photo/123"), 1, 2)
    assert cache_key(classify("https://instagram.com/ab/"), 1, 2) is None
    assert "ZMabc" not in cache_key(classify(TIKTOK), 1, 2)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("https://www.instagram.com/reel/Cxyz/", "https://instagram.com/ab/p/Cxyz?igsh=1"),
        ("https://www.tiktok.com/@user/photo/123", "https://www.tiktok.com/@/photo/123"),
        ("https://www.facebook.com/reel/123", "https://m.facebook.com/reels/123/?mibextid=x"),
    ],
)
def test_spellings_of_one_post_share_a_cache_key(first, second):
    assert cache_key(classify(first), 1, 2) == cache_key(classify(second), 1, 2) is not None


@pytest.mark.parametrize("kind", ["r", "v"])
def test_facebook_share_link_is_cached_without_its_token(kind):
    key = cache_key(classify(f"https://www.facebook.com/share/{kind}/AbC-123/"), 1, 2)
    assert key and "AbC-123" not in key


def _prepare(_download, _url, folder):
    (folder / "video.mp4").write_bytes(b"mp4")
    return {"width": 160, "height": 320, "duration": 1}


def _unexpected(*_args):
    raise AssertionError("unexpected download")


@pytest.mark.parametrize("link", [TIKTOK, FACEBOOK])
async def test_cached_video_is_resent_without_download(make_bot, monkeypatch, link):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    await make_bot()(OWNER, link, _url(link))
    monkeypatch.setattr("medier.video._prepare_video", _unexpected)
    send = make_bot()
    (video,) = await send(OWNER, link, _url(link))
    assert video.video == "video-id"
    assert send.session.timeouts == [("SendVideo", 300)]


async def test_cached_silent_video_is_resent_as_animation(make_bot, monkeypatch):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    send = make_bot()
    send.session.silent = True
    await send(OWNER, TIKTOK, _url(TIKTOK))
    monkeypatch.setattr("medier.video._prepare_video", _unexpected)
    for _ in range(2):
        (animation,) = await send(OWNER, TIKTOK, _url(TIKTOK))
        assert isinstance(animation, SendAnimation)
        assert animation.animation == "video-id"


async def test_cached_slideshow_replays_every_album(make_bot, monkeypatch):
    def resolve(_url, _folder):
        raise Slideshow("https://www.tiktok.com/@user/photo/123")

    async def fetch_slides(_url, workdir):
        files = []
        for i in range(11):
            path = workdir / f"{i}.jpg"
            path.write_bytes(b"jpeg")
            files.append(MediaFile(path, Kind.PHOTO))
        return Post(files, "user", "trip")

    monkeypatch.setattr("medier.bot.download_tiktok", resolve)
    monkeypatch.setattr("medier.download.fetch_slides", fetch_slides)
    await make_bot()(OWNER, TIKTOK, _url(TIKTOK))
    monkeypatch.setattr("medier.bot.download_tiktok", _unexpected)
    album, single = await make_bot()(OWNER, TIKTOK, _url(TIKTOK))
    assert [item.media for item in album.media] == [f"file-{i}" for i in range(10)]
    assert album.media[0].caption == "@user\n\ntrip"
    assert (single.photo, single.caption) == ("photo-id", None)


async def test_converted_video_is_cached(make_bot, monkeypatch, cache_path):
    async def fetcher(url, workdir):
        video = workdir / "1.compressed.mp4"
        video.write_bytes(b"fitted")
        return Post([MediaFile(video, Kind.VIDEO, 720, 1280, 15)])

    await make_bot(fetcher=fetcher)(OWNER, INSTAGRAM, _url(INSTAGRAM))
    (video,) = await make_bot()(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert video.video == "video-id"
    assert b"fitted" not in cache_path.read_bytes()


async def test_direct_link_reply_is_not_cached(make_bot, monkeypatch):
    calls = []

    def too_large(_download, url, _folder):
        calls.append(url)
        raise VideoTooLarge(direct_link("https://cdn/clip.mp4"))

    monkeypatch.setattr("medier.video._prepare_video", too_large)
    send = make_bot()
    for _ in range(2):
        (reply,) = await send(OWNER, FACEBOOK, _url(FACEBOOK))
        assert "https://cdn/clip.mp4" in reply
    assert len(calls) == 2


async def test_album_that_failed_midway_is_not_cached(make_bot):
    calls = []

    async def fetcher(url, workdir):
        calls.append(url)
        files = []
        for i in range(11):
            path = workdir / f"{i}.jpg"
            path.write_bytes(b"jpeg")
            files.append(MediaFile(path, Kind.PHOTO))
        return Post(files)

    send = make_bot(fetcher=fetcher)
    send.session.failing = (SendPhoto,)  # the second batch
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    send.session.failing = ()
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert len(calls) == 2


async def test_cached_send_failure_is_reported_and_keeps_the_entry(make_bot, monkeypatch, caplog):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    send = make_bot()
    await send(OWNER, TIKTOK, _url(TIKTOK))
    monkeypatch.setattr("medier.video._prepare_video", _unexpected)
    send.session.failing = (SendVideo,)
    replies = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert replies[-1] == "I couldn't send that post. Please try again."
    assert "cached delivery failed platform=tiktok error=TelegramNetworkError" in caplog.text
    send.session.failing = ()
    (video,) = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert video.video == "video-id"


async def test_partly_expired_album_asks_for_the_link_again(make_bot, monkeypatch):
    calls = []

    async def fetcher(url, workdir):
        calls.append(url)
        files = []
        for i in range(11):
            path = workdir / f"{i}.jpg"
            path.write_bytes(b"jpeg")
            files.append(MediaFile(path, Kind.PHOTO))
        return Post(files)

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    original = send.session.make_request

    async def reject_second_batch(bot, method, timeout=None):
        if isinstance(method, SendPhoto) and isinstance(method.photo, str):
            raise TelegramBadRequest(method=method, message="wrong file identifier")
        return await original(bot, method, timeout)

    monkeypatch.setattr(send.session, "make_request", reject_second_batch)
    replies = await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert replies[-1] == "Part of this album expired. Send the link again to refresh it."
    assert len(calls) == 1
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert len(calls) == 2


async def test_unusable_cache_does_not_block_delivery(make_bot, monkeypatch, cache_path):
    cache_path.mkdir()  # SQLite cannot open a directory
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    (video,) = await make_bot()(OWNER, TIKTOK, _url(TIKTOK))
    assert isinstance(video, SendVideo)


async def test_cached_post_with_document_replays_without_download(make_bot):
    calls = []

    async def fetcher(url, workdir):
        calls.append(url)
        kinds = [Kind.PHOTO, Kind.VIDEO, Kind.DOCUMENT]
        return Post([MediaFile(workdir / str(i), kind) for i, kind in enumerate(kinds)], caption="once")

    send = make_bot(fetcher=fetcher)
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    album, document = await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert len(calls) == 1
    assert [item.media for item in album.media] == ["file-0", "file-1"]
    assert document.document == "document-id"


@pytest.mark.parametrize(
    "payload", ["not json", "3", '[null, [["bogus", "x"]]]', "[null, []]", '[null, [["photo", 5]]]']
)
async def test_unreadable_cache_entry_is_downloaded_again(make_bot, monkeypatch, cache_path, payload):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    with sqlite3.connect(cache_path) as db:
        db.execute("CREATE TABLE posts (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("INSERT INTO posts VALUES (?, ?)", (cache_key(classify(TIKTOK), 123, OWNER), payload))
    send = make_bot()
    (video,) = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert isinstance(video, SendVideo) and not isinstance(video.video, str)


async def test_cache_file_is_private_in_a_shared_folder(make_bot, monkeypatch, cache_path):
    cache_path.parent.chmod(0o755)
    old = os.umask(0o022)
    try:
        monkeypatch.setattr("medier.video._prepare_video", _prepare)
        await make_bot()(OWNER, TIKTOK, _url(TIKTOK))
    finally:
        os.umask(old)
    assert cache_path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("platform", ["tiktok", "facebook"])
@pytest.mark.parametrize(
    ("error", "expected", "logged"),
    [
        ("You do not have permission to view this post. Log into an account", "needs a login", "permission"),
        ("Video not available, status code 0 https://cdn/x?sig=SECRET", "I couldn't send that", "status code 0"),
        ("Unsupported URL: https://example.org/?SECRET", "isn't supported", "Unsupported URL"),
        ("HTTP Error 429: Too Many Requests", "rate-limiting", "429"),
        ("Requested format is not available", "I couldn't send that", "format"),
    ],
)
async def test_video_extraction_error_reply_and_log(send, monkeypatch, caplog, platform, error, expected, logged):
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    def fail(*args, **kwargs):
        raise DownloadError(error)

    monkeypatch.setattr(YoutubeDL, "extract_info", fail)
    caplog.set_level(logging.INFO)
    url = "https://www.tiktok.com/@user/video/123" if platform == "tiktok" else FACEBOOK
    (reply,) = await send(OWNER, url, _url(url))
    assert expected in reply
    assert logged in caplog.text and "SECRET" not in reply + caplog.text


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("HttpError: '404 Not Found'", "doesn't exist"),
        ("AuthRequired: authenticated cookies needed to log in", "login"),
    ],
)
async def test_slideshow_site_error_is_explained(send, monkeypatch, error, expected):
    def resolve(_url, _folder):
        raise Slideshow("https://www.tiktok.com/@user/photo/123")

    def gallery(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, "gallery-dl", stderr=error.encode())

    monkeypatch.setattr("medier.bot.download_tiktok", resolve)
    monkeypatch.setattr("medier.download.subprocess.run", gallery)
    (reply,) = await send(OWNER, TIKTOK, _url(TIKTOK))
    assert expected in reply and "video" not in reply


async def test_startup_retries_network_failure(monkeypatch):
    owner = User(id=42, is_bot=True, first_name="example")
    client = AsyncMock()
    client.me.side_effect = [TelegramNetworkError(method=GetMe(), message="offline")] * 8 + [owner]
    sleep = AsyncMock()
    monkeypatch.setattr("medier.bot.asyncio.sleep", sleep)
    assert await startup_identity(client) == owner
    assert [call.args[0] for call in sleep.await_args_list] == [1, 2, 4, 8, 16, 32, 60, 60]


@pytest.mark.parametrize(
    ("kind", "failure", "message", "expected"),
    [
        ("video", TelegramNetworkError, "Request timeout error", "The TikTok video upload timed out."),
        ("facebook", TelegramNetworkError, "Request timeout error", "The Facebook reel upload timed out."),
        ("slideshow", TelegramNetworkError, "ServerDisconnectedError", "The TikTok slideshow upload lost its"),
        ("slideshow", TelegramBadRequest, "invalid file", "I couldn't send that TikTok slideshow."),
        ("instagram", TelegramNetworkError, "Request timeout error", "The Instagram upload timed out."),
    ],
)
async def test_upload_failure_reply(make_bot, monkeypatch, caplog, kind, failure, message, expected):
    async def album(url, workdir, **_kwargs):
        files = [MediaFile(workdir / f"{i}.jpg", Kind.PHOTO) for i in range(2)]
        for file in files:
            file.path.write_bytes(b"jpeg")
        return Post(files)

    def prepare(download, url, folder):
        if kind == "slideshow":
            raise Slideshow("https://www.tiktok.com/@user/photo/123")
        (folder / "video.mp4").write_bytes(b"video")
        return {}

    send = make_bot(fetcher=album)
    original = send.session.make_request

    async def reject(bot, method, timeout=None):
        if isinstance(method, SendMediaGroup | SendVideo):
            raise failure(method=method, message=f"{message} https://api.telegram.org/bot123:abc/x?SECRET")
        return await original(bot, method, timeout)

    monkeypatch.setattr(send.session, "make_request", reject)
    monkeypatch.setattr("medier.download.fetch_slides", album)
    monkeypatch.setattr("medier.video._prepare_video", prepare)
    url = {"facebook": FACEBOOK, "instagram": INSTAGRAM}.get(kind, TIKTOK)
    replies = await send(OWNER, url, _url(url))
    text = replies[-1].text if kind == "instagram" else replies[-1]
    assert text.removeprefix("❌ ").startswith(expected)
    assert "public" not in text
    assert "SECRET" not in text + caplog.text and "123:abc" not in caplog.text


async def test_tiktok_page_without_video_data_is_not_called_removed(send, monkeypatch):
    from yt_dlp.extractor.tiktok import TikTokIE

    # yt-dlp's own catch-all: status 0 only means the page carried no video data.
    monkeypatch.setattr(TikTokIE, "_extract_web_data_and_status", lambda *_a, **_kw: ({}, 0))
    url = "https://www.tiktok.com/@user/video/123"
    (reply,) = await send(OWNER, url, _url(url))
    assert reply == "I couldn't send that TikTok video. Check that it's a public video and try again."


@pytest.mark.parametrize("path", ["natgeo", "natgeo/posts/123", "watch/?v=1"])
async def test_facebook_link_that_is_not_a_reel_is_unsupported(send, monkeypatch, path):
    from yt_dlp import YoutubeDL

    def no_request(*_args, **_kwargs):
        raise AssertionError("unexpected request")

    monkeypatch.setattr(YoutubeDL, "urlopen", no_request)
    monkeypatch.setattr(YoutubeDL, "extract_info", no_request)
    url = "https://www.facebook.com/" + path
    (reply,) = await send(OWNER, url, _url(url))
    assert reply == "That Facebook link isn't supported. Send a link to a reel."


# The status is a courtesy: it must never cost a delivery, and must not be left behind.


def _break(session, method, error):
    """Make one Telegram method raise `error` on every call."""
    real = session.make_request

    async def make_request(bot, m, timeout=None):
        if isinstance(m, method) and (method is not SendMessage or m.text == DOWNLOADING):
            session.sent.append(m)
            raise error(m)
        return await real(bot, m, timeout)

    session.make_request = make_request


TWO_TIKTOKS = "https://vm.tiktok.com/ZMabc/ https://vm.tiktok.com/ZMdef/"
TWO_URLS = [
    MessageEntity(type="url", offset=0, length=27),
    MessageEntity(type="url", offset=28, length=27),
]
DELETE_ERRORS = {
    "bad-request": lambda m: TelegramBadRequest(method=m, message="message to delete not found"),
    "network": lambda m: TelegramNetworkError(method=m, message="Request timeout error"),
    # A gateway page instead of Bot API JSON. Not a TelegramAPIError.
    "decode": lambda m: ClientDecodeError("Failed to decode object", ValueError("Expecting value"), "<html>502</html>"),
}


async def test_every_video_status_in_a_message_is_removed(send, monkeypatch):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    await send(OWNER, TWO_TIKTOKS, TWO_URLS)
    assert [name for name, _ in _calls(send.session)] == [
        "SendMessage",
        "SendVideo",
        "DeleteMessage",
        "SendMessage",
        "SendVideo",
        "DeleteMessage",
    ]


@pytest.mark.parametrize("error", DELETE_ERRORS.values(), ids=DELETE_ERRORS)
async def test_failed_status_delete_keeps_the_next_link(send, monkeypatch, error):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    _break(send.session, DeleteMessage, error)
    await send(OWNER, TWO_TIKTOKS, TWO_URLS)
    assert [name for name, _ in _calls(send.session)].count("SendVideo") == 2


async def test_failed_instagram_status_delete_keeps_the_next_link(make_bot, tmp_path):
    async def fetch(url, workdir):
        path = workdir / "a.jpg"
        path.write_bytes(b"jpeg")
        return Post([MediaFile(path, Kind.PHOTO)])

    send = make_bot(fetcher=fetch)
    _break(send.session, DeleteMessage, DELETE_ERRORS["network"])
    text = "https://www.instagram.com/p/one/ https://www.instagram.com/p/two/"
    urls = [MessageEntity(type="url", offset=0, length=32), MessageEntity(type="url", offset=33, length=32)]
    await send(OWNER, text, urls)
    assert [name for name, _ in _calls(send.session)].count("SendPhoto") == 2


@pytest.mark.parametrize("error", DELETE_ERRORS.values(), ids=DELETE_ERRORS)
@pytest.mark.parametrize("url", [TIKTOK, FACEBOOK])
async def test_failed_status_post_still_sends_the_video(send, monkeypatch, url, error):
    monkeypatch.setattr("medier.video._prepare_video", _prepare)
    _break(send.session, SendMessage, error)
    await send(OWNER, url, _url(url))
    assert [name for name, _ in _calls(send.session)] == ["SendMessage", "SendVideo"]


async def test_failed_instagram_status_post_still_reports_errors(make_bot):
    async def fetch(url, workdir):
        raise DownloadFailed("That post needs a login (private or age-restricted).")

    send = make_bot(fetcher=fetch)
    _break(send.session, SendMessage, DELETE_ERRORS["network"])
    await send(OWNER, INSTAGRAM, _url(INSTAGRAM))
    assert _calls(send.session)[-1] == ("SendMessage", "❌ That post needs a login (private or age-restricted).")


async def test_status_is_removed_when_the_error_reply_fails(send, monkeypatch):
    monkeypatch.setattr("medier.video._prepare_video", _unexpected)
    real = send.session.make_request

    async def make_request(bot, m, timeout=None):
        if isinstance(m, SendMessage) and m.text != DOWNLOADING:
            send.session.sent.append(m)
            raise TelegramNetworkError(method=m, message="Request timeout error")
        return await real(bot, m, timeout)

    send.session.make_request = make_request
    with pytest.raises(TelegramNetworkError):
        await send(OWNER, TIKTOK, _url(TIKTOK))
    assert type(send.session.sent[-1]).__name__ == "DeleteMessage"


@pytest.mark.parametrize("url", [TIKTOK, INSTAGRAM])
async def test_status_is_removed_when_the_job_is_cancelled(make_bot, monkeypatch, url):
    started = asyncio.Event()

    async def hang(*_args):
        started.set()
        await asyncio.Event().wait()

    def prepare(*_args):
        raise Slideshow("https://www.tiktok.com/@user/photo/1")

    monkeypatch.setattr("medier.video._prepare_video", prepare)
    monkeypatch.setattr("medier.download.fetch_slides", hang)
    send = make_bot(fetcher=hang)
    job = asyncio.create_task(send(OWNER, url, _url(url)))
    async with asyncio.timeout(5):
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert [name for name, _ in _calls(send.session)] == ["SendMessage", "DeleteMessage"]
