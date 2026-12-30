"""Find supported media links in a Telegram message."""

from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from aiogram.types import Message


class Platform(StrEnum):
    TIKTOK = "tiktok"
    INSTAGRAM = "instagram"
    FACEBOOK = "facebook"


_HOSTS = {
    "tiktok.com": Platform.TIKTOK,
    "vm.tiktok.com": Platform.TIKTOK,
    "vt.tiktok.com": Platform.TIKTOK,
    "instagram.com": Platform.INSTAGRAM,
    "instagr.am": Platform.INSTAGRAM,
    "facebook.com": Platform.FACEBOOK,
    "web.facebook.com": Platform.FACEBOOK,
}


_SCHEMES = {"http", "https"}


@dataclass(frozen=True)
class Link:
    url: str  # normalized http(s) URL when supported, otherwise the text as sent
    platform: Platform | None  # None: not a supported site


def normalize(url: str) -> str | None:
    """Return an absolute http(s) URL, or None if the text is not a usable web URL."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for an out-of-range port
    except ValueError:  # e.g. "http://[abc" or a bad port
        return None
    if parts.scheme.lower() not in _SCHEMES or not host:
        return None
    return parts._replace(scheme=parts.scheme.lower()).geturl()


def classify(url: str) -> Link:
    normalized = normalize(url)
    if normalized is None:
        return Link(url, None)
    host = (urlsplit(normalized).hostname or "").removeprefix("www.").removeprefix("m.")
    platform = _HOSTS.get(host)
    return Link(normalized if platform else url, platform)


def platform_of(url: str) -> Platform | None:
    return classify(url).platform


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
    return [classify(url) for url in urls_in(message)]
