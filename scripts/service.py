"""Install or remove the current user's Medier LaunchAgent on macOS."""

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from string import Template
from xml.sax.saxutils import escape

TEMPLATE = Path(__file__).with_name("medier.plist")


def render(checkout: Path, logs: Path, uv: str, ffmpeg: str) -> bytes:
    return (
        Template(TEMPLATE.read_text())
        .substitute(
            checkout=escape(str(checkout)),
            logs=escape(str(logs)),
            uv=escape(uv),
            ffmpeg_dir=escape(str(Path(ffmpeg).parent)),
        )
        .encode()
    )


def main(action: str) -> None:
    if sys.platform != "darwin":
        raise SystemExit("LaunchAgents require macOS")
    library = Path.home() / "Library"
    logs = library / "Logs/medier"
    label = plistlib.loads(TEMPLATE.read_bytes())["Label"]
    plist = library / "LaunchAgents" / f"{label}.plist"
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{label}"
    loaded = subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0

    if action == "uninstall":
        try:
            if loaded:
                subprocess.run(["launchctl", "bootout", target], check=True)
        finally:
            # Even if bootout fails, the agent must not load again at the next login.
            plist.unlink(missing_ok=True)
        return

    if action != "install":
        raise SystemExit("Expected install or uninstall")
    if loaded:
        raise SystemExit(f"Already installed. Restart with launchctl kickstart -k {target}")
    if not Path(".env").is_file():
        raise SystemExit("Configure .env in the checkout first")
    uv, ffmpeg = shutil.which("uv"), shutil.which("ffmpeg")
    if not uv or not ffmpeg:
        raise SystemExit("Install uv and ffmpeg first")
    command = r"(^|/)(uv run( [^ ]+)* medier|bin/medier)$"
    poller = subprocess.run(["pgrep", "-f", command], capture_output=True)
    if poller.returncode != 1:
        raise SystemExit("Check for an existing Medier process and stop it before installing")

    from medier import load_settings
    from medier.config import Settings

    # The agent gets only PATH, so check what .env provides without this shell's overrides.
    for name in list(os.environ):
        if name.lower() in Settings.model_fields:
            del os.environ[name]
    settings = load_settings()
    if not settings.allowed_user_ids:
        raise SystemExit("Set ALLOWED_USER_IDS in .env before installing")
    config = render(Path.cwd(), logs, uv, ffmpeg)
    plistlib.loads(config)
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(config)
    try:
        subprocess.run(["launchctl", "bootstrap", domain, plist], check=True)
    except subprocess.CalledProcessError:
        plist.unlink()
        raise
    print(f"Loaded {target}. Log in {settings.log_file.expanduser()}, startup errors in {logs}")


if __name__ == "__main__":
    main(sys.argv[1])
