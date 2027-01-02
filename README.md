# medier

Personal Telegram bot: send it an Instagram, TikTok or Facebook Reel link, get the photos and videos back.

## Setup

```sh
brew install uv ffmpeg gitleaks
git config core.hooksPath .githooks   # enable the hooks: secret scanning and commit message checks
git config commit.template .gitmessage
cp .env.example .env                   # fill in BOT_TOKEN and ALLOWED_USER_IDS
uv sync
make start
```

## Run at login on macOS

Use a permanent checkout with the steps above through `uv sync`. Set `BOT_TOKEN` and
`ALLOWED_USER_IDS` in `.env`. The bot only answers allowlisted users in private chats.
Keep the checkout in place and stop any copy of the bot using this token, including
on other machines. Two pollers can cause Telegram 409 conflicts.

```sh
chmod 600 .env
make service-install
```

The LaunchAgent starts `uv run --locked medier` now and at each login. It runs from
this checkout so the credentials stay in `.env`. macOS restarts the bot if it exits
and throttles rapid restarts to 30 seconds. Keep the Mac awake, online and logged in.
On a laptop, keep the lid open and consider preventing automatic sleep on AC power
in System Settings → Battery → Options. The display can turn off.

```sh
agent="gui/$(id -u)/com.github.cs-tungthanh.medier"
launchctl print "$agent"                       # status
launchctl kickstart -k "$agent"                # restart after a code or .env change
tail -F ~/.medier/medier.log                   # the bot's log
tail -f ~/Library/Logs/medier/{stdout,stderr}.log   # startup errors and output from outside the bot
```

Look for `Run polling` in the log, then send `/start` and a public Instagram,
TikTok or Facebook Reel link from an allowed account. Keep logs private as they can include user IDs.

```sh
make service-uninstall                         # stop and disable login startup
```

Uninstalling keeps the logs and `.env`. Run it before moving the checkout or using
`make start` again. Reinstall from the new location if you move the checkout.

## Log

The bot writes its log to `~/.medier/medier.log` (set `LOG_FILE` to move it), rotated at
5 MiB with three backups. From a terminal it also prints to stderr. When stderr is
redirected, as under the LaunchAgent, log lines go only to the file, so `stderr.log`
does not grow with them. If the file can't be opened, the log goes to stderr instead.
URLs, cookies and the bot token are redacted.

## Media cache

A link sent before is answered with the Telegram file IDs from the first delivery,
without downloading. The IDs and captions are stored in `~/.medier/media.sqlite`
(set `CACHE_PATH` to move it), never the media itself. Only complete deliveries are
saved: a post with a skipped item or a direct-link reply is downloaded again.
Delete the file to clear the cache, for example to pick up an edited post.

## Live checks

`make check-link URL=…` downloads a public post without Telegram. `make e2e` tests delivery against a
separate test bot, using your Telegram account. Read [docs/live-checks.md](docs/live-checks.md) first.

## Updating downloaders

Run `make update-extractors` when a site changes or as part of regular maintenance.
It refreshes yt-dlp and gallery-dl in `uv.lock` and runs the test suite against
that lock in a temporary environment, leaving `.venv` alone. If the tests fail, the
previous `uv.lock` is restored automatically. Run `make test` to check the current
lock alone.

Prefer running updates in a separate worktree, then review `git diff -- uv.lock` and
try a public link from each site before committing. To discard an update, run
`git restore uv.lock`, then `uv sync --locked` if `.venv` was already updated. In the
checkout the bot runs from, the next `make test`, any `uv run` or a LaunchAgent restart
installs the new versions, and the running bot switches to the new gallery-dl immediately.

## Contributing

Work is tracked in GitHub Issues and the project board. Commits follow Conventional Commits; see [CONTRIBUTING.md](CONTRIBUTING.md).
