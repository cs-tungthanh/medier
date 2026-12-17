import asyncio
import logging

from pydantic import ValidationError

from medier.bot import run
from medier.config import Settings


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        # Print field names and reasons only: the input values may include the bot token.
        lines = [f"  {'.'.join(map(str, err['loc'])).upper()}: {err['msg']}" for err in exc.errors()]
        raise SystemExit("Invalid settings in .env:\n" + "\n".join(lines)) from None


def main() -> None:
    settings = load_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run(settings))
