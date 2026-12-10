"""Tests for renovate_merge.py. The action runs them before every pass:
python3 -m unittest discover -s merge-pass"""

import contextlib
import io
import unittest

import renovate_merge as rm

HEAD = "a" * 40
OLD = "b" * 40
APPROVERS = ["agent-bot", "maintainer"]


BEFORE = "2026-12-07T18:50:49Z"  # an approval given before the head moved
PUSHED = "2026-12-10T11:45:42Z"  # the force-push that made HEAD the head
AFTER = "2026-12-10T12:00:00Z"


def review(login, state, sha=HEAD, at=AFTER):
    return {"user": {"login": login}, "state": state, "commit_id": sha, "submitted_at": at}


def run_(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion}


class Approval(unittest.TestCase):
    def test_approver_on_head(self):
        self.assertTrue(rm.approved([review("agent-bot", "APPROVED")], HEAD, APPROVERS))

    def test_approval_of_an_older_commit_does_not_count(self):
        self.assertFalse(rm.approved([review("agent-bot", "APPROVED", OLD)], HEAD, APPROVERS))

    def test_approval_older_than_the_head_does_not_count(self):
        # GitHub moved this review's commit_id onto the rebased head; its time gives it away.
        self.assertFalse(rm.approved([review("agent-bot", "APPROVED", at=BEFORE)], HEAD, APPROVERS, PUSHED))

    def test_approval_newer_than_the_head_counts(self):
        self.assertTrue(rm.approved([review("agent-bot", "APPROVED")], HEAD, APPROVERS, PUSHED))

    def test_stranger_does_not_count(self):
        self.assertFalse(rm.approved([review("someone", "APPROVED")], HEAD, APPROVERS))

    def test_changes_requested_blocks(self):
        reviews = [review("maintainer", "APPROVED"), review("agent-bot", "CHANGES_REQUESTED")]
        self.assertFalse(rm.approved(reviews, HEAD, APPROVERS))

    def test_later_approval_lifts_own_hold(self):
        reviews = [review("agent-bot", "CHANGES_REQUESTED"), review("agent-bot", "APPROVED")]
        self.assertTrue(rm.approved(reviews, HEAD, APPROVERS))

    def test_comment_does_not_change_state(self):
        reviews = [review("agent-bot", "APPROVED"), review("agent-bot", "COMMENTED")]
        self.assertTrue(rm.approved(reviews, HEAD, APPROVERS))

    def test_dismissed_approval_does_not_count(self):
        reviews = [review("agent-bot", "APPROVED"), review("agent-bot", "DISMISSED")]
        self.assertFalse(rm.approved(reviews, HEAD, APPROVERS))


class Checks(unittest.TestCase):
    def test_green(self):
        self.assertEqual(rm.checks_state([run_("build"), run_("lint", conclusion="skipped")], [], set()), "green")

    def test_none_is_not_green(self):
        self.assertEqual(rm.checks_state([], [], set()), "none")
        self.assertEqual(rm.checks_state([run_("merge")], [], {"merge"}), "none")

    def test_pending(self):
        self.assertEqual(rm.checks_state([run_("build", "in_progress", None)], [], set()), "pending")
        self.assertEqual(rm.checks_state([run_("build")], [{"state": "pending"}], set()), "pending")

    def test_red(self):
        self.assertEqual(rm.checks_state([run_("build", conclusion="failure")], [], set()), "red")
        self.assertEqual(rm.checks_state([run_("build")], [{"state": "failure"}], set()), "red")

    def test_own_job_ignored(self):
        runs = [run_("build"), run_("merge", "in_progress", None)]
        self.assertEqual(rm.checks_state(runs, [], {"merge"}), "green")


class Tags(unittest.TestCase):
    def test_next_patch(self):
        self.assertEqual(rm.next_patch(["v0.6.9", "v0.6.68", "v0.5.99", "latest", "v1.0.0-rc1"]), "v0.6.69")

    def test_no_tag(self):
        self.assertIsNone(rm.next_patch(["latest", "main"]))


class TagPages(unittest.TestCase):
    def test_reads_every_page(self):
        pages = {1: [{"name": f"v0.1.{i}"} for i in range(100)], 2: [{"name": "v0.2.0"}]}
        github = rm.GitHub("token", "owner/repo")
        github.call = lambda method, path, data=None: pages.get(int(path.rsplit("=", 1)[1]), [])
        names = github.tags()
        self.assertEqual(len(names), 101)
        self.assertEqual(rm.next_patch(names), "v0.2.1")


