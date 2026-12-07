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

This repository runs no workflows of its own.
