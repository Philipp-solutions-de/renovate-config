# renovate-config

A shared Renovate preset and a small GitHub Action for security fixes. A dependency with a
known hole gets a fix pull request within the hour, labelled `security`. When the hole is in
CISA's catalogue of Known Exploited Vulnerabilities (KEV), the pull request also gets `kev`.

Renovate opens the pull requests; a person or an agent judges them. Nothing here merges
anything. Each repository keeps its own merge rules.

## Use it

`renovate.json`, for security fixes only and no ordinary version updates:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["github>Philipp-solutions-de/renovate-config:security-only"]
}
```

Or beside a repository's own rules: `"extends": ["config:recommended",
"github>Philipp-solutions-de/renovate-config"]`.

Then turn on Dependabot alerts in the repository (Settings, Code security), because
Renovate's `vulnerabilityAlerts` reads them. Leave Dependabot version updates off: two bots
for one upgrade is two pull requests.

And a workflow, `.github/workflows/renovate-security.yml`, that runs the pass every hour and
when Renovate opens a pull request:

```yaml
name: Renovate security
on:
  schedule:
    - cron: "17 * * * *"
  pull_request:
    types: [opened, reopened, edited, labeled]
  workflow_dispatch:
permissions:
  contents: read
  issues: write
  pull-requests: write
concurrency:
  group: renovate-security
  cancel-in-progress: false
jobs:
  pass:
    if: github.event_name != 'pull_request' || github.event.pull_request.user.login == 'renovate[bot]'
    runs-on: ubuntu-latest   # or your own runner
    timeout-minutes: 5
    steps:
      - uses: Philipp-solutions-de/renovate-config/security-pass@main
        with:
          poke: ${{ github.event_name != 'pull_request' }}
```

## The preset (`default.json`)

| Setting | Why |
|---|---|
| `vulnerabilityAlerts.enabled`, `schedule: at any time` | A hole does not wait for the repository's update window. |
| `prCreation: immediate`, `minimumReleaseAge: null`, `dependencyDashboardApproval: false` | Nothing holds a fix back: no waiting for checks, release age or a click in the dashboard. |
| `vulnerabilityFixStrategy: lowest` | The smallest version step that fixes the hole, so the pull request is easy to judge. |
| `addLabels: security` | Every fix pull request carries `security`, beside the repository's own labels. |
| `osvVulnerabilityAlerts: true` | OSV covers PyPI, npm, Go, Composer and more beyond GitHub's own database. Renovate reads a copy up to a day old, so GitHub's Dependabot alerts stay the fast path. |

Renovate always creates security pull requests, even past `prConcurrentLimit`.

`security-only.json` adds `config:recommended` and turns every ordinary update off;
`vulnerabilityAlerts` turns a package back on when it has a hole.

## The pass (`security-pass/`)

The hosted Renovate app on its free plan runs a repository about every four hours. The pass
makes it an hour, and adds what Renovate cannot know.

1. **`kev`.** For each open Renovate security pull request it collects the CVE ids in the
   body, resolves GHSA ids to CVEs through GitHub's advisory database, and compares them with
   [`cisagov/kev-data`](https://github.com/cisagov/kev-data). A match gets the label `kev`. It
   runs when Renovate opens or edits a pull request, and every hour, because KEV grows.
2. **Run Renovate.** It ticks the "run again" box in the Dependency Dashboard; the app runs on
   that edit, measured at about 90 seconds. A box still ticked an hour later means Renovate
   did not run, and the job prints a warning.

It uses only the repository's own `GITHUB_TOKEN` and Python's standard library. Its tests run
before every pass, so a broken change stops the pass instead of mislabelling:

```sh
python3 -m unittest discover -s security-pass -v
```

## The merge pass (`merge-pass/`)

Optional. It merges a Renovate security pull request once a named approver has approved it,
for repositories where no branch protection can require that review.

For each open pull request by `renovate[bot]` labelled `security`, it merges only when:

1. an approver (input `approvers`) approved the pull request's **current** commit after it
   became the head, and no approver's latest review asks for changes. When a branch is
   force-pushed, a Renovate rebase included, GitHub moves an earlier review's `commit_id` to
   the new head. So the pass also requires the approval to be newer than the last force-push
   and the head's committer date. Private repositories on the free plan cannot set "dismiss
   stale approvals", which leaves this check as the only guard;
2. at least one check ran on that commit and every check and status is green. A repository
   without checks never merges this way. A Renovate branch opened before the repository had a
   CI workflow gets no CI run, not even when the pull request is reopened; the pass says so,
   and the fix is the rebase box in the pull request, then an approval of the new commit.

It squash-merges pinned to the approved commit. A merge made with `GITHUB_TOKEN` starts no
workflow, so the pass starts them itself: `dispatch` names the workflow files to run on the
default branch (the build that publishes an image, say). With `release: patch` it also tags
the next `vX.Y.Z` on the merge commit and runs `release-dispatch` at that tag. Each step is
written as a comment on the pull request.

```yaml
name: Renovate merge
on:
  pull_request_review:
    types: [submitted]
  schedule:
    - cron: "*/15 * * * *"
  workflow_dispatch:
permissions:
  actions: write
  checks: read
  contents: write
  issues: write
  pull-requests: write
  statuses: read
concurrency:
  group: renovate-merge
  cancel-in-progress: false
jobs:
  merge:
    if: github.event_name != 'pull_request_review' || github.event.pull_request.user.login == 'renovate[bot]'
    runs-on: ubuntu-latest   # or your own runner
    timeout-minutes: 5
    steps:
      - uses: Philipp-solutions-de/renovate-config/merge-pass@<commit>
        with:
          approvers: your-reviewer,your-agent
          dispatch: build.yml
```

Pin the action by commit: it holds a token that can merge. A `permissions` block grants only
what it names, so `checks: read` and `statuses: read` must be there, or reading the checks
fails with 403. The schedule catches a pull
request whose checks finish after the approval.

This repository runs no workflows of its own.
