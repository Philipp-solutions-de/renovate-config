#!/usr/bin/env python3
"""The hourly security pass for a repository that Renovate watches.

Two jobs, both through the repository's own GITHUB_TOKEN:

1. Mark every open Renovate security pull request whose CVE is in CISA's KEV catalogue
   (an actively exploited hole) with the label `kev`.
2. Tick the "run again" box in Renovate's Dependency Dashboard, so the Mend app runs within
   the hour rather than on its own four-hour schedule. A box still ticked from the last pass
   means Renovate did not run in between, and the pass says so as a warning.

Standard library only; README.md describes the setup.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

KEV_URL = "https://raw.githubusercontent.com/cisagov/kev-data/main/known_exploited_vulnerabilities.json"
RENOVATE = "renovate[bot]"
KEV_LABEL = "kev"
SECURITY_LABEL = "security"
BOX_OPEN = "- [ ] <!-- manual job -->"
BOX_TICKED = "- [x] <!-- manual job -->"
CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,}\b")
GHSA_RE = re.compile(r"\bGHSA(?:-[23456789cfghjmpqrvwx]{4}){3}\b")


def ids_in(text):
    """CVE and GHSA ids named in a pull request body, as two sets."""
    text = text or ""
    return set(CVE_RE.findall(text)), set(GHSA_RE.findall(text))


def is_security_pr(pr):
    labels = {label["name"] for label in pr.get("labels", [])}
    return SECURITY_LABEL in labels or "[SECURITY]" in (pr.get("title") or "")


def has_label(pr, name):
    return name in {label["name"] for label in pr.get("labels", [])}


def tick(body):
    """The dashboard body with the run-again box ticked, or None when it holds no open box."""
    if BOX_OPEN not in (body or ""):
        return None
    return body.replace(BOX_OPEN, BOX_TICKED, 1)


class GitHub:
    def __init__(self, token, repository, api="https://api.github.com"):
        self.token = token
        self.repository = repository
        self.api = api.rstrip("/")

    def call(self, method, path, data=None):
        url = path if path.startswith("http") else f"{self.api}{path}"
        body = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def renovate_prs(self):
        prs = self.call("GET", f"/repos/{self.repository}/pulls?state=open&per_page=100") or []
        return [pr for pr in prs if pr["user"]["login"] == RENOVATE]

    def dashboard(self):
        issues = self.call(
            "GET", f"/repos/{self.repository}/issues?state=open&creator={RENOVATE}&per_page=100"
        ) or []
        for issue in issues:
            body = issue.get("body") or ""
            if "pull_request" not in issue and (BOX_OPEN in body or BOX_TICKED in body):
                return issue
        return None

    def cve_of(self, ghsa):
        try:
            advisory = self.call("GET", f"/advisories/{ghsa}")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
        return (advisory or {}).get("cve_id")

    def add_label(self, number, name):
        self.call("POST", f"/repos/{self.repository}/issues/{number}/labels", {"labels": [name]})

    def set_body(self, number, body):
        self.call("PATCH", f"/repos/{self.repository}/issues/{number}", {"body": body})


def load_kev(url=KEV_URL):
    with urllib.request.urlopen(url, timeout=60) as response:
        catalogue = json.load(response)
    cves = {item["cveID"] for item in catalogue["vulnerabilities"]}
    if len(cves) < 1000:
        # The catalogue held 1,400+ entries in 2026; far fewer means a broken download.
        raise SystemExit(f"KEV catalogue has only {len(cves)} entries; refusing to judge with it")
    return cves


def pr_cves(github, pr):
    """Every CVE a pull request names, GHSA ids resolved through GitHub's advisory database."""
    cves, ghsas = ids_in(pr.get("body"))
    for ghsa in sorted(ghsas):
        cve = github.cve_of(ghsa)
        if cve:
            cves.add(cve)
    return cves


def label_kev(github, kev, dry_run=False):
    """Adds `kev` to open Renovate security PRs with a KEV-listed CVE. Returns their numbers."""
    marked = []
    for pr in github.renovate_prs():
        if not is_security_pr(pr) or has_label(pr, KEV_LABEL):
            continue
        hits = sorted(pr_cves(github, pr) & kev)
        if not hits:
            continue
        print(f"#{pr['number']} {pr['title']}: in KEV: {', '.join(hits)}")
        if not dry_run:
            github.add_label(pr["number"], KEV_LABEL)
        marked.append(pr["number"])
    return marked


def poke_renovate(github, dry_run=False):
    """Ticks the dashboard's run-again box. Returns 'ticked', 'still-ticked' or 'no-dashboard'."""
    issue = github.dashboard()
    if issue is None:
        print("::warning::no Renovate Dependency Dashboard in this repository; is Renovate on?")
        return "no-dashboard"
    body = tick(issue.get("body"))
    if body is None:
        print(
            "::warning::the dashboard's run-again box is still ticked from the last pass: "
            "Renovate has not run on this repository for an hour or more"
        )
        return "still-ticked"
    if not dry_run:
        github.set_body(issue["number"], body)
    print(f"ticked the run-again box in #{issue['number']}")
    return "ticked"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-poke", action="store_true", help="label only, leave the dashboard")
    parser.add_argument("--dry-run", action="store_true", help="change nothing, print what it would")
    args = parser.parse_args(argv)

    github = GitHub(
        os.environ["GITHUB_TOKEN"],
        os.environ["GITHUB_REPOSITORY"],
        os.environ.get("GITHUB_API_URL", "https://api.github.com"),
    )
    kev = load_kev(os.environ.get("KEV_URL", KEV_URL))
    label_kev(github, kev, args.dry_run)
    if not args.no_poke:
        poke_renovate(github, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
