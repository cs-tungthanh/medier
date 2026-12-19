# Mira workflow

How Mira (the AI product builder) picks up work in this repo. Board: [medier project](https://github.com/users/cs-tungthanh/projects/1).

## On-demand pickup

Start Builder tasks only when Tung asks. The daily sweep is off. An open issue is eligible when it is

1. in the board's **Todo** column,
2. labelled **`mira`**, and
3. not blocked (no open native blockers: `gh api repos/cs-tungthanh/medier/issues/<n> --jq .issue_dependencies_summary.blocked_by` is `0`).

Consider eligible issues in issue-number order. Moving an issue to Todo and adding `mira` makes it eligible without starting work. Remove the label to take it back. Issues without the label, or in Backlog, are never touched.

## Parallel work

Run at most **3 Builder tasks** at once across the repo. Check active tasks before starting another. Only run independent tickets that touch different areas in parallel. Wait for the earlier PR to merge if the tickets overlap or one depends on the other. For example, finish #4 (albums) before starting #8 (caching).

## One issue, one branch, one PR

Keep the main checkout on `main`. Never use it for ticket work or reviews. Create a separate worktree for each ticket from the main checkout, replacing `<n>` with the issue number and `<branch>` with a name like `mira/4-instagram-albums`.

```sh
git fetch origin main
git worktree add ../medier-wt/issue-<n> -b <branch> origin/main
```

- Work in the ticket worktree. Before requesting review, run `git fetch origin main` and `git rebase origin/main` there.
- Open one PR per ticket with `Closes #<n>` in the body.
- Give each review a separate worktree at the PR head, for example `git worktree add --detach ../medier-wt/review-<n> <pr-head-sha>` from the main checkout.
- After the PR merges or closes, remove the ticket and review worktrees with `git worktree remove <path>`. Report any unsaved changes and leave them intact.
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

Mira only moves cards of issues it is working on.

## Review and merge

Every PR first goes to the Reviewer assistant. Mira addresses its findings, then the PR waits for Tung, who makes the merge decision. Mira does not merge its own PRs.
