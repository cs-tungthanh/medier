import asyncio
import logging
import tempfile
from collections.abc import Awaitable, Callable
from functools import partial
from itertools import batched, groupby
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError, TelegramUnauthorizedError
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo, Message, User

from medier import download
from medier.cache import MediaCache, cache_key
from medier.config import Settings
from medier.download import DownloadFailed, Kind, MediaFile, Post, SiteError, redact
from medier.facebook import download_facebook
from medier.links import Link, Platform, links_in
from medier.tiktok import Slideshow, download_tiktok
from medier.video import UPLOAD_TIMEOUT, VideoTooLarge, download_and_send_video

log = logging.getLogger(__name__)

HELP = "Send me an Instagram, TikTok or Facebook Reel link and I'll send the photos and videos back."
MAX_PARALLEL_DOWNLOADS = 2
DOWNLOADING = "⏳ Downloading…"

Fetcher = Callable[[str, Path], Awaitable[Post]]


def _album_item(media: MediaFile, caption: str | None) -> InputMediaPhoto | InputMediaVideo:
    file = FSInputFile(media.path) if isinstance(media.path, Path) else media.path
    if media.kind is Kind.PHOTO:
        return InputMediaPhoto(media=file, caption=caption)
    return InputMediaVideo(
        media=file,
        width=media.width,
        height=media.height,
        duration=media.duration,
        supports_streaming=True,
        caption=caption,
    )


async def send_post(message: Message, post: Post, *, sent: list[Message] | None = None) -> list[Message]:
    if sent is None:
        sent = []
    author = f"@{post.uploader}" if post.uploader else None
    text = "\n\n".join(filter(None, (author, post.caption)))
    # Telegram counts Unicode code points. Discard malformed surrogate input first.
    caption = text.encode("utf-8", errors="ignore").decode()[:1024] or None
    # Documents cannot share an album with photos or videos. Preserve their position.
    for documents, run in groupby(post.files, key=lambda item: item.kind is Kind.DOCUMENT):
        for batch in batched(run, 1 if documents else 10):
            if len(batch) == 1:
                sent.append(await _send_single(message, batch[0], caption))
            else:
                items = [_album_item(item, caption if i == 0 else None) for i, item in enumerate(batch)]
                sent.extend(await message.bot(message.reply_media_group(media=items), request_timeout=UPLOAD_TIMEOUT))
            caption = None
    if post.skipped:
        for note in post.skipped:
            await message.reply(note)
    return sent if not post.skipped else []


async def _send_single(message: Message, media: MediaFile, caption: str | None) -> Message:
    file = FSInputFile(media.path) if isinstance(media.path, Path) else media.path
    if media.kind is Kind.VIDEO:
        method = message.reply_video(
            file,
            width=media.width,
            height=media.height,
            duration=media.duration,
            supports_streaming=True,
            caption=caption,
        )
    elif media.kind is Kind.PHOTO:
        method = message.reply_photo(file, caption=caption)
    elif media.kind is Kind.ANIMATION:
        method = message.reply_animation(file, caption=caption)
    else:
        method = message.reply_document(file, caption=caption)
    return await message.bot(method, request_timeout=UPLOAD_TIMEOUT)


def upload_error(media: str, exc: TelegramNetworkError) -> str:
    """The reply for an upload Telegram never answered."""
    # aiogram's message can quote the request URL, which holds the token.
    log.warning("upload failed media=%s error=%s: %s", media, type(exc).__name__, redact(exc.message))
    if "timeout" in exc.message.lower() or "timed out" in exc.message.lower():
        return f"The {media} upload timed out. Please try again."
    return f"The {media} upload lost its connection. Please try again."


class Status:
    """The "⏳ Downloading…" reply. It is a courtesy, so Telegram errors only log and never stop a download."""

    def __init__(self, message: Message) -> None:
        self.message = message
        self.sent: Message | None = None

    @classmethod
    async def post(cls, message: Message) -> "Status":
        status = cls(message)
        try:
            status.sent = await message.reply(DOWNLOADING)
        except TelegramAPIError as exc:
            log.warning("status post failed error=%s", type(exc).__name__)
        return status

    async def fail(self, text: str) -> None:
        """Turn the status into the error, or reply with it when there is no status."""
        if self.sent:
            await self.sent.edit_text(text)
            self.sent = None  # it shows the error now, so it stays
        else:
            await self.message.reply(text)

    async def remove(self) -> None:
        """Call from a `finally`, so the status goes on errors and cancellation too."""
        sent, self.sent = self.sent, None
        if sent:
            try:
                await sent.delete()
            except TelegramAPIError as exc:
                log.warning("status delete failed error=%s", type(exc).__name__)


