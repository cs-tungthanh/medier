"""The browser-cookie retry against a synthetic Chrome profile and a stub `security` command.

HOME and PATH point into tmp_path, so no real cookie store or Keychain is read.
"""

import os
import sqlite3
import subprocess
import sys
import time

import pytest

from medier import download
from medier.download import DownloadFailed, LoginRequired, _fetch

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Chrome cookies are read through the macOS Keychain")

REEL = "https://instagram.com/reel/abc/"
NO_LOGIN = "couldn't read an Instagram login from the browser"


@pytest.fixture
def chrome(monkeypatch, tmp_path):
    """chrome(security_script, *rows) creates the profile and stub. Returns the retry's downloads."""
    home, bin_dir, workdir = tmp_path / "home", tmp_path / "bin", tmp_path / "work"
    profile = home / "Library/Application Support/Google/Chrome/Default"
    for folder in (profile, bin_dir, workdir):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    retries = []

    def anonymous_refused(url, workdir, cookies=None):
        if cookies is None:
            raise LoginRequired("refused")
        retries.append((cookies, cookies.read_text()))
        return "post"

    monkeypatch.setattr(download, "_fetch_ytdlp", anonymous_refused)

    def setup(security, *rows):
        stub = bin_dir / "security"
        stub.write_text(f"#!/bin/sh\n{security}\n")
        stub.chmod(0o755)
        with sqlite3.connect(profile / "Cookies") as db:
            db.execute("CREATE TABLE meta(key TEXT, value TEXT)")
            db.execute("INSERT INTO meta VALUES('version', '24')")
            db.execute(
                "CREATE TABLE cookies(host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB,"
                " path TEXT, expires_utc INTEGER, is_secure INTEGER)"
            )
            for host, name, value in rows:
                encrypted = b"" if value else b"v10" + bytes(32)  # no value: needs the Keychain key
                db.execute("INSERT INTO cookies VALUES(?, ?, ?, ?, '/', 0, 1)", (host, name, value, encrypted))
        return retries

    setup.workdir = workdir
    return setup


def test_unanswered_keychain_prompt_times_out(chrome, monkeypatch, tmp_path):
    pid_file, private_tmp = tmp_path / "security.pid", tmp_path / "tmp"
    private_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(private_tmp))
    retries = chrome(f"echo $$ > '{pid_file}'\nexec sleep 20", (".instagram.com", "sessionid", ""))
    monkeypatch.setattr(download, "COOKIE_TIMEOUT", 1.5, raising=False)
    prompted = []

    class WaitForPrompt(subprocess.Popen):
        """Start the time limit once `security` runs, however long the child takes to import yt-dlp."""

        def communicate(self, input=None, timeout=None):
            if timeout is not None and not prompted:
                deadline = time.monotonic() + 30
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                prompted.append(time.monotonic())
            return super().communicate(input, timeout)

    monkeypatch.setattr(download.subprocess, "Popen", WaitForPrompt)

    with pytest.raises(DownloadFailed, match=NO_LOGIN):
        _fetch(REEL, chrome.workdir, "chrome")
    assert time.monotonic() - prompted[0] < 3
    assert not retries
    # The whole process group is gone, including the command the cookie reader started.
    pid = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        pytest.fail("security is still running")
    # yt-dlp's copy of the cookie database stays in the request's workdir, which the bot deletes.
    assert not list(private_tmp.iterdir())
    assert list(chrome.workdir.glob("yt_dlp*/*.sqlite"))


def test_denied_keychain_is_not_reported_as_private_post(chrome):
    retries = chrome("exit 128", (".instagram.com", "sessionid", ""), (".instagram.com", "csrftoken", "x"))
    with pytest.raises(DownloadFailed, match=NO_LOGIN):
        _fetch(REEL, chrome.workdir, "chrome")
    assert not retries  # never retried logged out


def test_retry_gets_only_instagram_cookies_and_removes_them(chrome):
    retries = chrome("echo unused", (".instagram.com", "sessionid", "SESSION"), (".example.org", "other", "OTHER"))
    assert _fetch(REEL, chrome.workdir, "chrome") == "post"
    ((path, text),) = retries
    assert path.parent == chrome.workdir
    assert "SESSION" in text and "OTHER" not in text
    assert not path.exists()
