"""Offline tests of the opt-in live checks in scripts/. No Telegram account, network or real token."""

import asyncio
import importlib.util
import os
import stat
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramConflictError
from aiogram.methods import GetUpdates

from medier.compress import UPLOAD_LIMIT
from medier.config import Settings
from medier.download import Kind, MediaFile, Post
from medier.tiktok import Slideshow


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


e2e = load("e2e")
check_link = load("check_link")

TOKEN = "111:test-token"
USER = 4242


def message(*, video=None, photo=None, text="", grouped_id=None, reply_to=None, size=100):
    return SimpleNamespace(
        video=SimpleNamespace(id=video) if video else None,
        photo=photo,
        raw_text=text,
        grouped_id=grouped_id,
        reply_to_msg_id=reply_to,
        out=False,
        file=SimpleNamespace(size=size),
    )


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("E2E_HOME", str(tmp_path / "private"))
    for name in ("E2E_COOKIE_BROWSER", "E2E_COOKIE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BOT_TOKEN", "999:real-bot")
    monkeypatch.setattr(e2e, "REPO", tmp_path / "repo")
    (tmp_path / "repo").mkdir()


def test_cache_replay_must_be_the_same_document():
    e2e.verify("cache", "video", 1, [message(video=7)], "", first_id=7)
    for first in (8, None):
        with pytest.raises(e2e.CheckFailed):
            e2e.verify("cache", "video", 1, [message(video=7)], "", first_id=first)


@pytest.mark.parametrize(
    ("name", "logs"),
    [
        ("large", f"compressed video source_bytes={UPLOAD_LIMIT + 1} output_bytes=100"),
        ("cookies", "Instagram retry with browser cookies"),
    ],
)
def test_requires_bot_evidence(name, logs):
    e2e.verify(name, "video", 1, [message(video=1)], logs)
    with pytest.raises(e2e.CheckFailed):
        e2e.verify(name, "video", 1, [message(video=1)], "")


def test_slideshow_requires_one_complete_album():
    photo = message(photo=True, grouped_id=5)
    e2e.verify("slideshow", "photo", 6, [photo] * 6, "")
    for messages in ([photo] * 5, [photo] * 5 + [message(photo=True, grouped_id=6)]):
        with pytest.raises(e2e.CheckFailed):
            e2e.verify("slideshow", "photo", 6, messages, "")


def test_rejects_wrong_media_and_oversized_output():
    for wrong in (message(photo=True), message(video=1, size=UPLOAD_LIMIT + 1)):
        with pytest.raises(e2e.CheckFailed):
            e2e.verify("reel", "video", 1, [wrong], "")


def test_private_folder_and_files_are_owner_only(tmp_path):
    (tmp_path / "private").mkdir(mode=0o755)
    session = tmp_path / "private/user.session"
    session.write_text("")
    session.chmod(0o644)
    unrelated = tmp_path / "private/script.sh"
    unrelated.write_text("")
    unrelated.chmod(0o755)
    home = e2e.private_home()
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert stat.S_IMODE(session.stat().st_mode) == 0o600
    assert stat.S_IMODE(unrelated.stat().st_mode) == 0o755


@pytest.mark.parametrize("where", ["repo/secrets", "other-checkout/secrets"])
def test_private_folder_must_be_outside_checkouts(monkeypatch, tmp_path, where):
    (tmp_path / "other-checkout/.git").mkdir(parents=True)
    monkeypatch.setenv("E2E_HOME", str(tmp_path / where))
    with pytest.raises(e2e.CheckFailed, match="outside"):
        e2e.private_home()
    assert not (tmp_path / where).exists()


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_refuses_the_configured_bot(monkeypatch, tmp_path, source):
    e2e.require_test_token(TOKEN)
    monkeypatch.delenv("BOT_TOKEN")
    if source == "environment":
        monkeypatch.setenv("BOT_TOKEN", "111:older-secret")
    else:
        (tmp_path / "repo/.env").write_text("BOT_TOKEN=111:older-secret\n")
    with pytest.raises(e2e.CheckFailed, match="separate test bot"):
        e2e.require_test_token(TOKEN)
    e2e.require_test_token("222:test-token")


async def test_idle_token_passes_without_marking_updates_read():
    async def nothing(**kwargs):
        assert "offset" not in kwargs
        await asyncio.sleep(0.01)
        return []

    await e2e.require_idle(SimpleNamespace(get_updates=nothing), seconds=0.03)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (TelegramConflictError(GetUpdates(), "terminated by other getUpdates request"), "another poller"),
        ([object()], "unread messages"),
    ],
)
async def test_busy_token_is_refused(outcome, reason):
    bot = SimpleNamespace(get_updates=AsyncMock(side_effect=[outcome]))
    with pytest.raises(e2e.CheckFailed, match=reason):
        await e2e.require_idle(bot)


