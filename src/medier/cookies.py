"""Export a browser's Instagram cookies to a file: python -m medier.cookies BROWSER PATH

Reading them can block on a macOS Keychain prompt, so the bot runs this as a child process it can stop.
"""

import sys

from yt_dlp.cookies import YoutubeDLCookieJar, extract_cookies_from_browser


def main(browser: str, path: str) -> None:
    jar = YoutubeDLCookieJar(path)
    for cookie in extract_cookies_from_browser(browser):
        if cookie.domain.lstrip(".") == "instagram.com" or cookie.domain.endswith(".instagram.com"):
            jar.set_cookie(cookie)
    # A refused Keychain does not raise: the encrypted cookies are just missing.
    if not any(cookie.name == "sessionid" for cookie in jar):
        sys.exit("no Instagram session cookie: not logged in, or Keychain access was refused")
    jar.save()


if __name__ == "__main__":
    main(*sys.argv[1:])
