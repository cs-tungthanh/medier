from datetime import datetime

import pytest
from aiogram.types import Chat, Message, MessageEntity

from medier.links import Platform, links_in, platform_of


@pytest.mark.parametrize(
    ("url", "platform"),
    [
        ("https://www.tiktok.com/@user/video/123", Platform.TIKTOK),
        ("https://vm.tiktok.com/ZMabc/", Platform.TIKTOK),
        ("vt.tiktok.com/ZSabc", Platform.TIKTOK),
        ("https://www.instagram.com/reel/Cxyz/?igsh=1", Platform.INSTAGRAM),
        ("https://instagram.com/p/Cxyz/", Platform.INSTAGRAM),
        ("https://m.instagram.com/p/Cxyz/", Platform.INSTAGRAM),
        ("https://youtube.com/shorts/abc", None),
        ("https://notinstagram.com/p/x", None),
    ],
)
def test_platform_of(url, platform):
    assert platform_of(url) == platform


def _message(text, entities):
    return Message(message_id=1, date=datetime.now(), chat=Chat(id=1, type="private"), text=text, entities=entities)


def test_links_in_uses_entities_and_dedupes():
    text = "look https://vm.tiktok.com/ZMabc/ and this and https://vm.tiktok.com/ZMabc/"
    first = text.index("https")
    last = text.rindex("https")
    entities = [
        MessageEntity(type="url", offset=first, length=len("https://vm.tiktok.com/ZMabc/")),
        MessageEntity(type="text_link", offset=text.index("this"), length=4, url="https://www.instagram.com/p/Cxyz/"),
        MessageEntity(type="url", offset=last, length=len("https://vm.tiktok.com/ZMabc/")),
    ]
    links = links_in(_message(text, entities))
    assert [(link.url, link.platform) for link in links] == [
        ("https://vm.tiktok.com/ZMabc/", Platform.TIKTOK),
        ("https://www.instagram.com/p/Cxyz/", Platform.INSTAGRAM),
    ]


def test_no_entities():
    assert links_in(_message("hello", None)) == []
