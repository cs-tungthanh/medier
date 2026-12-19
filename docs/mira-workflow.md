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

1. The **Reviewer** reviews the current PR head and posts findings on the PR.
2. The **Triager** is a separate Codex assistant, distinct from both the Builder and the Reviewer. It reads the code at that head and tries to disprove each finding by tracing the relevant path and checking tests and counterexamples. It returns one row per finding to the coordinator using the table below. It never edits files, pushes, approves or merges.
3. The **coordinator** sends Tung one decision card with the full table, including skipped findings. Tung marks each **Needs you** item **in** or **out** of this PR and selects any findings to include in a follow-up issue. Skipping a finding never creates an issue automatically.

| PR finding | Triager verdict | What to include |
|---|---|---|
| Link or ID | **Must fix** | Evidence of a real defect, such as a code path and input that produce the wrong result. |
| Link or ID | **Skip or follow-up** | Why the finding does not warrant a change in this PR. |
| Link or ID | **Needs you** | The product or scope decision Tung must make, or what the Triager could not verify. |

The card offers three actions. The coordinator starts Tung’s choice immediately, without a second confirmation.

- **Send must-fix items to the Builder.** Send only the fixes Tung approved, including any **Needs you** items marked **in**. After the Builder pushes each fix round, repeat the review, triage and decision card on the new head.
- **Run a live test first.** Run the test and bring the result back to Tung with the updated table for a decision on fixes or merge.
- **Merge and put the rest in a follow-up issue.** This choice authorizes the coordinator to merge the PR. Open one issue for only the findings Tung selected. If Tung selected none, merge without filing an issue.
