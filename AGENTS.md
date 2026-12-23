## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for `cs-tungthanh/medier`. See `docs/agents/issue-tracker.md`.

### Triage labels

Use Matt Pocock's default triage labels. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single glossary and ADR directory. See `docs/agents/domain.md`.

### Mira workflow

- Start tickets only when Tung asks. Keep the daily sweep off. Check [eligibility](docs/mira-workflow.md#on-demand-pickup) before starting.
- Run at most three independent Builders at once. Sequence dependent or overlapping tickets. Keep the main checkout on `main` and use a separate worktree for each ticket and review.
- Open one issue-closing PR per ticket. Rebase onto the latest `origin/main` before review. Never push directly to `main`.
- Build, run tests, then run live checks in the background without taking desktop focus. Attach redacted evidence to the PR. Fix failures and retest before review.
- Run [Reviewer → independent read-only Codex Triager → Builder](docs/mira-workflow.md#review-and-merge) for up to three rounds. Fix every **Must fix** and retest automatically. File issues for **Skip or follow-up** findings.

### Definition of Done

Report [ready to merge](docs/mira-workflow.md#definition-of-done) when checks pass, evidence and review cover the current head, triage is complete and no blockers remain. Send Tung the PR, evidence, review and triage summary, follow-up links and merge order. Ask earlier only if Tung must act to unblock the ticket. Merge and deployment each require Tung’s explicit approval.
