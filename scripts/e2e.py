"""Opt-in live checks of Telegram delivery, against a dedicated test bot. See docs/live-checks.md.

make e2e-login asks for the secrets once. make e2e then starts this checkout's bot with the test token and
sends it real posts from your Telegram account. Nothing secret and no message text is ever printed.
"""

import asyncio
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager, redirect_stdout, suppress
from getpass import getpass
from pathlib import Path
from time import monotonic

from aiogram import Bot
from aiogram.exceptions import TelegramConflictError
from dotenv import dotenv_values

from medier.compress import UPLOAD_LIMIT
from medier.links import Platform, classify

REPO = Path(__file__).resolve().parents[1]
DEFAULT_HOME = "~/.config/medier-e2e"
BOT_COMMAND = [sys.executable, "-c", "import medier; medier.main()"]
# Longer than the 5 s a running aiogram poller waits at most before it asks Telegram again.
PROBE_SECONDS = 15
STARTUP_SECONDS = 60
STATUS = "⏳ Downloading…"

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


def private_home() -> Path:
    """The folder for the session and secrets: owner-only, and never inside a checkout."""
    home = Path(os.getenv("E2E_HOME") or DEFAULT_HOME).expanduser().resolve()
    user_home = Path.home().resolve()
    # The home folder itself may be a dotfiles repository.
    checkouts = [p for p in (home, *home.parents) if p != user_home and (p / ".git").exists()]
    require(home != user_home and not home.is_relative_to(REPO) and not checkouts, "E2E_HOME must be outside any repo")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    lock_down(home)
    return home


def lock_down(home: Path) -> None:
    """Make the suite's own files owner-only, and leave anything else in the folder alone."""
    for path in (home / "config.json", *home.glob("user.session*")):
        if path.exists():
            path.chmod(0o600)


def env_files() -> list[Path]:
    """This checkout's .env and the main checkout's, where the real bot runs. A worktree has none."""
    files = [REPO / ".env"]
    with suppress(OSError, subprocess.CalledProcessError):
        common = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        files.append(Path(common).parent / ".env")
    return files


def require_test_token(token: str) -> None:
    """Refuse the token of the real bot, from the shell or the .env of this or the main checkout."""
    require(re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token), "that is not a bot token")
    configured = [os.getenv("BOT_TOKEN"), *(dotenv_values(f).get("BOT_TOKEN") for f in env_files())]
    # Compare bot ids: a regenerated token still belongs to the same bot.
    known = {other.strip().split(":")[0] for other in configured if other and other.strip()}
    require(known, "no BOT_TOKEN of the real bot to compare with, in the shell or the main checkout's .env")
    require(token.split(":")[0] not in known, "use a separate test bot, not the bot in BOT_TOKEN")


async def require_idle(bot, seconds: float = PROBE_SECONDS) -> None:
    """Refuse a token that something else is polling.

    Telegram allows one getUpdates at a time and answers the other with a conflict, and a running
    poller asks again within seconds. No offset is sent, so no update is marked as read.
    """
    deadline = monotonic() + seconds
    try:
        while (left := deadline - monotonic()) > 0:
            wait = max(1, int(left))
            updates = await bot.get_updates(timeout=wait, limit=1, request_timeout=wait + 10)
            require(not updates, "the test bot has unread messages: it may not be a dedicated, idle test bot")
    except TelegramConflictError:
        raise CheckFailed("another poller or a webhook is using the test bot token") from None


def bot_env(token: str, user_id: int, run_dir: Path, browser: str) -> dict[str, str]:
    """Settings for the test bot. Set every one, so nothing comes from the shell or a .env file."""
    return {
        **os.environ,
        "BOT_TOKEN": token,
        "ALLOWED_USER_IDS": str(user_id),
        "COOKIES_FROM_BROWSER": browser,
        "CACHE_PATH": str(run_dir / "media.sqlite"),
        "LOG_FILE": str(run_dir / "medier.log"),
        "LOG_LEVEL": "INFO",
    }


@asynccontextmanager
async def test_bot(env: dict[str, str], run_dir: Path):
    """Run this checkout's bot until the block ends. It runs in run_dir, where there is no .env."""
    log = Path(env["LOG_FILE"])
    with (run_dir / "bot.out").open("wb") as output:
        process = await asyncio.create_subprocess_exec(*BOT_COMMAND, cwd=run_dir, env=env, stdout=output, stderr=output)
    try:
        deadline = monotonic() + STARTUP_SECONDS
        while not (log.is_file() and "Run polling" in log.read_text()):
            require(process.returncode is None, "the test bot exited during startup")
            require(monotonic() < deadline, "the test bot did not start polling")
            await asyncio.sleep(0.2)
        yield process
    finally:
        with suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 30)
        except TimeoutError:
            process.kill()
            await process.wait()


def verify(name, kind, count, messages, logs, first_id=None):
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
    if name == "cache":
        # A resent file ID is the same Telegram document. A second upload would get a new one.
        require(first_id is not None, "no first delivery to compare with")
        require(messages[0].video.id == first_id, "uploaded again instead of replaying the cache")
    if name == "large":
        sizes = re.search(r"compressed video source_bytes=(\d+) output_bytes=(\d+)", logs)
        require(sizes and int(sizes[1]) > UPLOAD_LIMIT >= int(sizes[2]) > 0, "no large input and conversion")
    if name == "cookies":
        require("Instagram retry with browser cookies" in logs, "no authenticated retry")


