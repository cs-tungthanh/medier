from datetime import datetime

import pytest
from aiogram.types import Chat, Message, MessageEntity

from medier.links import Link, Platform, classify, links_in, normalize, platform_of


@pytest.mark.parametrize(
    ("url", "platform"),
    [
        ("https://www.tiktok.com/@user/video/123", Platform.TIKTOK),
        ("https://vm.tiktok.com/ZMabc/", Platform.TIKTOK),
        ("vt.tiktok.com/ZSabc", Platform.TIKTOK),
        ("HTTPS://WWW.INSTAGRAM.COM/reel/Cxyz/", Platform.INSTAGRAM),
        ("https://www.instagram.com/reel/Cxyz/?igsh=1", Platform.INSTAGRAM),
        ("https://instagram.com/p/Cxyz/", Platform.INSTAGRAM),
        ("https://m.instagram.com/p/Cxyz/", Platform.INSTAGRAM),
        ("https://www.facebook.com/reel/123", Platform.FACEBOOK),
        ("https://m.facebook.com/share/r/abc/", Platform.FACEBOOK),
        ("https://web.facebook.com/reel/123", Platform.FACEBOOK),
        ("https://notfacebook.com/reel/123", None),
        ("https://youtube.com/shorts/abc", None),
        ("https://notinstagram.com/p/x", None),
        ("ftp://instagram.com/p/x", None),
        ("javascript://instagram.com/p/x", None),
        ("http://[abc/p/x", None),
        ("https://instagram.com:99999/p/x", None),
        ("https://", None),
    ],
)
def test_platform_of(url, platform):
    assert platform_of(url) == platform


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("vt.tiktok.com/ZSabc", "https://vt.tiktok.com/ZSabc"),
        ("HTTP://instagram.com/p/x", "http://instagram.com/p/x"),
        ("  https://instagram.com/p/x  ", "https://instagram.com/p/x"),
        ("ftp://instagram.com/p/x", None),
        ("http://[abc", None),
    ],
)
def test_normalize(url, expected):
    assert normalize(url) == expected


def test_supported_link_carries_normalized_url():
    assert classify("vt.tiktok.com/ZSabc") == Link("https://vt.tiktok.com/ZSabc", Platform.TIKTOK)


def test_unsupported_link_keeps_original_text():
    assert classify("ftp://instagram.com/p/x") == Link("ftp://instagram.com/p/x", None)


def _message(text, entities):
    return Message(message_id=1, date=datetime.now(), chat=Chat(id=1, type="private"), text=text, entities=entities)


def _entity(text, part, **extra):
    return MessageEntity(type=extra.pop("type", "url"), offset=text.index(part), length=len(part), **extra)


def test_links_in_uses_entities_and_dedupes():
    url = "https://vm.tiktok.com/ZMabc/"
    text = f"look {url} and this and {url}"
    entities = [
        MessageEntity(type="url", offset=text.index(url), length=len(url)),
        _entity(text, "this", type="text_link", url="https://www.instagram.com/p/Cxyz/"),
        MessageEntity(type="url", offset=text.rindex(url), length=len(url)),
    ]
    assert links_in(_message(text, entities)) == [
        Link(url, Platform.TIKTOK),
        Link("https://www.instagram.com/p/Cxyz/", Platform.INSTAGRAM),
    ]


def test_malformed_url_does_not_drop_valid_one():
    bad, good = "http://[abc", "https://vm.tiktok.com/ZMabc/"
    text = f"{bad} {good}"
    links = links_in(_message(text, [_entity(text, bad), _entity(text, good)]))
    assert links == [Link(bad, None), Link(good, Platform.TIKTOK)]


def test_no_entities():
    assert links_in(_message("hello", None)) == []
