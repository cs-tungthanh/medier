# Live checks

## Check a public link

Run `make check-link URL='https://www.tiktok.com/@duolingo/photo/7423077106806017322'`.
The downloader prepares the media in a temporary folder and reports each file's
type and byte count. No bot token, Telegram session or running service is needed.
Instagram uses anonymous access unless you explicitly export `COOKIES_FROM_BROWSER`.

## Test Telegram delivery

This opt-in suite sends real messages to the bot configured in `.env`. It includes
a large download and may take several minutes. Public posts can change or disappear.

1. Use a spare Telegram user if possible. Add its numeric ID to the test bot's
   `ALLOWED_USER_IDS`. Use a dedicated bot token or stop the existing poller first.
2. Obtain your own credentials from [Telegram](https://my.telegram.org/apps).
   Run `make e2e-login` in a private local terminal and complete Telegram sign-in
   there. Keep the ignored `secrets/e2e/` directory private. The session grants
   account access. Revoke it in Telegram's Devices settings when no longer needed.
3. Start the bot from this branch. Use a fresh cache and log for each run.
   For example, in one terminal run

   ```sh
   mkdir -p tmp
   export CACHE_PATH="$PWD/tmp/run-$(date +%s).sqlite"
   export LOG_FILE="$PWD/tmp/e2e.log"
   make start
   ```

4. In another terminal in this checkout, run `LOG_FILE="$PWD/tmp/e2e.log" make e2e`.
   Use INFO logging and keep the bot idle during the run. The client checks
   each reply alongside the new log records and fails on overlapping requests.
   To verify cookie fallback, configure `COOKIES_FROM_BROWSER` in the bot's
   settings and export `E2E_COOKIE_URL` for a single Instagram photo or video
   that requires your login. Otherwise the cookie check is skipped.
5. Stop the test bot and restore any previous poller.

For offline checks of the assertions run
`uv run --locked --group e2e pytest -q scripts/e2e_checks.py`.