async def replies(client, peer, sent, count):
    # Poll message history to include edits to the download status. Only accept
    # replies to this request and siblings in the same Telegram album.
    while True:
        await asyncio.sleep(2)
        history = await client.get_messages(peer, min_id=sent.id, limit=32)
        direct = [m for m in history if not m.out and m.reply_to_msg_id == sent.id and m.raw_text != STATUS]
        groups = {m.grouped_id for m in direct if m.grouped_id}
        found = [m for m in history if not m.out and (m in direct or m.grouped_id in groups)]
        if len(found) >= count or any(not (m.video or m.photo) for m in found):
            return found


async def run_cases(client, peer, user_id: int, process, log: Path, cases) -> int:
    failures = 0
    first_id = None
    for name, link, kind, count in cases:
        start = monotonic()
        require(process.returncode is None, "the test bot stopped")
        with log.open() as stream:
            stream.seek(0, 2)
            sent = await client.send_message(peer, link, link_preview=False)
            try:
                async with asyncio.timeout(600 if name == "large" else 180):
                    messages = await replies(client, peer, sent, count)
                    await asyncio.sleep(0.5)
            except TimeoutError:
                raise CheckFailed(f"{name} timed out, stopping to avoid overlapping requests") from None
            logs = stream.read()
        require("TelegramConflictError" not in log.read_text(), "another poller started using the test bot token")
        try:
            require(
                logs.count("request platform=") == 1 and f"user={user_id}" in logs.split(),
                "ambiguous or missing log",
            )
            verify(name, kind, count, messages, logs, first_id)
        except CheckFailed as exc:
            print(f"FAIL {name} {exc}", flush=True)
            failures += 1
        else:
            if name == "video":
                first_id = messages[0].video.id
            print(f"PASS {name} {count} {kind} {monotonic() - start:.1f}s", flush=True)
    return int(bool(failures))


async def run(client, token: str) -> int:
    user = await client.get_me()
    require(user and not user.bot, "run make e2e-login with a user account first")
    require_test_token(token)
    cases = CASES.copy()
    browser, url = os.getenv("E2E_COOKIE_BROWSER", ""), os.getenv("E2E_COOKIE_URL", "")
    if browser and url:
        require(classify(url).platform == Platform.INSTAGRAM, "E2E_COOKIE_URL must be an Instagram post")
        cases.append(("cookies", url, "media", 1))
    else:
        browser = ""
        print("SKIP cookies (set E2E_COOKIE_BROWSER and E2E_COOKIE_URL to a single restricted post)")
    async with Bot(token) as bot:
        identity = await bot.get_me()
        print(f"Checking that nothing else polls the test bot ({PROBE_SECONDS}s)", flush=True)
        await require_idle(bot, PROBE_SECONDS)
    peer = await client.get_entity(identity.username)
    require(peer.bot and peer.id == identity.id, "bot identity mismatch")
    # A fresh cache and log for every run. Kept after a failure: the log holds your user ID.
    run_dir = Path(tempfile.mkdtemp(prefix="medier-e2e-"))
    failed = 1
    try:
        env = bot_env(token, user.id, run_dir, browser)
        async with test_bot(env, run_dir) as process:
            failed = await run_cases(client, peer, user.id, process, Path(env["LOG_FILE"]), cases)
    finally:
        if failed:
            print(f"Bot log and cache kept in {run_dir}")
        else:
            shutil.rmtree(run_dir)
    return failed


def telegram_client(home: Path, app: dict):
    from telethon import TelegramClient  # only in the e2e dependency group

    # Updates would bring other chats' messages, and entities their names and phone numbers.
    client = TelegramClient(str(home / "user"), app["api_id"], app["api_hash"], receive_updates=False)
    client.session.save_entities = False
    return client


async def connect(client) -> None:
    """Connect without Telethon's update loop, which fetches missed updates from every chat after a gap.

    The suite's own sent message causes such a gap, even with receive_updates=False. Every connect starts
    the loop, including the one login makes when the account lives in another data center, so replace it
    rather than cancel it once. _update_loop is private to Telethon 1.46.0, which uv.lock pins.
    """

    async def no_updates():
        pass

    client._update_loop = no_updates
    await client.connect()


def ask_secrets(path: Path) -> None:
    api_id = getpass("Telegram API ID: ").strip()
    api_hash = getpass("Telegram API hash: ").strip()
    require(api_id.isdigit() and re.fullmatch(r"[a-fA-F0-9]{32}", api_hash), "invalid API ID or hash")
    token = getpass("Test bot token (not your real bot): ").strip()
    require_test_token(token)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump({"api_id": int(api_id), "api_hash": api_hash, "bot_token": token}, file)


async def login(home: Path) -> int:
    require(sys.stdin.isatty(), "run login in a local terminal")
    config = home / "config.json"
    if not config.exists():
        ask_secrets(config)
    client = telegram_client(home, json.loads(config.read_text()))
    try:
        await connect(client)
        # Telethon prints the account's name after signing in. The prompts use the terminal directly.
        with redirect_stdout(io.StringIO()):
            await client.start(
                phone=lambda: getpass("Phone number: "),
                code_callback=lambda: getpass("Login code: "),
                password=lambda: getpass("Two-step verification password: "),
            )
    finally:
        await client.disconnect()
    lock_down(home)
    print("Session ready")
    return 0


async def main(argv: list[str]) -> int:
    home = private_home()
    if argv == ["--login"]:
        return await login(home)
    config = home / "config.json"
    require(config.exists() and (home / "user.session").exists(), "run make e2e-login first")
    app = json.loads(config.read_text())
    client = telegram_client(home, app)
    try:
        await connect(client)
        return await run(client, app["bot_token"])
    finally:
        await client.disconnect()


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        sys.exit(asyncio.run(main(sys.argv[1:])))
    except CheckFailed as exc:
        raise SystemExit(f"E2E stopped: {exc}") from None
    except Exception as exc:
        raise SystemExit(f"E2E stopped ({type(exc).__name__})") from None
