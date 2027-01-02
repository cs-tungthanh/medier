# Live checks

Both checks are opt-in. Neither touches the running bot, its log or its cache. Public posts can change
or disappear.

## Check a public link

```sh
make check-link URL='https://www.tiktok.com/@duolingo/photo/7423077106806017322'
```

The bot's downloader prepares the media in a temporary folder and reports each file's type and byte count.
It takes an Instagram, TikTok or Facebook Reel link and needs no bot token, Telegram account or running
service. Instagram uses anonymous access unless `COOKIES_FROM_BROWSER` is set in your shell. `.env` is
not read. A failure prints only the error type.

## Test Telegram delivery

`make e2e` starts the bot from this checkout with a **test bot** token and sends it real posts from
**your own Telegram account**. It includes a large download and takes several minutes.

### Set up once

1. Create a second bot with [@BotFather](https://t.me/BotFather) for testing only. Do not use your real
   bot's token, and do not send the test bot any messages yourself.
2. Get an API ID and hash from [my.telegram.org](https://my.telegram.org/apps).
3. In a local terminal, run `make e2e-login`. It asks for the API ID, API hash, test bot token, phone
   number, login code and two-step password. Nothing you type is echoed.

Both targets compare the test token with your real bot's, read from `BOT_TOKEN` in your shell, this
checkout's `.env` or the main checkout's `.env` (so it also works in a worktree). They refuse the real
bot's token, and refuse to run when they find no real token to compare with.

`make e2e-login` keeps two files in `~/.config/medier-e2e/` (set `E2E_HOME` to move them): `config.json`
with the API ID, hash and test token, and `user.session`. The folder has mode 0700 and the files 0600.
A folder inside a repository is refused, and `*.session` files are also gitignored.

When it connects or signs in, Telethon asks Telegram once for the account's update state and any updates since then. The suite discards the result and keeps only the state counters. It does not run Telethon's update loop, stores no contacts in the session file and reads only the test bot's chat.

**The session file grants full access to your Telegram account.** Do not copy or share it. When you no
longer need it, end the session in Telegram under Settings → Devices and delete the folder. Delete the
folder too to change the token.

### Run

```sh
make e2e
```

The suite

1. refuses a test token that belongs to your real bot, as described above
2. polls the test token for 15 seconds, and refuses it if another poller or a webhook is using it or it
   has unread messages
3. starts this checkout's bot, answering only your account, with a fresh `CACHE_PATH` and `LOG_FILE` in
   a temporary folder
4. sends each post, waits for the reply and compares it with the new log lines
5. stops the bot, and deletes the folder if every case passed

It prints one `PASS` or `FAIL` line per case and never message text or account details. After a failure it
prints where `medier.log` and `bot.out` are. Keep them private: they hold your user ID.

| Case | Passes when |
|---|---|
| video | one TikTok video arrives |
| cache | the same link returns the same Telegram document, so nothing was uploaded again |
| unsupported | a profile link gets the unsupported-link reply |
| slideshow | one album of six photos arrives |
| reel, album | one Instagram video, then an album of three |
| large | the log shows a video over 50 MB converted to fit |
| cookies | a restricted post arrives after a retry with browser cookies (skipped by default) |

For the cookie case, set `E2E_COOKIE_BROWSER` (for example `chrome`) and `E2E_COOKIE_URL`, a single
Instagram photo or video that needs your login. The test bot then reads that browser's Instagram cookies,
which can open a Keychain prompt.

The idle check cannot see a poller that stays offline for its 15 seconds, for example on a sleeping
machine. That is why the token must belong to a bot used for nothing else. A new poller that appears
during a run stops the run.

### Drain unread messages

If the suite reports that the test bot has unread messages, run the bot once with the test token, away
from your real bot's cache and log. In this checkout, enter the token. It is not echoed or saved in shell
history:

```sh
read -rs TEST_TOKEN
```

Then start a bot that answers nobody, in a new temporary folder:

```sh
(
  repo="$PWD" dir="$(mktemp -d)" && cd "$dir" &&
  BOT_TOKEN="$TEST_TOKEN" ALLOWED_USER_IDS= COOKIES_FROM_BROWSER= \
    CACHE_PATH="$dir/media.sqlite" LOG_FILE="$dir/medier.log" LOG_LEVEL=INFO \
    uv run --project "$repo" --locked medier
)
```

Stop it with Ctrl-C a few seconds after `Run polling` appears, then run `unset TEST_TOKEN`.

The offline tests of the suite run with `make test`.
