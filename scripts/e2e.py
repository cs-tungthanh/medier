"""Opt-in live checks. Only e2e-login is interactive."""

import asyncio
import json
import logging
import os
import re
import sys
from getpass import getpass
from pathlib import Path
from time import monotonic

from aiogram import Bot
from telethon import TelegramClient

from medier.compress import UPLOAD_LIMIT
from medier.config import Settings
from medier.links import Platform, classify

PRIVATE = Path("secrets/e2e")
VIDEO = "https://www.tiktok.com/@waffleskkw/video/7678161526284602644"
CASES = [
    ("video", VIDEO, "video", 1),
    ("cache", VIDEO, "video", 1),
    ("unsupported", "https://www.tiktok.com/@natgeo", "text", 1),
    ("slideshow", "https://www.tiktok.com/@duolingo/photo/7423077106806017322", "photo", 6),
    ("reel", "https://www.instagram.com/reel/aye83DjauH/", "video", 1),
    ("album", "https://www.instagram.com/p/BQ0eAlwhDrw/", "video", 3),
    ("large", "https://www.tiktok.com/@jubileedawns/video/7431192577543638315", "video", 1),
]


class CheckFailed(Exception):
    """A fixed diagnostic that is safe to print."""


def require(ok, reason):
    if not ok:
        raise CheckFailed(reason)


def verify(name, kind, count, messages, logs):
    require(len(messages) == count, "unexpected item count")
    if count > 1:
        groups = {m.grouped_id for m in messages}
        require(None not in groups and len(groups) == 1, "expected one album")
    if kind == "text":
        require(messages[0].raw_text == "That link isn't supported. Send a link to an individual post.", "wrong reply")
        return
    for m in messages:
        matches = (m.video or m.photo) if kind == "media" else getattr(m, kind)
        require(matches, "unexpected media type")
        require(m.file.size and 0 < m.file.size <= UPLOAD_LIMIT, "invalid size")
    if name == "video":
        require("cache replay complete" not in logs, "expected cold cache")
    if name == "cache":
        require("cache replay complete" in logs, "no confirmed cache hit")
    if name == "large":
        sizes = re.search(r"compressed video source_bytes=(\d+) output_bytes=(\d+)", logs)
        require(sizes and int(sizes[1]) > UPLOAD_LIMIT >= int(sizes[2]) > 0, "no large input and conversion")
    if name == "cookies":
        require("Instagram retry with browser" in logs, "no authenticated retry")


async def replies(client, peer, sent, count):
    # Poll message history to include edits to the download status. Only accept
    # replies to this request and siblings in the same Telegram album.
    while True:
        await asyncio.sleep(2)
        history = await client.get_messages(peer, min_id=sent.id, limit=32)
        direct = [m for m in history if not m.out and m.reply_to_msg_id == sent.id and m.raw_text != "⏳ Downloading…"]
        groups = {m.grouped_id for m in direct if m.grouped_id}
        found = [m for m in history if not m.out and (m in direct or m.grouped_id in groups)]
        if len(found) >= count or any(not (m.video or m.photo) for m in found):
            return found


async def run(client):
    settings = Settings(_env_file=os.getenv("E2E_ENV", ".env"))
    user = await client.get_me()
    if not user or user.bot or user.id not in settings.allowed_user_ids:
        raise SystemExit("Run make e2e-login with an allowlisted user first.")
    async with Bot(settings.bot_token.get_secret_value()) as bot:
        identity = await bot.get_me()
    peer = await client.get_entity(identity.username)
    if not peer.bot or peer.id != identity.id:
        raise SystemExit("Bot identity mismatch")
    cases = CASES.copy()
    url = os.getenv("E2E_COOKIE_URL")
    if settings.cookies_from_browser and url:
        if classify(url).platform != Platform.INSTAGRAM:
            raise SystemExit("Expected an Instagram post for E2E_COOKIE_URL")
        cases.append(("cookies", url, "media", 1))
    else:
        print("SKIP cookies (set browser and E2E_COOKIE_URL to a single restricted post)")
    failures = 0
    path = settings.log_file.expanduser()
    if not path.is_file():
        raise SystemExit("Point LOG_FILE at the running test bot's log.")
    for name, link, kind, count in cases:
        start = monotonic()
        with path.open() as stream:
            stream.seek(0, 2)
            sent = await client.send_message(peer, link, link_preview=False)
            try:
                async with asyncio.timeout(600 if name == "large" else 180):
                    messages = await replies(client, peer, sent, count)
                    await asyncio.sleep(0.5)
                logs = stream.read()
                require(
                    logs.count("request platform=") == 1 and f"user={user.id}" in logs.split(),
                    "ambiguous or missing log",
                )
                verify(name, kind, count, messages, logs)
            except TimeoutError:
                raise SystemExit(f"FAIL {name} timed out, stopping to avoid overlapping requests") from None
            except CheckFailed as exc:
                print(f"FAIL {name} {exc}", flush=True)
                failures += 1
            else:
                print(f"PASS {name} {count} {kind} {monotonic() - start:.1f}s", flush=True)
    return int(bool(failures))


async def main():
    login = sys.argv[1:] == ["--login"]
    credentials = PRIVATE / "app.json"
    if login:
        if not sys.stdin.isatty():
            raise SystemExit("Run login in a local terminal.")
        PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not credentials.exists():
            app_id = int(getpass("Telegram API ID: "))
            app_hash = getpass("Telegram API hash: ").strip()
            if not re.fullmatch(r"[a-fA-F0-9]{32}", app_hash):
                raise SystemExit("Invalid API hash format")
            with credentials.open("x") as f:
                json.dump([app_id, app_hash], f)
    if not credentials.exists():
        raise SystemExit("Run make e2e-login locally first.")
    if not login and not (PRIVATE / "user.session").exists():
        raise SystemExit("Run make e2e-login locally first.")
    app_id, app_hash = json.loads(credentials.read_text())
    client = TelegramClient(str(PRIVATE / "user"), app_id, app_hash)
    try:
        if login:
            await client.start(
                phone=lambda: getpass("Test account phone: "), code_callback=lambda: getpass("Login code: ")
            )
            print("Session ready")
            return 0
        await client.connect()
        return await run(client)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:
        raise SystemExit(f"E2E stopped ({type(exc).__name__})") from None