def test_test_bot_settings_ignore_the_shell_and_dotenv(monkeypatch, tmp_path):
    monkeypatch.setenv("COOKIES_FROM_BROWSER", "chrome")
    monkeypatch.setenv("CACHE_PATH", "~/.medier/media.sqlite")
    monkeypatch.setenv("LOG_FILE", "~/.medier/medier.log")
    (tmp_path / ".env").write_text("COOKIES_FROM_BROWSER=safari\nALLOWED_USER_IDS=1\n")
    monkeypatch.chdir(tmp_path)
    for name, value in e2e.bot_env(TOKEN, USER, tmp_path / "run", "").items():
        monkeypatch.setenv(name, value)
    settings = Settings()
    assert settings.allowed_user_ids == {USER}
    assert settings.cookies_from_browser is None
    assert settings.cache_path == tmp_path / "run/media.sqlite"
    assert settings.log_file == tmp_path / "run/medier.log"
    assert settings.log_level == "INFO"


def stand_in(monkeypatch, code):
    monkeypatch.setattr(e2e, "BOT_COMMAND", [sys.executable, "-c", code])


async def test_bot_process_is_awaited_and_stopped(monkeypatch, tmp_path):
    stand_in(
        monkeypatch,
        "import os, time; open(os.environ['LOG_FILE'], 'w').write('Run polling'); time.sleep(60)",
    )
    env = e2e.bot_env(TOKEN, USER, tmp_path, "")
    async with e2e.test_bot(env, tmp_path) as process:
        assert process.returncode is None
    assert process.returncode is not None


async def test_bot_that_exits_at_startup_is_reported(monkeypatch, tmp_path):
    stand_in(monkeypatch, "raise SystemExit(1)")
    with pytest.raises(e2e.CheckFailed, match="exited during startup"):
        async with e2e.test_bot(e2e.bot_env(TOKEN, USER, tmp_path, ""), tmp_path):
            pytest.fail("the block must not run")


class FakeTelegram:
    """Answers like the bot would, and writes its request log line."""

    def __init__(self, log, replay=True, log_line=f"request platform=tiktok user={USER}\n"):
        self.log, self.replay, self.log_line = log, replay, log_line
        self.history = []
        self.sent = 0

    async def send_message(self, peer, link, link_preview):
        self.sent += 1
        with self.log.open("a") as log:
            log.write(self.log_line)
        document = 7 if self.replay else self.sent
        self.history = [
            message(text=e2e.STATUS, reply_to=self.sent),
            message(video=document, reply_to=self.sent),
        ]
        return SimpleNamespace(id=self.sent)

    async def get_messages(self, peer, min_id, limit):
        return self.history


@pytest.fixture
def no_wait(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(e2e.asyncio, "sleep", lambda seconds: real(0))


CACHE_CASES = [("video", e2e.VIDEO, "video", 1), ("cache", e2e.VIDEO, "video", 1)]


async def run_cases(tmp_path, **fake):
    log = tmp_path / "medier.log"
    log.write_text("")
    client = FakeTelegram(log, **fake)
    running = SimpleNamespace(returncode=None)
    return await e2e.run_cases(client, "peer", USER, running, log, CACHE_CASES)


@pytest.mark.parametrize(("replay", "code"), [(True, 0), (False, 1)])
async def test_cases_report_pass_or_fail(tmp_path, no_wait, capsys, replay, code):
    assert await run_cases(tmp_path, replay=replay) == code
    output = capsys.readouterr().out
    assert "PASS video" in output
    assert ("PASS cache" if replay else "FAIL cache") in output
    assert str(USER) not in output


async def test_missing_request_log_fails(tmp_path, no_wait, capsys):
    assert await run_cases(tmp_path, log_line="") == 1
    assert "FAIL video ambiguous or missing log" in capsys.readouterr().out


async def test_second_poller_during_the_run_stops_it(tmp_path, no_wait):
    line = f"request platform=tiktok user={USER}\nFailed to fetch updates - TelegramConflictError\n"
    with pytest.raises(e2e.CheckFailed, match="another poller"):
        await run_cases(tmp_path, log_line=line)


async def test_busy_token_stops_before_the_bot_starts_or_anything_is_sent(monkeypatch):
    class BusyBot:
        def __init__(self, token):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get_me(self):
            return SimpleNamespace(id=111, username="test_bot")

        async def get_updates(self, **kwargs):
            raise TelegramConflictError(GetUpdates(), "conflict")

    @asynccontextmanager
    async def started(*args):
        pytest.fail("the bot must not start")
        yield

    monkeypatch.setattr(e2e, "Bot", BusyBot)
    monkeypatch.setattr(e2e, "test_bot", started)
    client = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(id=USER, bot=False)),
        send_message=AsyncMock(),
        get_entity=AsyncMock(),
    )
    with pytest.raises(e2e.CheckFailed, match="another poller"):
        await e2e.run(client, TOKEN)
    client.send_message.assert_not_called()


