import pytest
from pydantic import ValidationError

import medier
from medier.config import Settings


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc-DEF_9")
    for name in ("ALLOWED_USER_IDS", "COOKIES_FROM_BROWSER", "LOG_LEVEL"):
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