class HeadSince(unittest.TestCase):
    def github(self, committed, events):
        github = rm.GitHub("token", "org/repo")

        def call(method, path, data=None):
            if "/timeline" in path:
                return events if path.endswith("page=1") else []
            return {"commit": {"committer": {"date": committed}}}

        github.call = call
        return github

    def test_force_push_after_the_commit(self):
        # A rebase keeps the commit's date close to the push, but the push is what counts.
        events = [{"event": "reviewed"}, {"event": "head_ref_force_pushed", "created_at": PUSHED}]
        self.assertEqual(self.github("2026-12-10T11:45:39Z", events).head_since(1, HEAD), PUSHED)

    def test_plain_push_uses_the_commit_date(self):
        events = [{"event": "head_ref_force_pushed", "created_at": BEFORE}]
        self.assertEqual(self.github(AFTER, events).head_since(1, HEAD), AFTER)


class FakeGitHub:
    def __init__(self, prs, reviews, runs, statuses=(), tags=(), since=PUSHED):
        self.prs, self._reviews, self._runs, self._since = prs, reviews, runs, since
        self._statuses, self._tags = list(statuses), list(tags)
        self.merged, self.dispatched, self.tagged, self.comments = [], [], [], []

    def security_prs(self):
        return self.prs

    def reviews(self, number):
        return self._reviews.get(number, [])

    def head_since(self, number, sha):
        return self._since

    def check_runs(self, sha):
        return self._runs

    def statuses(self, sha):
        return self._statuses

    def merge(self, number, sha, title):
        self.merged.append((number, sha))
        return "c" * 40

    def default_branch(self):
        return "main"

    def dispatch(self, workflow, ref):
        self.dispatched.append((workflow, ref))

    def tags(self):
        return self._tags

    def tag(self, name, sha):
        self.tagged.append((name, sha))

    def comment(self, number, text):
        self.comments.append((number, text))


def pr(number):
    return {"number": number, "title": "Update dependency starlette [SECURITY]", "head": {"sha": HEAD}}


class Pass(unittest.TestCase):
    def test_merges_and_dispatches(self):
        gh = FakeGitHub([pr(1)], {1: [review("agent-bot", "APPROVED")]}, [run_("build")])
        self.assertEqual(rm.run(gh, APPROVERS, set(), ["build.yml"], "", ""), [1])
        self.assertEqual(gh.merged, [(1, HEAD)])
        self.assertEqual(gh.dispatched, [("build.yml", "main")])
        self.assertEqual(gh.tagged, [])

    def test_release_tags_and_builds_the_tag(self):
        gh = FakeGitHub([pr(1)], {1: [review("maintainer", "APPROVED")]}, [run_("build")], tags=["v0.2.34"])
        rm.run(gh, APPROVERS, set(), [], "patch", "ci.yml")
        self.assertEqual(gh.tagged, [("v0.2.35", "c" * 40)])
        self.assertEqual(gh.dispatched, [("ci.yml", "v0.2.35")])

    def test_unapproved_waits(self):
        gh = FakeGitHub([pr(1)], {}, [run_("build")])
        self.assertEqual(rm.run(gh, APPROVERS, set(), ["build.yml"], "", ""), [])
        self.assertEqual(gh.merged, [])

    def test_red_checks_do_not_merge(self):
        gh = FakeGitHub([pr(1)], {1: [review("agent-bot", "APPROVED")]}, [run_("test", conclusion="failure")])
        self.assertEqual(rm.run(gh, APPROVERS, set(), [], "", ""), [])

    def test_no_checks_do_not_merge(self):
        gh = FakeGitHub([pr(1)], {1: [review("agent-bot", "APPROVED")]}, [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(rm.run(gh, APPROVERS, set(), [], "", ""), [])
        self.assertIn("no check ran", out.getvalue())
        self.assertIn("rebase box", out.getvalue())

    def test_rebased_head_waits_for_a_new_approval(self):
        # chiemexp-backend #7: approved on Monday, rebased by Renovate on Thursday.
        gh = FakeGitHub([pr(1)], {1: [review("agent-bot", "APPROVED", at=BEFORE)]}, [run_("build")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(rm.run(gh, APPROVERS, set(), [], "", "", dry_run=True), [])
        self.assertIn(f"#1: waits for an approval of {HEAD[:7]}", out.getvalue())
        self.assertEqual(gh.merged, [])

    def test_dry_run_changes_nothing(self):
        gh = FakeGitHub([pr(1)], {1: [review("agent-bot", "APPROVED")]}, [run_("build")])
        self.assertEqual(rm.run(gh, APPROVERS, set(), ["build.yml"], "", "", dry_run=True), [1])
        self.assertEqual((gh.merged, gh.dispatched, gh.comments), ([], [], []))


if __name__ == "__main__":
    unittest.main()
