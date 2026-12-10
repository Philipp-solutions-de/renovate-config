#!/usr/bin/env python3
"""Merges an approved Renovate security pull request once its checks are green.

The gate, for each open pull request by renovate[bot] labelled `security`:

1. An approver (APPROVERS, GitHub logins) approved the pull request's current head commit
   after that commit became the head, and no approver's latest review asks for changes.
   GitHub rewrites a review's commit_id to the new head when the branch is force-pushed
   (a Renovate rebase does that), so commit_id alone does not prove what was judged: the
   approval must also be newer than the last force-push and the head's committer date.
2. At least one check ran on that commit, and every check and status finished green
   (success, neutral or skipped). A check still running means: try again next time.
   A repository without any check never merges this way.

Then it squash-merges, pinned to the approved commit, and starts what a push would have
started: a merge made with GITHUB_TOKEN triggers no workflow by itself. DISPATCH names the
workflow files to run on the default branch. RELEASE=patch also tags the next patch version
(vX.Y.Z+1) on the merge commit and runs RELEASE_DISPATCH at that tag, for a repository whose
machines run release tags.

Standard library only; README.md describes the setup.
"""

import json
import os
import re
import sys
from datetime import datetime
import urllib.error
import urllib.request

RENOVATE = "renovate[bot]"
SECURITY_LABEL = "security"
GREEN = {"success", "neutral", "skipped"}
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def split(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def when(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def approved(reviews, head_sha, approvers, head_since=None):
    """True when an approver approved head_sha after head_since and no approver's latest
    review blocks. head_since is when head_sha became the head (ISO 8601); an approval
    submitted at or before it was given on an earlier commit, whatever its commit_id says."""
    latest = {}
    for review in reviews:  # GitHub returns them oldest first
        login = review["user"]["login"]
        if login in approvers and review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[login] = review
    if any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()):
        return False
    return any(
        r["state"] == "APPROVED"
        and r["commit_id"] == head_sha
        and (head_since is None or when(r["submitted_at"]) > when(head_since))
        for r in latest.values()
    )


def checks_state(check_runs, statuses, ignore):
    """'green', 'pending', 'red' or 'none' for the checks on one commit."""
    runs = [run for run in check_runs if run["name"] not in ignore]
    if not runs and not statuses:
        return "none"
    if any(run["status"] != "completed" for run in runs):
        return "pending"
    if any(status["state"] == "pending" for status in statuses):
        return "pending"
    if any(run["conclusion"] not in GREEN for run in runs):
        return "red"
    if any(status["state"] != "success" for status in statuses):
        return "red"
    return "green"


def next_patch(tags):
    """The next patch tag after the highest vX.Y.Z, or None when there is none."""
    versions = sorted(tuple(int(part) for part in m.groups()) for m in map(TAG_RE.match, tags) if m)
    if not versions:
        return None
    major, minor, patch = versions[-1]
    return f"v{major}.{minor}.{patch + 1}"


class GitHub:
    def __init__(self, token, repository, api="https://api.github.com"):
        self.token = token
        self.repository = repository
        self.api = api.rstrip("/")

    def call(self, method, path, data=None):
        url = f"{self.api}{path}"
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

    def repo(self, path=""):
        return f"/repos/{self.repository}{path}"

    def security_prs(self):
        prs = self.call("GET", self.repo("/pulls?state=open&per_page=100")) or []
        return [
            pr for pr in prs
            if pr["user"]["login"] == RENOVATE
            and SECURITY_LABEL in {label["name"] for label in pr["labels"]}
        ]

    def reviews(self, number):
        return self.call("GET", self.repo(f"/pulls/{number}/reviews?per_page=100")) or []

    def head_since(self, number, sha):
        """When sha became the head: the later of the last force-push and its committer date."""
        stamps = [self.call("GET", self.repo(f"/commits/{sha}"))["commit"]["committer"]["date"]]
        page = 1
        while True:
            batch = self.call("GET", self.repo(f"/issues/{number}/timeline?per_page=100&page={page}")) or []
            stamps += [e["created_at"] for e in batch if e.get("event") == "head_ref_force_pushed"]
            if len(batch) < 100:
                return max(stamps, key=when)
            page += 1

    def check_runs(self, sha):
        return (self.call("GET", self.repo(f"/commits/{sha}/check-runs?per_page=100")) or {}).get(
            "check_runs", []
        )

    def statuses(self, sha):
        return (self.call("GET", self.repo(f"/commits/{sha}/status")) or {}).get("statuses", [])

    def merge(self, number, sha, title):
        result = self.call(
            "PUT",
            self.repo(f"/pulls/{number}/merge"),
            {"merge_method": "squash", "sha": sha, "commit_title": f"{title} (#{number})"},
        )
        return result["sha"]

    def default_branch(self):
        return self.call("GET", self.repo())["default_branch"]

    def dispatch(self, workflow, ref):
        self.call("POST", self.repo(f"/actions/workflows/{workflow}/dispatches"), {"ref": ref})

    def tags(self):
        # Every page: GitHub does not sort tags by version, so the highest can sit on any page.
        names, page = [], 1
        while True:
            batch = self.call("GET", self.repo(f"/tags?per_page=100&page={page}")) or []
            names += [tag["name"] for tag in batch]
            if len(batch) < 100:
                return names
            page += 1

    def tag(self, name, sha):
        self.call("POST", self.repo("/git/refs"), {"ref": f"refs/tags/{name}", "sha": sha})

    def comment(self, number, text):
        self.call("POST", self.repo(f"/issues/{number}/comments"), {"body": text})


def run(github, approvers, ignore, dispatch, release, release_dispatch, dry_run=False):
    """One pass over the open security pull requests. Returns the numbers it merged."""
    merged = []
    for pr in github.security_prs():
        number, head = pr["number"], pr["head"]["sha"]
        if not approved(github.reviews(number), head, approvers, github.head_since(number, head)):
            print(f"#{number}: waits for an approval of {head[:7]} by {', '.join(approvers)}")
            continue
        state = checks_state(github.check_runs(head), github.statuses(head), ignore)
        if state == "none":
            print(f"::warning::#{number}: approved, but no check ran on {head[:7]}; not merging. "
                  "A branch older than the repository's CI workflow gets no CI run: tick the "
                  "rebase box in the pull request, then approve the new commit.")
            continue
        if state != "green":
            level = "::warning::" if state == "red" else ""
            print(f"{level}#{number}: approved, checks {state}; not merging")
            continue
        if dry_run:
            print(f"#{number}: would merge {head[:7]}")
            merged.append(number)
            continue
        sha = github.merge(number, head, pr["title"])
        done = [f"Merged {head[:7]} as {sha[:7]}: approved, checks green."]
        branch = github.default_branch()
        for workflow in dispatch:
            github.dispatch(workflow, branch)
            done.append(f"Started `{workflow}` on `{branch}`.")
        if release == "patch":
            tag = next_patch(github.tags())
            if tag is None:
                done.append("No vX.Y.Z tag to follow, so no release; a person tags this one.")
                print(f"::warning::#{number}: no vX.Y.Z tag in the repository; not releasing")
            else:
                github.tag(tag, sha)
                done.append(f"Tagged `{tag}`.")
                if release_dispatch:
                    github.dispatch(release_dispatch, tag)
                    done.append(f"Started `{release_dispatch}` at `{tag}`.")
        github.comment(number, "\n".join(done))
        print(f"#{number}: " + " ".join(done))
        merged.append(number)
    return merged


def main():
    env = os.environ
    github = GitHub(env["GITHUB_TOKEN"], env["GITHUB_REPOSITORY"],
                    env.get("GITHUB_API_URL", "https://api.github.com"))
    approvers = split(env.get("APPROVERS"))
    if not approvers:
        raise SystemExit("APPROVERS is empty: name the GitHub logins whose approval counts")
    release = env.get("RELEASE", "")
    if release not in ("", "patch"):
        raise SystemExit(f"RELEASE must be empty or 'patch', not {release!r}")
    run(
        github,
        approvers=approvers,
        ignore=set(split(env.get("IGNORE_CHECKS"))),
        dispatch=split(env.get("DISPATCH")),
        release=release,
        release_dispatch=env.get("RELEASE_DISPATCH", ""),
        dry_run=env.get("DRY_RUN") == "true",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
