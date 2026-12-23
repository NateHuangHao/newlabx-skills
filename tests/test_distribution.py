"""Simulate GitHub events and credentials with no network or repository writes."""
import base64
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import artifacts as art
from scripts import continuation, release
from scripts import provenance as source
from tests.test_multi_artifacts import NOTES, TOOLS, contents, document, manifest


class TrustedSourceTests(unittest.TestCase):
    def setUp(self):
        owner = {"login": "NateHuangHao", "id": 14009229}
        source_sha = "a" * 40
        main = "b" * 40
        self.tag = NOTES + "-v1.0.0"
        self.files = {"SKILL.md": document()}
        self.env = {"GITHUB_REPOSITORY": art.REPOSITORY, "GITHUB_REPOSITORY_ID": art.REPOSITORY_ID,
                        "TRUSTED_REPOSITORY_ID": art.REPOSITORY_ID, "TRUSTED_SKILLHUB_PUBLISHER": art.PUBLISHER,
                        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": main, "GITHUB_REF_PROTECTED": "true",
                        "GITHUB_ACTOR": owner["login"], "GITHUB_ACTOR_ID": str(owner["id"]),
                        "GITHUB_TRIGGERING_ACTOR": owner["login"], "RELEASE_ACTORS": owner["login"],
                        "GITHUB_EVENT_NAME": "workflow_run", "OPERATION": "publish"}
        self.original = {"id": 14, "event": "push", "status": "completed", "conclusion": "success",
                             "path": source.TAG_WORKFLOW, "workflow_id": 49, "head_sha": source_sha, "run_attempt": 1,
                             "head_repository": {"id": int(art.REPOSITORY_ID)}, "actor": owner.copy(),
                             "triggering_actor": owner.copy(), "display_title": f"Skill tag refs/tags/{self.tag}"}
        self.event = {"action": "completed", "workflow_run": copy.deepcopy(self.original)}
        self.routes = {
            "": {"full_name": art.REPOSITORY, "id": int(art.REPOSITORY_ID), "private": False,
                     "fork": False, "owner": owner, "default_branch": "main"},
            "/branches/main": {"protected": True}, "/branches/release-index": {"protected": True},
            "/actions/runs/14": self.original, "/actions/workflows/tag.yml": {"id": 49},
            "/actions/runs/14/jobs": {"jobs": [{"name": "validate-tag", "conclusion": "success"}]},
            "/collaborators/NateHuangHao/permission": {"permission": "admin", "user": owner},
            "/git/ref/tags/" + self.tag: {"ref": "refs/tags/" + self.tag,
                                           "object": {"type": "commit", "sha": source_sha}},
            f"/commits/{source_sha}/pulls?per_page=100": [
                {"merged_at": "merged", "merge_commit_sha": source_sha,
                 "base": {"ref": "main", "repo": {"id": int(art.REPOSITORY_ID)}}}],
            f"/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={source_sha}&per_page=1":
                {"workflow_runs": [{"id": 267, "head_sha": source_sha, "conclusion": "success"}]},
            "/actions/runs/267/jobs": {"jobs": [{"name": "verify", "conclusion": "success"}]},
        }
        self.api = lambda cfg, route: self.routes[route]

        def git(*cmd):
            if cmd[1] == "show":
                return (art.ROOT / source.TAG_WORKFLOW).read_text(encoding="utf-8").strip()
            return main if cmd[1] == "rev-parse" and cmd[2] == "HEAD" else source_sha
        self.git = git

    def resolve(self):
        with patch.object(art, "files_at", return_value=self.files):
            return source.resolve(self.api, self.git, self.env, self.event)

    def test_solo_release_on_reviewed_main_with_annotated_and_lightweight_tags(self):
        self.assertEqual(self.resolve(), (self.files, art.metadata(self.files), "a" * 40, self.tag))
        ref = self.routes["/git/ref/tags/" + self.tag]
        self.routes["/git/tags/" + "e"*40] = {"object": ref["object"]}
        ref["object"] = {"type": "tag", "sha": "e" * 40}
        self.assertEqual(self.resolve()[3], self.tag)

    def test_missing_protection_wrong_source_or_rerun_never_reads_skill(self):
        for attr, value in (("GITHUB_REF", "refs/tags/main"), ("GITHUB_REF_PROTECTED", "false"),
                            ("GITHUB_ACTOR_ID", "12"), ("GITHUB_TRIGGERING_ACTOR", "luoace"),
                            ("GITHUB_SHA", "e"*40), ("TRUSTED_SKILLHUB_PUBLISHER", "other"),
                            ("TRUSTED_REPOSITORY_ID", "123"), ("RELEASE_ACTORS", "other"),
                            ("GITHUB_EVENT_NAME", "push"), ("OPERATION", "withdraw")):
            with self.subTest(attr=attr), patch.dict(self.env, {attr: value}), self.assertRaises(art.Blocked):
                self.resolve()
        for attr, value in (("event", "pull_request"), ("head_repository", {"id": 1}),
                            ("conclusion", "skipped"), ("path", ".github/workflows/ci.yml"),
                            ("head_sha", "e" * 40), ("display_title", "Skill tag refs/heads/" + self.tag),
                            ("workflow_id", 100), ("run_attempt", 9), ("actor", {"id": 9, "login": "luoace"})):
            with self.subTest(attr=attr), patch.dict(self.original, {attr: value}), self.assertRaises(art.Blocked):
                self.resolve()

    def test_pending_collaborator_becomes_eligible_and_is_revoked(self):
        second = {"login": "luoace", "id": 16623313}
        self.env["RELEASE_ACTORS"] += ",luoace"
        self.original["actor"] = second
        permission = {"user": second, "permission": "read"}
        self.routes["/collaborators/luoace/permission"] = permission
        for current in ("read", "write", "none"):
            permission["permission"] = current
            with self.subTest(role=current):
                if current == "write":
                    self.assertEqual(self.resolve()[-1], self.tag)
                else:
                    with self.assertRaises(art.Blocked):
                        self.resolve()

    def test_skipped_job_wrong_tag_and_unmerged_or_failed_ci_are_blocked(self):
        for route, change in (
                ("/actions/runs/14/jobs", {"jobs": [{"name": "validate-tag", "conclusion": "skipped"}]}),
                ("/actions/runs/267/jobs", {"jobs": [{"name": "verify", "conclusion": "failure"}]}),
                ("/branches/release-index", {"protected": False}), ("/branches/main", {"protected": False}),
                ("/git/ref/tags/" + self.tag, {"object": {"type": "commit", "sha": "c" * 40}})):
            with self.subTest(route=route), patch.dict(self.routes[route], change), self.assertRaises(art.Blocked):
                self.resolve()
        with patch.dict(self.routes, {"/commits/" + "a"*40 + "/pulls?per_page=100": []}), \
                self.assertRaises(art.Blocked):
            self.resolve()
        self.files["SKILL.md"] = document(version="1.0.1")
        with self.assertRaises(art.Blocked):
            self.resolve()

    def test_immediate_tag_waits_for_exact_main_run_then_releases(self):
        old = self.api
        url = next(path for path in self.routes if path.startswith("/actions/workflows/ci.yml/"))
        results = iter([[], [{"conclusion": None}], self.routes[url]["workflow_runs"]])
        self.api = lambda cfg, path: {"workflow_runs": next(results)} if path == url else old(cfg, path)
        with patch.object(source.time, "sleep") as sleep:
            self.assertEqual(self.resolve()[-1], self.tag)
            self.assertEqual(sleep.call_count, 2)

    def test_failed_main_does_not_poll_and_missing_main_has_a_deadline(self):
        url = next(path for path in self.routes if path.startswith("/actions/workflows/ci.yml/"))
        for runs, calls in (([], 30), ([{"head_sha": "a"*40, "conclusion": "failure"}], 0)):
            with patch.dict(self.routes[url], workflow_runs=runs), patch.object(source.time, "sleep") as sleep:
                with self.assertRaises(art.Blocked):
                    self.resolve()
                self.assertEqual(sleep.call_count, calls)
        with patch.dict(self.routes[url], workflow_runs=[]), patch.dict(self.env, EXPECTED_TAG=self.tag), \
                patch.object(source.time, "sleep") as sleep, self.assertRaises(art.Blocked):
            try:
                self.resolve()
            finally:
                sleep.assert_not_called()

    def test_manual_recovery_cannot_replace_a_tag_or_create_a_release(self):
        self.env.update(GITHUB_EVENT_NAME="workflow_dispatch", OPERATION="store")
        self.event = {"inputs": {"source_run": "14", "operation": "store"}}
        self.assertEqual(self.resolve()[-1], self.tag)
        for bad in ("foo", "../14", "14\n"):
            with patch.dict(self.event["inputs"], {"source_run": bad}), self.assertRaises(art.Blocked):
                self.resolve()
        with patch.dict(self.env, OPERATION="publish"), self.assertRaises(art.Blocked):
            self.resolve()
        with patch.dict(self.env, EXPECTED_TAG="other-v1.0.0"), self.assertRaises(art.Blocked):
            self.resolve()


    def test_owner_can_withdraw_merged_tag_without_expired_history(self):
        self.env.update(GITHUB_EVENT_NAME="workflow_dispatch", OPERATION="withdraw")
        self.event = {"inputs": {"source_run": self.tag, "operation": "withdraw"}}
        del self.routes["/actions/runs/14"]
        self.assertEqual(self.resolve()[-1], self.tag)
        with patch.dict(self.env, GITHUB_TRIGGERING_ACTOR="luoace"), self.assertRaises(art.Blocked):
            self.resolve()
        with patch.dict(self.env, OPERATION="store"), self.assertRaises(art.Blocked):
            self.resolve()

    def test_current_tag_workflow_is_required_only_for_fresh_builds(self):
        git = self.git
        self.git = lambda *args: "old tag definition" if args[1] == "show" else git(*args)
        with self.assertRaises(art.Blocked):
            self.resolve()
        self.env.update(GITHUB_EVENT_NAME="workflow_dispatch", OPERATION="reconcile")
        self.event = {"inputs": {"source_run": "14", "operation": "reconcile"}}
        self.assertEqual(self.resolve()[-1], self.tag)

    def test_only_scheduled_review_completion_can_resume_authorized_tag(self):
        self.env.update(OPERATION="resume", DEFERRED_RUN="14", EXPECTED_TAG=self.tag)
        self.event["workflow_run"].update(event="schedule", path=".github/workflows/reconcile.yml",
                                           head_branch="main")
        self.assertEqual(self.resolve()[-1], self.tag)
        with patch.dict(self.original["actor"], login="other"), self.assertRaises(art.Blocked):
            self.resolve()
        for attr, value in (("head_branch", "other"), ("path", "other.yml"), ("event", "push"),
                            ("head_repository", {"id": 5}), ("conclusion", "failure")):
            with patch.dict(self.event["workflow_run"], {attr: value}), self.assertRaises(art.Blocked):
                self.resolve()