async def test_run_needs_a_login_first(monkeypatch):
    monkeypatch.setattr(e2e, "telegram_client", lambda *args: pytest.fail("no client without a session"))
    with pytest.raises(e2e.CheckFailed, match="e2e-login"):
        await e2e.main([])


async def test_login_stores_owner_only_files_and_prints_no_secrets(monkeypatch, tmp_path, capsys):
    secrets = {
        "Telegram API ID: ": "12345",
        "Telegram API hash: ": "0123456789abcdef0123456789abcdef",
        "Test bot token (not your real bot): ": TOKEN,
    }

    class Client:
        def __init__(self, home):
            self.home = home

        async def connect(self):
            self.connected = True

        async def start(self, phone, code_callback, password):
            assert self.connected and self._update_loop, "stop the update loop before signing in"
            (self.home / "user.session").write_text("")
            (self.home / "user.session").chmod(0o644)
            print("Signed in successfully as Private Name")

        async def disconnect(self):
            pass

    monkeypatch.setattr(e2e, "getpass", secrets.__getitem__)
    monkeypatch.setattr(e2e.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(e2e, "telegram_client", lambda home, app: Client(home))
    assert await e2e.main(["--login"]) == 0
    assert capsys.readouterr().out == "Session ready\n"
    for name in ("config.json", "user.session"):
        assert stat.S_IMODE(os.stat(tmp_path / "private" / name).st_mode) == 0o600


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://www.tiktok.com/@a/video/1", "download_tiktok"),
        ("https://www.facebook.com/reel/1", "download_facebook"),
    ],
)
def test_check_link_reports_video_bytes(monkeypatch, tmp_path, capsys, url, name):
    def prepare(download, link, folder):
        assert download is getattr(check_link, name)
        (folder / "video.mp4").write_bytes(b"12345")

    monkeypatch.setenv("URL", url)
    monkeypatch.setattr(check_link, "_prepare_video", prepare)
    check_link.check(tmp_path)
    assert capsys.readouterr().out == "video bytes: 5\n"


def post(folder, skipped=()):
    (folder / "1.jpg").write_bytes(b"123")
    return Post([MediaFile(folder / "1.jpg", Kind.PHOTO)], skipped=skipped)


def test_check_link_follows_a_slideshow(monkeypatch, tmp_path, capsys):
    def prepare(*args):
        raise Slideshow("https://www.tiktok.com/@a/photo/1")

    monkeypatch.setenv("URL", "https://vt.tiktok.com/x")
    monkeypatch.setattr(check_link, "_prepare_video", prepare)
    monkeypatch.setattr(check_link, "_gallery_post", lambda url, folder, slideshow: post(folder))
    check_link.check(tmp_path)
    assert capsys.readouterr().out == "photo bytes: 3\n"


def test_check_link_fails_on_skipped_items_and_passes_no_cookies_by_default(monkeypatch, tmp_path):
    def fetch(url, folder, browser):
        assert browser is None
        return post(folder, skipped=("Item 2 skipped",))

    monkeypatch.delenv("COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.setenv("URL", "https://www.instagram.com/p/a/")
    monkeypatch.setattr(check_link, "_fetch", fetch)
    with pytest.raises(SystemExit, match="1 items skipped"):
        check_link.check(tmp_path)


def test_refuses_when_no_real_token_is_known(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN")
    with pytest.raises(e2e.CheckFailed, match="no BOT_TOKEN"):
        e2e.require_test_token(TOKEN)


def test_refuses_the_main_checkouts_bot_from_a_worktree(monkeypatch, tmp_path):
    monkeypatch.delenv("BOT_TOKEN")
    main = tmp_path / "main"
    git = [
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-C",
        str(main),
    ]
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", "--detach", str(tmp_path / "wt")], check=True)
    (main / ".env").write_text("BOT_TOKEN=111:real-secret\n")
    monkeypatch.setattr(e2e, "REPO", tmp_path / "wt")
    with pytest.raises(e2e.CheckFailed, match="separate test bot"):
        e2e.require_test_token(TOKEN)
    e2e.require_test_token("222:test-token")


def user_client():
    return SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(id=USER, bot=False)),
        send_message=AsyncMock(),
        get_entity=AsyncMock(),
    )


