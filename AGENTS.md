## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for `cs-tungthanh/medier`. See `docs/agents/issue-tracker.md`.

### Triage labels

Use Matt Pocock's default triage labels. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single glossary and ADR directory. See `docs/agents/domain.md`.

### Mira workflow

Start work only when Tung asks. The daily sweep is off. Follow [the Mira workflow](docs/mira-workflow.md) for eligible `mira`-labelled Todo issues.

- Run at most 3 Builder tasks at once. Sequence dependent tickets and tickets that touch the same area.
- Keep the main checkout on `main`. Give each ticket and each review its own worktree. Remove them after the PR merges or closes.
- Use one branch and one issue-closing PR per ticket. Rebase onto the latest `origin/main` before requesting review. Leave the merge to Tung.
