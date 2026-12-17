from medier.config import Settings


def test_parses_comma_separated_ids(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ALLOWED_USER_IDS", "111, 222,,333")
    monkeypatch.setenv("COOKIES_FROM_BROWSER", "")
    s = Settings(_env_file=None)
    assert s.allowed_user_ids == {111, 222, 333}
    assert s.cookies_from_browser is None


def test_empty_ids(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ALLOWED_USER_IDS", "")
    assert Settings(_env_file=None).allowed_user_ids == frozenset()