async def test_run_refuses_the_real_token_before_using_it(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "111:real-secret")
    monkeypatch.setattr(e2e, "Bot", lambda token: pytest.fail("the token must not be used"))
    client = user_client()
    with pytest.raises(e2e.CheckFailed, match="separate test bot"):
        await e2e.run(client, TOKEN)
    client.send_message.assert_not_called()


async def test_login_refuses_the_real_token_before_storing_it(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_TOKEN", "111:real-secret")
    secrets = {
        "Telegram API ID: ": "12345",
        "Telegram API hash: ": "0123456789abcdef0123456789abcdef",
        "Test bot token (not your real bot): ": TOKEN,
    }
    monkeypatch.setattr(e2e, "getpass", secrets.__getitem__)
    monkeypatch.setattr(e2e.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(e2e, "telegram_client", lambda *args: pytest.fail("no login with the real token"))
    with pytest.raises(e2e.CheckFailed, match="separate test bot"):
        await e2e.main(["--login"])
    assert not (tmp_path / "private/config.json").exists()


async def test_nothing_is_sent_to_a_peer_that_is_not_the_test_bot(monkeypatch):
    class IdleBot:
        def __init__(self, token):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get_me(self):
            return SimpleNamespace(id=111, username="test_bot")

        async def get_updates(self, **kwargs):
            return []

    @asynccontextmanager
    async def started(*args):
        pytest.fail("the bot must not start")
        yield

    monkeypatch.setattr(e2e, "Bot", IdleBot)
    monkeypatch.setattr(e2e, "test_bot", started)
    monkeypatch.setattr(e2e, "PROBE_SECONDS", 0)
    client = user_client()
    client.get_entity.return_value = SimpleNamespace(bot=True, id=222)
    with pytest.raises(e2e.CheckFailed, match="identity mismatch"):
        await e2e.run(client, TOKEN)
    client.send_message.assert_not_called()


def test_client_turns_off_pushed_updates_and_entity_storage(tmp_path):
    pytest.importorskip("telethon")
    client = e2e.telegram_client(tmp_path, {"api_id": 1, "api_hash": "0" * 32})
    assert client._no_updates and not client.session.save_entities
    client.session.close()


async def test_no_connect_starts_telethons_update_loop(tmp_path):
    pytest.importorskip("telethon")
    client = e2e.telegram_client(tmp_path, {"api_id": 1, "api_hash": "0" * 32})
    # Telethon's real connect and data center switch, with the network replaced.
    client._sender = SimpleNamespace(
        connect=AsyncMock(return_value=True),
        send=AsyncMock(),
        disconnect=AsyncMock(),
        auth_key=SimpleNamespace(key=None),
    )
    client.session.save = lambda: None
    client.get_me = AsyncMock(return_value=None)
    client._get_dc = AsyncMock(return_value=SimpleNamespace(id=5, ip_address="127.0.0.1", port=443))
    tasks = []
    try:
        await e2e.connect(client)
        tasks.append(client._updates_handle)
        await client._switch_dc(5)
        tasks.append(client._updates_handle)
        assert tasks[0] is not tasks[1]
        # Check what each task runs before letting it run: the real loop never yields against this sender.
        assert [task.get_coro().__name__ for task in tasks] == ["no_updates", "no_updates"]
    finally:
        client._updates_handle.cancel()
        client._keepalive_handle.cancel()
        client.session.close()


async def test_run_command_stops_the_update_loop_before_connecting(monkeypatch, tmp_path):
    home = e2e.private_home()
    (home / "config.json").write_text('{"api_id": 1, "api_hash": "0", "bot_token": "111:test-token"}')
    (home / "user.session").write_text("")
    client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock())

    async def run(connected, token):
        connected.connect.assert_awaited_once()
        assert connected._update_loop
        return 0

    monkeypatch.setattr(e2e, "telegram_client", lambda *args: client)
    monkeypatch.setattr(e2e, "run", run)
    assert await e2e.main([]) == 0


async def test_run_needs_a_user_account():
    client = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=USER, bot=True)))
    with pytest.raises(e2e.CheckFailed, match="user account"):
        await e2e.run(client, "222:test-token")


async def test_only_replies_to_the_request_count(tmp_path, no_wait):
    stray = message(video=1, reply_to=99)
    answer = message(video=2, reply_to=5)

    class History:
        async def get_messages(self, peer, min_id, limit):
            return [stray, answer]

    assert await e2e.replies(History(), "peer", SimpleNamespace(id=5), 1) == [answer]