def build_router(settings: Settings, fetcher: Fetcher | None = None) -> Router:
    fetcher = fetcher or partial(download.fetch, browser=settings.cookies_from_browser)
    router = Router(name="medier")
    # Single-owner bot: private chats with an allowed user only. Everything else falls through to the
    # "ignored" router, which logs the sender and replies nothing.
    router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user.id.in_(settings.allowed_user_ids))

    cache = MediaCache(settings.cache_path)
    slots = asyncio.Semaphore(MAX_PARALLEL_DOWNLOADS)

    async def handle_instagram(message: Message, link: Link, key: str | None) -> None:
        status = await Status.post(message)
        try:
            async with slots:
                with tempfile.TemporaryDirectory(prefix="medier-") as workdir:
                    post = await fetcher(link.url, Path(workdir))
                    await cache.save(key, await send_post(message, post))
        except DownloadFailed as exc:
            log.info("download failed platform=%s: %s", link.platform, redact(str(exc)))
            notes = str(exc).splitlines()
            await status.fail(f"❌ {notes[0]}")
            for note in notes[1:]:
                await message.reply(note)
        except TelegramNetworkError as exc:
            await status.fail("❌ " + upload_error("Instagram", exc))
        except Exception as exc:
            # Exception text and tracebacks can include URLs; keep the INFO+ log free of them.
            log.error("unexpected error platform=%s: %s: %s", link.platform, type(exc).__name__, redact(str(exc)))
            log.debug("traceback", exc_info=True)
            await status.fail("❌ Something went wrong. Check the bot's log.")
        finally:
            await status.remove()

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(HELP)

    @router.message()
    async def on_message(message: Message) -> None:
        links = links_in(message)
        supported = [link for link in links if link.platform]
        if not supported:
            reply = "That link isn't supported yet." if links else HELP
            await message.reply(reply)
            return
        for link in supported:
            # Not the URL: query strings and hidden links can carry tokens or identifiers.
            log.info("request platform=%s user=%s", link.platform, message.from_user and message.from_user.id)
            key = cache_key(link, message.bot.id, message.chat.id)
            if key and (cached := await cache.get(key)):
                sent = []
                try:
                    await send_post(message, cached, sent=sent)
                    continue
                except TelegramBadRequest:
                    await cache.invalidate(key)
                    if sent:
                        await message.reply("Part of this album expired. Send the link again to refresh it.")
                        continue
                except Exception as exc:
                    # Keep the entry: a network or rate-limit error says nothing about the file IDs.
                    log.warning("cached delivery failed platform=%s error=%s", link.platform, type(exc).__name__)
                    await message.reply("I couldn't send that post. Please try again.")
                    continue
            if link.platform == Platform.INSTAGRAM:
                await handle_instagram(message, link, key)
            elif link.platform in (Platform.TIKTOK, Platform.FACEBOOK):
                if link.platform == Platform.TIKTOK:
                    name, download_video = "TikTok video", download_tiktok
                else:
                    name, download_video = "Facebook reel", download_facebook
                # Posted before waiting for a slot, so a busy bot doesn't look like it missed the link.
                status = await Status.post(message)
                slideshow = False
                try:
                    try:
                        video = await download_and_send_video(message, link.url, download_video, slots)
                        await cache.save(key, [video])
                    except Slideshow as slides:
                        slideshow = True
                        async with slots:
                            with tempfile.TemporaryDirectory(prefix="medier-") as workdir:
                                post = await download.fetch_slides(slides.url, Path(workdir))
                                await cache.save(key, await send_post(message, post))
                except SiteError as exc:
                    log.info("download failed platform=%s: %s", link.platform, exc)
                    await message.reply(str(exc))
                except DownloadFailed as exc:
                    # Only slideshows raise this here. The reason can name other media or sites, so it is not echoed.
                    log.info("slideshow download failed platform=%s: %s", link.platform, redact(str(exc)))
                    await message.reply("Couldn't download that TikTok slideshow. Please try again.")
                except VideoTooLarge as exc:
                    await message.reply(f"This {name} exceeds Telegram's 50 MB upload limit.{exc}")
                except TelegramNetworkError as exc:
                    await message.reply(upload_error("TikTok slideshow" if slideshow else name, exc))
                except Exception as exc:
                    # Extractors can raise anything when a site changes. Log the type only: the text can include URLs.
                    kind = "slideshow" if slideshow else "video"
                    log.warning("%s delivery failed platform=%s error=%s", kind, link.platform, type(exc).__name__)
                    if slideshow:
                        await message.reply("I couldn't send that TikTok slideshow. Please try again.")
                    else:
                        await message.reply(
                            f"I couldn't send that {name}. Check that it's a public video and try again."
                        )
                finally:
                    await status.remove()
            else:
                await message.reply(f"Got your {link.platform} link. Downloading isn't built yet, coming soon.")

    return router


def build_ignored_router() -> Router:
    """Catches messages the main router filtered out, so their sender ID shows up in the log."""
    router = Router(name="ignored")

    @router.message()
    async def ignored(message: Message) -> None:
        user = message.from_user
        log.info(
            "ignored message from user id=%s (@%s) in %s chat; only private chats with ALLOWED_USER_IDS are answered",
            user and user.id,
            user and user.username,
            message.chat.type,
        )

    return router


async def startup_identity(bot: Bot) -> User:
    """Wait for Telegram instead of exiting when the network isn't up yet, for example right after login."""
    delay = 1
    while True:
        try:
            return await bot.me()  # cached, so polling doesn't ask again
        except TelegramNetworkError:
            log.warning("Telegram unreachable at startup, retrying in %s seconds", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def run(settings: Settings) -> None:
    if not settings.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS is empty: the bot will ignore every message")
    bot = Bot(settings.bot_token.get_secret_value(), default=DefaultBotProperties(link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.include_router(build_router(settings))
    dp.include_router(build_ignored_router())
    async with bot:  # closes the HTTP session on exit
        try:
            me = await startup_identity(bot)
        except TelegramUnauthorizedError:
            raise SystemExit("BOT_TOKEN was rejected by Telegram: check the token from @BotFather") from None
        log.info("started as @%s, allowed users: %s", me.username, sorted(settings.allowed_user_ids))
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(), close_bot_session=False)
