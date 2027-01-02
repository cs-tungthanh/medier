"""Drive the routers with fake updates and record what the bot would send."""

import asyncio
import logging
from datetime import datetime
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import DeleteMessage, SendMediaGroup, SendMessage, SendPhoto, SendVideo, TelegramMethod
from aiogram.types import Chat, Message, MessageEntity, Update, User

from medier.bot import MAX_PARALLEL_DOWNLOADS, build_ignored_router, build_router
from medier.compress import direct_link
from medier.config import Settings
from medier.download import DownloadFailed, Kind, MediaFile, Post
from medier.facebook import download_facebook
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

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        self.timeouts.append((type(method).__name__, timeout))
        if isinstance(method, self.failing):
            raise TelegramNetworkError(method=method, message="Request timeout error")
        if isinstance(method, DeleteMessage):
            return True
        if isinstance(method, SendVideo):
            # Files must still exist when they are uploaded (cleanup happens afterwards).
            assert method.video.path.is_file()
            if method.thumbnail is not None:
                assert method.thumbnail.path.is_file()
        text = getattr(method, "text", None) or getattr(method, "caption", None)
        reply = Message(message_id=2, date=datetime.now(), chat=Chat(id=method.chat_id, type="private"), text=text)
        return reply.as_(bot)  # real responses are bound to the bot, so reply.edit_text() works

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass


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
            # Text for plain messages, the method object for everything else (videos, photos, edits, ...).
            return [m.text if isinstance(m, SendMessage) else m for m in session.sent]

        send.session = session

        return send

    return factory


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
    assert send.session.sent[1].caption == "@ab\n\n" + "😀" * 509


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
    assert replies[-1] == "I couldn't send that TikTok slideshow. Please try again."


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
