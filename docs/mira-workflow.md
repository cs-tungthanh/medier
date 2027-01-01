# Mira workflow

Use the [medier project](https://github.com/users/cs-tungthanh/projects/1) to track tickets from pickup through merge.

## On-demand pickup

Start Builder tasks only when Tung asks. The daily sweep is off. An open issue is eligible when it is

1. in the board's **Todo** column,
2. labelled **`mira`**, and
3. free of open blockers. Verify that `gh api repos/cs-tungthanh/medier/issues/N --jq .issue_dependencies_summary.blocked_by` returns `0` for issue N.

Consider eligible issues in issue-number order. Moving an issue to Todo and adding `mira` makes it eligible without starting work. Remove the label to take it back. Issues without the label, or in Backlog, are never touched.

## Parallel work

Run at most **3 Builder tasks** at once across the repo. Check active tasks before starting another. Only run independent tickets that touch different areas in parallel. Wait for the earlier PR to merge if the tickets overlap or one depends on the other. For example, finish #4 (albums) before starting #8 (caching).

## One issue, one branch, one PR

Keep the main checkout on `main`. Never use it for ticket work or reviews. Create a separate worktree for each ticket from the main checkout, substituting the issue number and a short slug.

```sh
git fetch origin main
git worktree add -b mira/N-short-slug ../medier-wt/issue-N origin/main
cd ../medier-wt/issue-N
```

- Work in the ticket worktree. Before requesting review, run `git fetch origin main` and `git rebase origin/main` there.
- Open one PR per ticket with `Closes #<n>` in the body.
- Give each review a separate worktree. From the main checkout, run `git fetch origin pull/P/head` then `git worktree add --detach ../medier-wt/review-P-R FETCH_HEAD` for PR P, round R. Verify its SHA against the PR head.
- After the PR merges or closes, remove the ticket and review worktrees with `git worktree remove <path>`. Report any unsaved changes and leave them intact.
- Commits and the PR title follow [CONTRIBUTING.md](../CONTRIBUTING.md) for Conventional Commits. The squash merge uses the PR title.
- Nothing is pushed straight to `main`.

## PR template

```markdown
Closes #<issue-number>

## What
- <the change, grouped by file or area>

## Why
- <decisions and trade-offs that aren't obvious from the diff>

## How it was tested
- <commands, results and redacted evidence for the tested SHA>
```

`Closes #<n>` links the PR to the issue, so the issue closes when the PR merges.

## Board card moves

| When | Status |
|---|---|
| Mira starts work on the issue | Todo → **In Progress** |
| The PR is opened | In Progress → **In review** |
| The PR is merged | In review → **Done** |

Mira only moves cards of issues it is working on.

## Build, test and collect evidence

The Builder owns the ticket through review. Run live checks in the background without taking desktop focus. Never open or drive a desktop app for evidence.

Build with `uv build` and run `uv run --locked pytest -q`. For live checks, use the targets from [PR #29](https://github.com/cs-tungthanh/medier/pull/29) when available on the branch.

- Run `make check-link URL='…'` with a representative public post. Record media types and byte counts.
- Run `make e2e` against an isolated test bot running the PR head with a fresh log and cache. Use an authorized session and a single poller per token. Record the Telegram delivery results.

If the targets are absent, exercise the same paths headlessly on the ticket branch. Report any untested path explicitly.

For docs-only changes, verify the rendered instructions, links and examples. Explain which runtime checks do not apply and why.

Record commands, expected and actual results, and redacted output on the PR for the tested commit. Fix failures and rerun affected checks until they pass, then send the PR directly to the Reviewer. At any stage, pause only for a blocker that requires Tung (see **Needs you** below).

## Review and merge

Run up to **three rounds** without asking Tung to trigger testing, review, triage or fixes.

1. The **Reviewer** checks the current PR head against the ticket and evidence, then posts findings or a clean result on the PR.
2. A **read-only Triager** (the `triager` agent, a fresh instance each round), separate from the Reviewer and Builder, checks each finding at that SHA against the implementation, tests and counterexamples. Return a verdict with evidence for each finding. Never edit, push, approve or merge as Triager.
3. The **coordinator** posts the Triager's verdicts on the PR, then routes each verdict immediately.

| Verdict | Action |
|---|---|
| **Must fix** | The Builder fixes every confirmed defect, reruns the affected tests and live checks, updates the evidence and pushes the fix. |
| **Skip or follow-up** | File or link a GitHub issue for each finding, including the reason and a link back to the PR. |
| **Not a defect** | Record the Triager's evidence on the PR. No fix or issue is needed. |
| **Needs you** | Ask Tung to handle a login, Keychain prompt or secret, authorize spending, or make a product or scope decision. Resume once resolved. |

On every new head, repeat verification, review and triage automatically. If round three ends with a blocker or an unreviewed change, keep the PR open and ask Tung to decide whether to narrow scope or authorize further work.

## Definition of Done

Report **ready to merge** only when all of the following hold.

- The current head meets the ticket’s acceptance criteria. Relevant build, tests, live checks, Gitleaks and CI pass, with redacted evidence and any inapplicable checks explained.
- Review and triage cover that SHA. No **Must fix** or human blocker remains. Every skipped or deferred finding has a linked issue.
- The coordinator sends Tung one summary with the PR link, reviewed SHA, evidence, review and triage results, follow-up issues and merge order, including any dependencies.

Only Tung can authorize a merge or deployment. Get explicit approval for each action separately. The Builder never merges its own PR.
