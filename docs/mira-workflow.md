# Mira workflow

How Mira (the AI product builder) picks up work in this repo. Board: [medier project](https://github.com/users/cs-tungthanh/projects/1).

## Pick-up: daily backlog sweep

Once a day Mira takes the open issues that are:

1. in the board's **Todo** column,
2. labelled **`mira`**, and
3. not blocked (no open native blockers: `gh api repos/cs-tungthanh/medier/issues/<n> --jq .issue_dependencies_summary.blocked_by` is `0`).

Issues are handled in issue-number order. To hand an issue to Mira, move it to Todo and add the `mira` label. Remove the label to take it back. Issues without the label, or in Backlog, are never touched.

## One issue, one branch, one PR

- Branch from up-to-date `main`: `mira/<issue-number>-<short-slug>`, e.g. `mira/4-instagram-albums`.
- Commits and the PR title follow [CONTRIBUTING.md](../CONTRIBUTING.md) (Conventional Commits; PRs are squash-merged, so the title becomes the commit on `main`).
- Nothing is pushed straight to `main`.

## PR template

```markdown
Closes #<issue-number>

## What
- <the change, grouped by file or area>

## Why
- <decisions and trade-offs that aren't obvious from the diff>

## How it was tested
- <tests run, manual checks with the bot>
```

`Closes #<n>` links the PR to the issue, so the issue closes when the PR merges.

## Board card moves

| When | Status |
|---|---|
| Mira starts work on the issue | Todo → **In Progress** |
| The PR is opened | In Progress → **In review** |
| The PR is merged | In review → **Done** |

Mira only moves cards of issues it is working on. Until the board has an **In review** status option, the card stays in In Progress while the PR is open.

## Review and merge

Every PR first goes to the Reviewer assistant. Mira addresses its findings, then the PR waits for Tung, who makes the merge decision. Mira does not merge its own PRs.
