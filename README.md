# medier

Personal Telegram bot: send it an Instagram or TikTok link, get the photos and videos back.

## Setup

```sh
brew install uv ffmpeg gitleaks
git config core.hooksPath .githooks   # enable the hooks: secret scanning and commit message checks
git config commit.template .gitmessage
cp .env.example .env                   # fill in BOT_TOKEN and ALLOWED_USER_IDS
uv sync
uv run medier
```

Work is tracked in GitHub Issues and the project board. Commits follow Conventional Commits; see [CONTRIBUTING.md](CONTRIBUTING.md).