class DistributionTests(unittest.TestCase):
    def test_generic_package_once_no_cli_exec(self):
        files = contents()
        cfg = art.metadata(files)
        with tempfile.TemporaryDirectory() as tmp, patch.object(release, "WORK", Path(tmp)/"bundle"), \
                patch.dict(os.environ, GITHUB_RUN_ID="112"), patch.object(release, "run") as run, \
                patch.object(release.marketplace, "preflight", return_value=(None, None)), \
                patch.object(release, "pack", wraps=art.pack) as package:
            run.return_value = "2026-01-01T00:00:00Z"
            release.package(files, cfg, "a"*40)
            package.assert_called_once()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], "git")
            raw, record = art.verify_bundle(release.WORK, files, "a"*40)
            self.assertEqual(record["tag"], TOOLS+"-v1.0.0")
            self.assertEqual(art.unpack(raw, record["files"]), files)

    def test_shared_branch_retry_never_replaces_another_submission(self):
        cfg = art.metadata(contents())
        records = release.Registry(cfg)
        entry = {"type": "file", "sha": "new", "content": base64.b64encode(art.encoded({"n": 2}))}
        with patch.object(release, "github", side_effect=[release.WriteConflict(), None,
                           {"content": {"sha": "new"}}, entry]) as request, patch.object(release.time, "sleep"):
            self.assertEqual(records.write("marketplace.json", {"n": 2}, None), "new")
            self.assertEqual(request.call_count, 4)
            self.assertTrue(all(call.args[1].startswith(f"/contents/{TOOLS}/") for call in request.call_args_list))
        with patch.object(release, "github", side_effect=[release.WriteConflict(), entry]) as request, \
                self.assertRaises(release.WriteConflict):
            records.write("marketplace.json", {"n": 2}, None)
        self.assertEqual(request.call_count, 2)

    def test_registry_rejects_cross_skill_files(self):
        for name in ("../other/update.json", "/update.json", "submissions/../version.json", "other.json"):
            with self.subTest(name=name), self.assertRaises(art.Blocked):
                release.index_path(TOOLS, name)

    def test_scheduled_poll_uses_the_pending_version_and_no_token(self):
        records = Mock()
        records.read.side_effect = [({"pending_version": "1.0.0"}, "a"),
                                    ({"state": "pending_review", "commit": "a"*40}, "b")]
        files = contents()
        cfg = art.metadata(files)
        package = (art.pack(files), manifest(files))
        with patch.dict(os.environ, SKILLHUB_ACCOUNT_ID="42", SKILLHUB_TOKEN="unused"), \
                patch.object(release, "run", return_value="a"*40), \
                patch.object(art, "files_at", return_value=files), \
                patch.object(release, "verified_release", return_value=package) as verified, \
                patch.object(release.marketplace, "submit", return_value=("available", "3")) as submit:
            self.assertEqual(release.reconcile_pending(records, cfg), "available")
            self.assertEqual(verified.call_args.args[-1], TOOLS + "-v1.0.0")
            self.assertEqual(submit.call_args.args[-1], {"SKILLHUB_ACCOUNT_ID": "42"})
            self.assertTrue(submit.call_args.kwargs["reconcile"])

    def test_unrecognized_outcome_is_not_resubmitted(self):
        records = Mock()
        records.read.side_effect = [({"pending_version": "1.0.0"}, "a"), ({"state": "unknown"}, "b")]
        with patch.object(release.marketplace, "submit") as submit, self.assertRaises(art.Blocked):
            release.reconcile_pending(records, art.metadata(contents()))
        submit.assert_not_called()

    def test_schedule_discovers_only_active_reservations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GITHUB_OUTPUT=str(Path(tmp)/"out")), \
                patch.object(source, "trusted_main"), patch.object(release, "run", side_effect=[
                    f"{NOTES}/marketplace.json\n{TOOLS}/marketplace.json\n{TOOLS}/update.json",
                    "{}", '{"pending_version":"1.0.0"}']):
            release.pending()
            self.assertEqual(json.loads((Path(tmp)/"out").read_text().split("=", 1)[1]), [TOOLS])

    def test_tag_and_schedule_have_no_store_secrets(self):
        flows = art.ROOT / ".github/workflows"
        tag = (flows/"tag.yml").read_text(encoding="utf8")
        sync = (flows/"reconcile.yml").read_text(encoding="utf8")
        trust = (flows/"distribute.yml").read_text(encoding="utf8")
        self.assertNotIn("secrets.", tag)
        self.assertNotIn("SKILLHUB_TOKEN", sync)
        self.assertIn("workflow_run:", trust)
        self.assertIn("queue: max", trust)
        self.assertNotIn("secrets: inherit", trust)
        for key in ("IMMUTABILITY_READ_TOKEN", "SKILLHUB_TOKEN", "INDEX_APP_PRIVATE_KEY"):
            self.assertIn(key + ": " + "${{ secrets." + key + " }}", trust)
        for workflow in (tag, sync, trust):
            for line in workflow.splitlines():
                if "uses: actions/" in line:
                    self.assertRegex(line, "uses: actions/[a-z-]+@[0-9a-f]{40}")


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        from tests.test_release import Records
        self.records = Records()
        self.tag = NOTES + "-v1.0.1"
        self.current = manifest({"SKILL.md": document(version="1.0.1")})
        self.binding = {"skill": NOTES, "verified": True, "last_verified_version": "1.0.0"}
        self.records.write("update.json", self.current, None)
        self.records.write("marketplace.json", self.binding, None)
        continuation.record(self.records, self.current, "1.0.0", 14)

    def test_deferred_checks_manifest_and_exact_version(self):
        request = self.records.read("deferred.json")[0]
        self.assertTrue(continuation.eligible(request, self.current, self.binding, None))
        continuation.validate(self.records, self.tag, "14")
        for tag, run in [(self.tag, "15"), (TOOLS + "-v1.0.1", "14")]:
            with self.assertRaises(art.Blocked):
                continuation.validate(self.records, tag, run)
        for change in [{"channel": "withdrawn"}, {"withdrawn": True}, {"version": "1.2.0"},
                       {"commit": "e"*40}, {"sha256": "b"*64}, {"skill": TOOLS}]:
            with self.subTest(change=change):
                self.assertFalse(continuation.eligible(request, dict(self.current, **change), self.binding, None))
        for change in [{"verified": False}, {"pending_version": "1.0.0"}, {"last_verified_version": "0.9.0"}]:
            self.assertFalse(continuation.eligible(request, self.current, dict(self.binding, **change), None))
        self.records.write("submissions/1.0.1.json", {"state": "unknown"}, None)
        with self.assertRaises(art.Blocked):
            continuation.validate(self.records, self.tag, "14")

    def test_discovery_only_resumes_latest_verified_skill(self):
        fake = Mock(side_effect=[f"{NOTES}/deferred.json", json.dumps(self.records.read("deferred.json")[0]),
                                 json.dumps(self.current), json.dumps(self.binding)])
        self.assertEqual(continuation.discover(fake, resume=True),
                         [{"skill": NOTES, "tag": self.tag, "source_run": "14"}])
        marker = f"{NOTES}/deferred.json\n{NOTES}/submissions/1.0.1.json"
        fake = Mock(side_effect=[marker, json.dumps(self.records.read("deferred.json")[0])])
        self.assertEqual(continuation.discover(fake, resume=True), [])

    def test_scheduled_block_freezes_one_skill_without_masking_untrusted_source(self):
        env = {"GITHUB_EVENT_NAME": "schedule", "SYNC_SKILL": NOTES, "SKILLHUB_ACCOUNT_ID": "42"}
        with patch.dict(os.environ, env, clear=True), patch.object(source, "trusted_main", return_value={}) as gate, \
                patch.object(release, "reconcile_pending", side_effect=art.Blocked("private note")) as poll, \
                patch("builtins.print") as log:
            self.assertEqual(release.main("sync"), "blocked")
            self.assertIn("::warning::", log.call_args.args[0])
            self.assertNotIn("private note", log.call_args.args[0])
            gate.side_effect = art.Blocked("Wrong main")
            with self.assertRaisesRegex(art.Blocked, "Wrong main"):
                release.main("sync")
            poll.assert_called_once()

    def test_invalid_pending_record_does_not_hide_other_pages(self):
        paths = [f"item-{i}/marketplace.json" for i in range(257)]
        paths.append("bad-record/marketplace.json")
        def git(*cmd):
            if cmd[1] == "ls-tree":
                return "\n".join(paths)
            return "{" if "bad-record" in cmd[2] else '{"pending_version":"1.0.0"}'
        with patch.dict(os.environ, GITHUB_RUN_NUMBER="1"):
            first = continuation.discover(git)
        with patch.dict(os.environ, GITHUB_RUN_NUMBER="2"):
            second = continuation.discover(git)
        self.assertEqual(len(first), 256)
        self.assertEqual(len(set(first + second)), 257)
