import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from pydantic import ValidationError

from medier.bot import run
from medier.config import Settings
from medier.download import redact


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        # Print field names and reasons only: the input values may include the bot token.
        lines = [f"  {'.'.join(map(str, err['loc'])).upper()}: {err['msg']}" for err in exc.errors()]
        raise SystemExit("Invalid settings in .env:\n" + "\n".join(lines)) from None


class SafeFormatter(logging.Formatter):
    """Redact the finished line, so other libraries' messages and tracebacks are covered too."""

    def __init__(self, settings: Settings):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.token = settings.bot_token

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record).replace(self.token.get_secret_value(), "<token>"))


class PrivateFileHandler(RotatingFileHandler):
    """Owner-only log files, like the cache: they hold user IDs and usernames."""

    def _open(self):
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            stream.close()
            raise
        return stream


def configure_logging(settings: Settings) -> None:
    """Log to a rotating file, and also to stderr when someone is watching it.

    A redirected stderr (the LaunchAgent's stderr.log) is never rotated, so it gets no log lines
    unless the file can't be opened.
    """
    handlers: list[logging.Handler] = []
    failure = None
    try:
        path = settings.log_file.expanduser()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handlers.append(PrivateFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"))
    except OSError as exc:
        failure = type(exc).__name__
    if failure or sys.stderr.isatty():
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(SafeFormatter(settings))
    logging.basicConfig(level=settings.log_level, handlers=handlers)
    if failure:
        logging.warning("File logging unavailable (%s), using stderr", failure)


def main() -> None:
    settings = load_settings()
    configure_logging(settings)
    try:
        asyncio.run(run(settings))
    except Exception:
        # Python's own traceback would bypass both redaction and rotation.
        logging.critical("bot crashed", exc_info=True)
        raise SystemExit(1) from None
