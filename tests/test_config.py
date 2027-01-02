import io
import logging
import os

import pytest
from pydantic import ValidationError

import medier
from medier.config import Settings


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc-DEF_9")
    for name in ("ALLOWED_USER_IDS", "COOKIES_FROM_BROWSER", "LOG_LEVEL", "LOG_FILE"):
        monkeypatch.delenv(name, raising=False)


def test_parses_comma_separated_ids(monkeypatch):
    monkeypatch.setenv("ALLOWED_USER_IDS", "111, 222,,333")
    monkeypatch.setenv("COOKIES_FROM_BROWSER", "")
    s = Settings(_env_file=None)
    assert s.allowed_user_ids == {111, 222, 333}
    assert s.cookies_from_browser is None


def test_empty_ids(monkeypatch):
    monkeypatch.setenv("ALLOWED_USER_IDS", "")
    assert Settings(_env_file=None).allowed_user_ids == frozenset()


def test_log_level_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", " debug ")
    assert Settings(_env_file=None).log_level == "DEBUG"


@pytest.mark.parametrize("level", ["", "VERBOSE", "10"])
def test_bad_log_level(monkeypatch, level):
    monkeypatch.setenv("LOG_LEVEL", level)
    with pytest.raises(ValidationError, match="log_level"):
        Settings(_env_file=None)


@pytest.mark.parametrize("token", ["", "abc", "123:", ":abc", "123:abc def", "x123:abc"])
def test_bad_token(monkeypatch, token):
    monkeypatch.setenv("BOT_TOKEN", token)
    with pytest.raises(ValidationError, match="bot_token"):
        Settings(_env_file=None)


def test_startup_error_does_not_echo_token(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "999:SECRET VALUE")
    monkeypatch.chdir("/")
    with pytest.raises(SystemExit) as exc:
        medier.load_settings()
    message = str(exc.value)
    assert "BOT_TOKEN" in message and "@BotFather" in message
    assert "SECRET" not in message


class Stderr(io.StringIO):
    def __init__(self, tty: bool):
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.fixture
def configure(monkeypatch):
    """configure(log_file, tty) -> the fake stderr, with the real root logger restored afterwards."""
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level

    def apply(log_file, tty=False):
        stderr = Stderr(tty)
        monkeypatch.setattr("sys.stderr", stderr)
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        medier.configure_logging(Settings(_env_file=None, log_file=log_file))
        return stderr

    yield apply
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    root.handlers[:] = saved
    root.setLevel(level)


def test_log_rotates_and_redacts_urls_tokens_and_cookies(configure, tmp_path):
    path = tmp_path / "logs" / "medier.log"
    stderr = configure(path)
    (handler,) = logging.getLogger().handlers
    handler.maxBytes = 300
    for index in range(20):
        logging.getLogger("other.library").warning(
            "request %s https://cdn/item?secret=abc 123:abc-DEF_9 Cookie: sessionid=hidden", index
        )
    assert "request 19" in path.read_text()
    files = list(path.parent.iterdir())
    assert len(files) == handler.backupCount + 1
    for file in files:
        text = file.read_text()
        assert "secret" not in text and "abc-DEF" not in text and "hidden" not in text
        assert "<url> <token> Cookie: <redacted>" in text
    assert not stderr.getvalue(), "a redirected stderr is never rotated, so it must not get a copy"


def test_log_files_are_private_in_a_shared_folder(configure, tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    folder.chmod(0o755)
    old = os.umask(0o022)
    try:
        configure(folder / "medier.log")
        logging.warning("before rollover")
        (handler,) = logging.getLogger().handlers
        handler.doRollover()
        logging.warning("after rollover")
    finally:
        os.umask(old)
    files = sorted(folder.glob("medier.log*"))
    assert len(files) == 2
    assert all(file.stat().st_mode & 0o077 == 0 for file in files)


def test_traceback_is_redacted(configure, tmp_path):
    path = tmp_path / "medier.log"
    configure(path)
    try:
        raise RuntimeError("failed at https://cdn/x?sig=hidden with 123:abc-DEF_9")
    except RuntimeError:
        logging.exception("boom")
    text = path.read_text()
    assert "Traceback" in text and "hidden" not in text and "abc-DEF" not in text


def test_terminal_also_gets_the_log(configure, tmp_path):
    stderr = configure(tmp_path / "medier.log", tty=True)
    logging.warning("hello https://cdn/x?sig=hidden")
    assert "hello <url>" in stderr.getvalue() and "hello <url>" in (tmp_path / "medier.log").read_text()


def test_crash_is_logged_redacted(configure, monkeypatch, tmp_path):
    path = tmp_path / "medier.log"

    async def crash(settings):
        raise RuntimeError("https://api.telegram.org/bot123:abc-DEF_9/getUpdates failed")

    monkeypatch.setattr(medier, "run", crash)
    monkeypatch.setattr(medier, "load_settings", lambda: Settings(_env_file=None, log_file=path))
    configure(path)  # restores the root logger that main() configures
    root = logging.getLogger()
    root.removeHandler(root.handlers[0])
    with pytest.raises(SystemExit) as exc:
        medier.main()
    assert exc.value.code == 1
    text = path.read_text()
    assert "bot crashed" in text and "RuntimeError: <url> failed" in text and "abc-DEF" not in text


def test_log_file_that_cannot_be_made_private_falls_back_to_stderr(configure, monkeypatch, tmp_path):
    def refuse(*_args):
        raise PermissionError

    monkeypatch.setattr("os.chmod", refuse)
    stderr = configure(tmp_path / "medier.log")
    logging.warning("still logged")
    assert "File logging unavailable" in stderr.getvalue() and "still logged" in stderr.getvalue()


def test_unwritable_log_file_falls_back_to_stderr(configure, tmp_path):
    stderr = configure(tmp_path)  # a folder, not a file
    logging.warning("still logged")
    assert "File logging unavailable" in stderr.getvalue() and "still logged" in stderr.getvalue()
