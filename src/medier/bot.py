import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.filters import CommandStart
from aiogram.types import Message

from medier.config import Settings
from medier.links import Platform, links_in
from medier.tiktok import download_tiktok
from medier.video import VideoError, VideoTooLarge, download_and_send_video

log = logging.getLogger(__name__)

HELP = "Send me an Instagram or TikTok link and I'll send the photos and videos back."


def build_router(settings: Settings) -> Router:
    router = Router(name="medier")
    # Single-owner bot: private chats with an allowed user only. Everything else falls through to the
    # "ignored" router, which logs the sender and replies nothing.
    router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user.id.in_(settings.allowed_user_ids))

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
            if link.platform == Platform.TIKTOK:
                try:
                    await download_and_send_video(message, link.url, download_tiktok)
                except VideoTooLarge:
                    await message.reply("This TikTok video exceeds Telegram's 50 MB upload limit.")
                except (VideoError, OSError, TelegramAPIError) as exc:
                    log.warning("video delivery failed platform=%s error=%s", link.platform, type(exc).__name__)
                    await message.reply(
                        "I couldn't send that TikTok video. Check that it's a public video and try again."
                    )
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


async def run(settings: Settings) -> None:
    if not settings.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS is empty: the bot will ignore every message")
    bot = Bot(settings.bot_token.get_secret_value(), default=DefaultBotProperties(link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.include_router(build_router(settings))
    dp.include_router(build_ignored_router())
    async with bot:  # closes the HTTP session on exit
        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError:
            raise SystemExit("BOT_TOKEN was rejected by Telegram: check the token from @BotFather") from None
        log.info("started as @%s, allowed users: %s", me.username, sorted(settings.allowed_user_ids))
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(), close_bot_session=False)
