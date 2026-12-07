"""Tests for renovate_security.py. The action runs them before every pass:
python3 -m unittest discover -s security-pass"""

import unittest

import renovate_security as rs

# The shape of a Renovate vulnerability pull request body (Renovate 4x, GitHub and OSV alerts).
BODY = """This PR contains the following updates:

| Package | Change |
|---|---|
| [starlette](https://github.com/encode/starlette) | `==0.46.1` -> `==0.47.2` |

### GitHub Vulnerability Alerts

#### [CVE-2026-48710](https://nvd.nist.gov/vuln/detail/CVE-2026-48710)

Starlette multipart parsing ...

#### [GHSA-2c2j-9gv5-cj73](https://github.com/advisories/GHSA-2c2j-9gv5-cj73)

Another advisory without a CVE in the body.
"""

DASHBOARD = """This issue lists Renovate updates and detected dependencies.

---

- [ ] <!-- manual job -->Check this box to trigger a request for Renovate to run again on this repository
"""


def pr(number, title, labels=(), body=BODY, user=rs.RENOVATE):
    return {
        "number": number,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "body": body,
        "user": {"login": user},
    }


class FakeGitHub:
    def __init__(self, prs, issues=(), advisories=None):
        self.prs = prs
        self.issues = list(issues)
        self.advisories = advisories or {}
        self.labelled = []
        self.bodies = {}

    def renovate_prs(self):
        return [p for p in self.prs if p["user"]["login"] == rs.RENOVATE]

    def dashboard(self):
        return self.issues[0] if self.issues else None

    def cve_of(self, ghsa):
        return self.advisories.get(ghsa)

    def add_label(self, number, name):
        self.labelled.append((number, name))

    def set_body(self, number, body):
        self.bodies[number] = body


class Parsing(unittest.TestCase):
    def test_ids(self):
        cves, ghsas = rs.ids_in(BODY)
        self.assertEqual(cves, {"CVE-2026-48710"})
        self.assertEqual(ghsas, {"GHSA-2c2j-9gv5-cj73"})

    def test_ids_empty_body(self):
        self.assertEqual(rs.ids_in(None), (set(), set()))

    def test_security_by_label_or_title(self):
        self.assertTrue(rs.is_security_pr(pr(1, "Update starlette", ["security"])))
        self.assertTrue(rs.is_security_pr(pr(1, "Update dependency starlette to v0.47.2 [SECURITY]")))
        self.assertFalse(rs.is_security_pr(pr(1, "Update dependency starlette to v0.47.2")))

    def test_tick(self):
        ticked = rs.tick(DASHBOARD)
        self.assertIn(rs.BOX_TICKED, ticked)
        self.assertNotIn(rs.BOX_OPEN, ticked)
        self.assertIsNone(rs.tick(ticked))


class Labelling(unittest.TestCase):
    def test_marks_kev_pr_only(self):
        github = FakeGitHub([
            pr(1, "Update starlette [SECURITY]", ["security"]),
            pr(2, "Update lodash [SECURITY]", ["security"], body="#### [CVE-2020-0001](x)"),
            pr(3, "Update starlette", body=BODY),  # not a security PR
            pr(4, "Update starlette [SECURITY]", ["security"], user="someone"),  # not Renovate
        ])
        self.assertEqual(rs.label_kev(github, {"CVE-2026-48710"}), [1])
        self.assertEqual(github.labelled, [(1, "kev")])

    def test_skips_pr_already_marked(self):
        github = FakeGitHub([pr(1, "x [SECURITY]", ["security", "kev"])])
        self.assertEqual(rs.label_kev(github, {"CVE-2026-48710"}), [])

    def test_resolves_ghsa_to_cve(self):
        body = "#### [GHSA-2c2j-9gv5-cj73](https://github.com/advisories/GHSA-2c2j-9gv5-cj73)"
        github = FakeGitHub(
            [pr(5, "x [SECURITY]", ["security"], body=body)],
            advisories={"GHSA-2c2j-9gv5-cj73": "CVE-2025-9999"},
        )
        self.assertEqual(rs.label_kev(github, {"CVE-2025-9999"}), [5])

    def test_dry_run_changes_nothing(self):
        github = FakeGitHub([pr(1, "x [SECURITY]", ["security"])])
        self.assertEqual(rs.label_kev(github, {"CVE-2026-48710"}, dry_run=True), [1])
        self.assertEqual(github.labelled, [])


class Poking(unittest.TestCase):
    def test_ticks_open_box(self):
        github = FakeGitHub([], issues=[{"number": 9, "body": DASHBOARD}])
        self.assertEqual(rs.poke_renovate(github), "ticked")
        self.assertIn(rs.BOX_TICKED, github.bodies[9])

    def test_still_ticked_warns(self):
        github = FakeGitHub([], issues=[{"number": 9, "body": rs.tick(DASHBOARD)}])
        self.assertEqual(rs.poke_renovate(github), "still-ticked")
        self.assertEqual(github.bodies, {})

    def test_no_dashboard(self):
        self.assertEqual(rs.poke_renovate(FakeGitHub([])), "no-dashboard")


if __name__ == "__main__":
    unittest.main()
