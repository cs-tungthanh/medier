"""Find supported media links in a Telegram message."""

from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from aiogram.types import Message


class Platform(StrEnum):
    TIKTOK = "tiktok"
    INSTAGRAM = "instagram"


_HOSTS = {
    "tiktok.com": Platform.TIKTOK,
    "vm.tiktok.com": Platform.TIKTOK,
    "vt.tiktok.com": Platform.TIKTOK,
    "instagram.com": Platform.INSTAGRAM,
    "instagr.am": Platform.INSTAGRAM,
}


@dataclass(frozen=True)
class Link:
    url: str
    platform: Platform | None  # None: not a supported site


def platform_of(url: str) -> Platform | None:
    if "://" not in url:
        url = "https://" + url
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    return _HOSTS.get(host)


def urls_in(message: Message) -> list[str]:
    """URLs Telegram detected in the text or caption, plus hidden text links, in order, without duplicates."""
    text = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or []
    found: list[str] = []
    for entity in entities:
        if entity.type == "url":
            found.append(entity.extract_from(text))
        elif entity.type == "text_link" and entity.url:
            found.append(entity.url)
    return list(dict.fromkeys(found))


def links_in(message: Message) -> list[Link]:
    return [Link(url, platform_of(url)) for url in urls_in(message)]
