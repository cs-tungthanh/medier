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
- Use one branch and one issue-closing PR per ticket. Rebase onto the latest `origin/main` before requesting review. Only Tung can authorize a merge.
- After the Reviewer posts findings on the PR, a separate read-only Codex Triager checks each one against the code. The coordinator sends Tung one [decision card](docs/mira-workflow.md#review-and-merge) with all findings.
- Start Tung’s chosen action immediately without asking again. The Builder fixes only approved items. File follow-ups only when Tung selects them. Repeat review, triage and Tung’s decision after every fix round.
