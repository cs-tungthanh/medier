import os
import plistlib
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import medier

service = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/service.py"))["main"]
load_settings = medier.load_settings  # the real one; the launchctl fixture replaces it


@pytest.fixture
def launchctl(tmp_path, monkeypatch):
    checkout = tmp_path / "bot & downloads"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(shutil, "which", lambda name: f"/tools/{name}")
    settings = Mock(allowed_user_ids={1}, log_file=tmp_path / ".medier/medier.log")
    monkeypatch.setattr(medier, "load_settings", lambda: settings)
    run = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(subprocess, "run", run)
    return run


def test_install_and_remove_agent(tmp_path, launchctl, capsys):
    Path(".env").write_text("BOT_TOKEN=do-not-copy")
    service("install")
    plist = next((tmp_path / "Library/LaunchAgents").glob("*.plist"))
    config = plistlib.loads(plist.read_bytes())
    domain = f"gui/{os.getuid()}"
    launchctl.assert_called_with(["launchctl", "bootstrap", domain, plist], check=True)
    assert config["RunAtLoad"] and config["KeepAlive"]
    assert config["WorkingDirectory"] == str(Path.cwd())
    assert config["ProgramArguments"] == ["/tools/uv", "run", "--locked", "medier"]
    assert config["EnvironmentVariables"]["PATH"].startswith("/tools:")
    assert "do-not-copy" not in plist.read_text()
    logs = tmp_path / "Library/Logs/medier"
    assert logs.is_dir()
    assert config["StandardErrorPath"] == str(logs / "stderr.log")
    assert config["StandardOutPath"] == str(logs / "stdout.log")
    printed = capsys.readouterr().out
    assert f"Log in {tmp_path / '.medier/medier.log'}" in printed and f"startup errors in {logs}" in printed

    launchctl.return_value.returncode = 0
    service("uninstall")
    launchctl.assert_called_with(["launchctl", "bootout", f"{domain}/{config['Label']}"], check=True)
    assert not plist.exists()
    assert Path(".env").is_file() and logs.is_dir()


def test_refuse_existing_poller(tmp_path, launchctl):
    Path(".env").touch()
    launchctl.side_effect = [Mock(returncode=1), Mock(returncode=0)]
    with pytest.raises(SystemExit, match="existing Medier"):
        service("install")
    assert not (tmp_path / "Library/LaunchAgents").exists()


@pytest.mark.parametrize(
    ("loaded", "env", "allowed", "message"),
    [
        (True, True, {1}, "Already installed"),
        (False, False, {1}, "Configure .env"),
        (False, True, set(), "ALLOWED_USER_IDS"),
    ],
)
def test_refuse_install(tmp_path, launchctl, monkeypatch, loaded, env, allowed, message):
    if env:
        Path(".env").touch()
    monkeypatch.setattr(medier, "load_settings", lambda: Mock(allowed_user_ids=allowed))
    # launchctl print succeeds only when loaded; pgrep exits 1 when no poller is running.
    launchctl.side_effect = lambda args, **_: Mock(returncode=0 if loaded else 1)
    with pytest.raises(SystemExit, match=message):
        service("install")
    assert not (tmp_path / "Library/LaunchAgents").exists()
    assert all(call.args[0][1] != "bootstrap" for call in launchctl.call_args_list)


def test_install_ignores_shell_settings(tmp_path, launchctl, monkeypatch):
    Path(".env").write_text("BOT_TOKEN=1:fake")
    monkeypatch.setattr(medier, "load_settings", load_settings)
    monkeypatch.setenv("ALLOWED_USER_IDS", "1")
    with pytest.raises(SystemExit, match="ALLOWED_USER_IDS"):
        service("install")
    assert not (tmp_path / "Library/LaunchAgents").exists()


def test_failed_bootstrap_removes_plist(tmp_path, launchctl):
    Path(".env").touch()
    error = subprocess.CalledProcessError(5, "launchctl")

    def run(args, **_):
        if args[1] == "bootstrap":
            raise error
        return Mock(returncode=1)

    launchctl.side_effect = run
    with pytest.raises(subprocess.CalledProcessError) as raised:
        service("install")
    assert raised.value is error
    assert not list((tmp_path / "Library/LaunchAgents").iterdir())


def test_failed_bootout_still_removes_plist(tmp_path, launchctl):
    Path(".env").touch()
    service("install")
    plist = next((tmp_path / "Library/LaunchAgents").glob("*.plist"))

    def run(args, **_):
        if args[1] == "bootout":
            raise subprocess.CalledProcessError(5, "launchctl")
        return Mock(returncode=0)

    launchctl.side_effect = run
    with pytest.raises(subprocess.CalledProcessError):
        service("uninstall")
    assert not plist.exists()
