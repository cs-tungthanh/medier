# mediadownloader

Personal Telegram bot: send it an Instagram or TikTok link, get the photos and videos back.

## Setup

```sh
brew install uv ffmpeg gitleaks
git config core.hooksPath .githooks   # enable the secret-scanning pre-commit hook
cp .env.example .env                   # fill in BOT_TOKEN and ALLOWED_USER_IDS
uv sync
uv run mediadownloader
```

Work is tracked in GitHub Issues and the project board.
