# Contributing

## Commit messages

Commits and pull request titles follow [Conventional Commits](https://www.conventionalcommits.org):

```
<type>(<optional scope>)!: <description>

<optional body: what and why>

<optional footer: Closes #12, BREAKING CHANGE: ...>
```

| Type | Use for |
|---|---|
| `feat` | A new capability |
| `fix` | A bug fix |
| `docs` | Documentation only |
| `style` | Formatting, no behavior change |
| `refactor` | Code change that neither fixes a bug nor adds a feature |
| `perf` | Performance improvement |
| `test` | Adding or fixing tests |
| `build` | Dependencies, packaging (`build(deps): bump yt-dlp`) |
| `ci` | GitHub Actions and other CI config |
| `chore` | Maintenance that fits nowhere else |
| `revert` | Reverting a previous commit |

Rules:
- The subject is at most 72 characters, written in the imperative ("add", not "added"), with no trailing period.
- Scopes are optional, lowercase: `bot`, `config`, `links`, `instagram`, `tiktok`, `deps`, ...
- Add `!` after the type or scope for a breaking change, and explain it in a `BREAKING CHANGE:` footer.
- Reference issues in the footer: `Closes #3`.

Examples:

```
feat(instagram): download reels and video posts
fix(links): treat malformed URLs as unsupported
build(deps): bump yt-dlp to 2026.12.12
```

### How it is enforced

- **Locally:** the `commit-msg` hook in `.githooks/` runs `scripts/check-commit-msg.sh`. Enable the hooks once per clone:
  ```sh
  git config core.hooksPath .githooks
  git config commit.template .gitmessage   # optional: shows the format in your editor
  ```
- **On GitHub:** the `commits` workflow checks the pull request title and every commit in the pull request.
- Pull requests are **squash-merged**, so the PR title becomes the commit on `main`.
