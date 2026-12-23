"""Offline release tests. These never consult or publish to a real registry."""
import base64
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import artifacts as art
from scripts import marketplace as hub
from scripts import release


def fixture():
    files = art.skill_files()
    cfg = json.loads(files["config.json"])
    cfg.update(repository="fixture-org/fixture-team", repository_id="99", publisher="sample",
               skill_id="", update_url="https://raw.githubusercontent.com/"
               "fixture-org/fixture-team/release-index/newlabx-static-hosting/update.json")
    files["config.json"] = art.encoded(cfg)
    return files


class Records:
    def __init__(self):
        self.values = {}
        self.writes = []

    def read(self, name):
        return self.values.get(name, (None, None))

    def write(self, name, value, expected):
        if expected != self.read(name)[1]:
            raise art.Blocked("conflict")
        self.writes.append(name)
        digest = art.sha(art.encoded(value))
        self.values[name] = value, digest
        return digest


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = fixture()
        cls.cfg = art.metadata(cls.files)
        cls.commit = "1" * 40
        cls.raw = art.pack(cls.files)
        cls.m = art.build_manifest(cls.files, cls.raw, cls.commit, "2026-12-23T10:00:00+00:00",
                                   "sample", "https://example.invalid/run")
        cls.name = cls.m["zip_url"].rsplit("/", 1)[1]

    def setUp(self):
        self.records = Records()
        self.env = {"GITHUB_ACTOR": "one", "GITHUB_TRIGGERING_ACTOR": "two", "RELEASE_ACTORS": "one,two",
                        "GITHUB_SHA": self.commit, "GITHUB_REF_PROTECTED": "true", "GITHUB_REF_NAME": self.m["tag"],
                        "GITHUB_REF": "refs/tags/" + self.m["tag"], "GITHUB_REPOSITORY": self.m["repository"],
                        "GITHUB_REPOSITORY_ID": "99", "TRUSTED_REPOSITORY_ID": "99",
                        "TRUSTED_SKILLHUB_REF": "@sample/" + self.m["slug"],
                        "SKILLHUB_ACCOUNT_ID": "10", "SKILLHUB_ITEM_ID": "NEW", "SKILLHUB_TOKEN": "skh_fixture"}

    def test_protected_actors_and_explicit_identity(self):
        owners = "* @fixture-org/test"
        art.authorize(self.cfg, self.env, owners)
        for field in ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "GITHUB_REF", "GITHUB_SHA",
                      "GITHUB_REF_PROTECTED", "TRUSTED_REPOSITORY_ID", "TRUSTED_SKILLHUB_REF"):
            with self.subTest(field=field), self.assertRaises(art.Blocked):
                art.authorize(self.cfg, dict(self.env, **{field: "untrusted"}), owners)
        for field in ("repository", "publisher", "repository_id", "update_url"):
            with self.subTest(field=field), self.assertRaises(art.Blocked):
                art.authorize(dict(self.cfg, **{field: ""}), self.env, owners)
        for item in ({"publisher": "user_3488f6a4"}, {"slug": art.SKILL}):
            with self.assertRaises(art.Blocked):
                art.check_identity(dict(self.cfg, **item))

    def test_independent_codeowners_are_required_for_every_rule(self):
        owners = "* @fixture-org @second\n/scripts/ @second @fixture-org"
        art.authorize(self.cfg, self.env, owners)
        for invalid in (
            "* @fixture-org",
            "* @fixture-org @FIXTURE-ORG",
            "* @fixture-org # @second",
            "* @other @second",
            "* @fixture-org @second\n/scripts/ @fixture-org",
            "/scripts/ @fixture-org @second",
        ):
            with self.subTest(codeowners=invalid), self.assertRaisesRegex(art.Blocked, "CODEOWNERS"):
                art.authorize(self.cfg, self.env, invalid)

    def test_unexpected_errors_do_not_log_sensitive_details(self):
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            release._report_failure(TimeoutError, TimeoutError("secret"), None)
        self.assertIn("TimeoutError", stderr.getvalue())
        self.assertNotIn("secret", stderr.getvalue())

    def test_tag_must_be_merged(self):
        def run(*cmd):
            if cmd[1] == "merge-base":
                raise art.Blocked("unmerged")
            return self.commit
        with patch.dict(os.environ, self.env), patch.object(release, "authorize"), \
                patch.object(release, "skill_files", return_value=self.files), \
                patch.object(release, "run", side_effect=run), \
                patch.object(release, "github", return_value={"id": 99, "full_name": self.cfg["repository"],
                    "private": False, "fork": False, "default_branch": "main"}), \
                self.assertRaisesRegex(art.Blocked, "unmerged"):
            release.guard()

    def test_gha_references_are_pinned_and_credentials_scoped(self):
        flows = art.ROOT / ".github/workflows"
        ci = (flows / "ci.yml").read_text()
        dist = (flows / "release.yml").read_text()
        self.assertNotIn("secrets.", ci)
        self.assertNotIn("pull_request_target", ci + dist)
        self.assertNotIn("secrets.", dist.split("  github:\n")[0])
        self.assertNotIn("secrets.SKILLHUB_TOKEN", dist.split("  marketplace:\n")[0])
        self.assertEqual(dist.count("secrets.IMMUTABILITY_READ_TOKEN"), 1)
        self.assertIn("immutable-releases", dist)
        self.assertEqual(dist.count("secrets.SKILLHUB_TOKEN"), 1)
        self.assertIn("environment: skillhub-release", dist)
        self.assertIn("github.ref_protected", dist)
        for line in (ci + dist).splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"uses: actions/[a-z-]+@[0-9a-f]{40}\b")

    def test_semver_metadata_and_publisher(self):
        for invalid in ("v1.1.0", "01.1.0", "1.2", "1.2.3-rc1", "1.2.0+dev"):
            with self.assertRaises(art.Blocked):
                art.version_number(invalid)
        for item in ("SKILL.md", "scripts/hosting_cli.py"):
            f = self.files.copy()
            f[item] = f[item].replace(self.cfg["version"].encode(), b"2.0.0")
            with self.assertRaises(art.Blocked):
                art.metadata(f)

    def test_private_and_unexpected_content_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in self.files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(data)
            (root / ".env").write_text("fixture")
            with self.assertRaises(art.Blocked):
                art.skill_files(root)
            (root / ".env").unlink()
            (root / "SKILL.md").write_bytes(b"skh_" + b"x" * 20)
            with self.assertRaises(art.Blocked):
                art.skill_files(root)

    def test_determinism_layout_digest_and_unpack(self):
        self.assertEqual(self.raw, art.pack(dict(reversed(self.files.items()))))
        self.assertEqual(set(self.files), art.PINNED)
        self.assertEqual(art.unpack(self.raw, self.m["files"]), self.files)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(art.Blocked):
                art.unpack(art.pack(dict(self.files, **{"../other": b"bad"})),
                           self.m["files"], Path(tmp) / "output")
            self.assertFalse((Path(tmp) / "other").exists())
        changed = dict(self.files, **{"SKILL.md": b"tampered"})
        with self.assertRaises(art.Blocked):
            art.unpack(art.pack(changed), self.m["files"])

    def bundle(self, p):
        (p / self.name).write_bytes(self.raw)
        (p / "release.json").write_bytes(art.encoded(self.m))
        (p / "SHA256SUMS").write_bytes(art.sums(self.name, self.m))

    def test_metadata_and_archive_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.bundle(root)
            self.assertEqual(art.verify_bundle(root, self.files, self.commit), (self.raw, self.m))
            with self.assertRaises(art.Blocked):
                art.verify_bundle(root, self.files, "9" * 40)
            for name in ("SHA256SUMS", "release.json", self.name):
                self.bundle(root)
                with (root / name).open("ab") as target:
                    target.write(b" ")
                with self.assertRaises(art.Blocked):
                    art.verify_bundle(root, self.files, self.commit)

    def test_invalid_github_release_cannot_reach_store(self):
        assets = {self.name: self.raw, "release.json": art.encoded(self.m), "SHA256SUMS": art.sums(self.name, self.m)}
        valid = {"tag_name": self.m["tag"], "immutable": True, "draft": False, "prerelease": False,
                     "assets": [{"name": n, "state": "uploaded", "digest": "sha256:" + art.sha(data), "size": len(data)}
                             for n, data in assets.items()]}
        with patch.object(release, "run") as call:
            for field in ({"immutable": False}, {"prerelease": True}, {"draft": True},
                          {"tag_name": "other"}, {"assets": []}):
                with patch.object(release, "github", return_value=dict(valid, **field)), \
                        self.assertRaises(art.Blocked):
                    release.verified_release(self.files, self.cfg, self.commit, self.m["tag"])
            call.assert_not_called()
        def fail(*cmd):
            if cmd[2] == "download":
                self.bundle(Path(cmd[-1]))
            else:
                self.assertEqual(cmd[2], "verify-asset")
                raise art.Blocked("unverified")
        with patch.object(release, "github", return_value=valid), \
                patch.object(release, "run", side_effect=fail), self.assertRaisesRegex(art.Blocked, "unverified"):
            release.verified_release(self.files, self.cfg, self.commit, self.m["tag"])
        valid["assets"][0]["size"] += 1
        with patch.object(release, "github", return_value=valid), \
                patch.object(release, "run", side_effect=fail), self.assertRaisesRegex(art.Blocked, "metadata"):
            release.verified_release(self.files, self.cfg, self.commit, self.m["tag"])

    def test_existing_draft_reuses_verified_assets_and_never_overwrites(self):
        draft = {"tag_name": self.m["tag"], "draft": True, "prerelease": False, "target_commitish": self.commit,
                     "assets": [{"name": a} for a in (self.name, "release.json")]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(release, "WORK", Path(tmp)):
            self.bundle(Path(tmp))
            for corruption in (False, True):
                def simulate(*cmd, corruption=corruption):
                    if cmd[1] == "api":
                        return "17"
                    if cmd[2] == "download":
                        self.bundle(Path(cmd[-1]))
                        if corruption:
                            (Path(cmd[-1]) / self.name).write_bytes(b"bad")
                    return ""
                with patch.object(release, "github", side_effect=[None, draft]), \
                        patch.object(release, "run", side_effect=simulate) as command:
                    if corruption:
                        with self.assertRaises(art.Blocked):
                            release.create(self.files, self.cfg, self.commit, self.m["tag"])
                    else:
                        release.create(self.files, self.cfg, self.commit, self.m["tag"])
                    calls = [args.args for args in command.call_args_list]
                    self.assertEqual([c[4].name for c in calls if c[2] == "upload"], ["SHA256SUMS"])
                    self.assertEqual(any(c[2] == "edit" for c in calls), not corruption)
                    self.assertFalse(any(c[2] == "create" or "--clobber" in c for c in calls))

    def test_index_cas_idempotency_and_withdrawal(self):
        release.promote(self.records, self.m)
        release.promote(self.records, self.m)
        self.assertEqual(len(self.records.writes), 1)
        for field in ({"version": "0.9.0"}, {"sha256": "b"*64}, {"skill": "other"},
                      {"channel": "draft"}, {"withdrawn": True}, {"commit": "9"*40}):
            with self.assertRaises(art.Blocked):
                release.promote(self.records, dict(self.m, **field))
        release.promote(self.records, self.m, withdraw=True)
        index, _ = self.records.read("update.json")
        self.assertTrue(index["withdrawn"])
        self.assertNotIn("zip_url", index)
        with self.assertRaises(art.Blocked):
            release.promote(self.records, self.m)
        new = dict(self.m, version="2.0.0")
        release.promote(self.records, new)
        self.assertEqual(self.records.read("update.json")[0], new)
        with self.assertRaises(art.Blocked):
            release.promote(self.records, self.m, withdraw=True)

    def test_blob_race_is_not_overwritten(self):
        records = release.Registry(self.cfg)
        with patch.object(release, "github", side_effect=[
            {"type": "file", "sha": "v1", "content": base64.b64encode(art.encoded(self.m))},
            art.Blocked("conflict")
        ]) as api, self.assertRaises(art.Blocked):
            release.promote(records, dict(self.m, version="2.0.0"))
        self.assertEqual(api.call_args.kwargs["body"]["sha"], "v1")

    def test_no_token_in_arguments_or_error(self):
        proc = SimpleNamespace(returncode=1, stderr=b"secret", stdout=b"secret")
        with patch.object(hub.subprocess, "run", return_value=proc) as command, \
                self.assertRaises(art.Blocked) as error:
            hub.publish(Path("cli.py"), "test", self.m, "secret")
        args, kwargs = command.call_args
        self.assertNotIn("secret", str(args) + str(error.exception))
        self.assertEqual(kwargs["env"]["SKILLHUB_TOKEN"], "secret")
        self.assertNotIn("GH_TOKEN", kwargs["env"])

    def test_no_credentials_or_publication_in_cli_preflight(self):
        fake = {"dryRun": True, "slug": self.m["slug"], "version": self.m["version"]}
        with patch.object(hub.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout=art.encoded(fake))) as command:
            self.assertEqual(hub.publish(Path("cli.py"), "test", self.m), fake)
            args, kwargs = command.call_args
            self.assertIn("--dry-run", args[0])
            self.assertNotIn("SKILLHUB_TOKEN", kwargs["env"])

    def test_marketplace_repackage_and_identity(self):
        m = self.m
        detail = {"skill": {"slug": m["slug"]}, "owner": {"handle": "sample"},
                  "latestVersion": {"version": m["version"]},
                  "namespace": {"canonicalName": self.env["TRUSTED_SKILLHUB_REF"]}}
        for owner_id in ("10", "11"):
            extra = art.encoded({"slug": m["slug"], "ownerId": owner_id, "version": m["version"]})
            with patch.object(hub, "fetch", side_effect=[
                art.encoded(detail), art.pack({**self.files, "_meta.json": extra})]):
                if owner_id == "10":
                    self.assertEqual(hub.listing(m, "12", "10"), m["version"])
                else:
                    with self.assertRaises(art.Blocked):
                        hub.listing(m, "12", "10")
        detail["skill"]["skillId"] = 1234
        with patch.object(hub, "fetch", return_value=art.encoded(detail)), self.assertRaises(art.Blocked):
            hub.listing(m, "12", "10")

    def test_missing_token_slug_collision_wrong_owner_and_dry_run_are_non_writes(self):
        with patch.object(hub, "publish") as publish, \
                patch.object(hub, "listing", return_value=None) as listing, \
                patch.object(hub, "preflight") as preflight, \
                patch.object(hub, "fetch", return_value=b'{"handle":"other","id":10}') as fetch:
            for fields in ({"SKILLHUB_TOKEN": ""}, {"SKILLHUB_ITEM_ID": "77"}, {}):
                with self.assertRaises(art.Blocked):
                    hub.submit(self.m, self.raw, self.records, dict(self.env, **fields))
            fetch.return_value = b'{"user":{"handle":"sample","userId":10}}'
            listing.return_value = "0.1.0"
            with self.assertRaises(art.Blocked):
                hub.submit(self.m, self.raw, self.records, self.env)
            listing.return_value = None
            preflight.side_effect = art.Blocked("bad CLI")
            with self.assertRaises(art.Blocked):
                hub.submit(self.m, self.raw, self.records, self.env)
            publish.assert_not_called()
            self.assertFalse(self.records.writes)

    def test_skillhub_rate_limit_and_expired_token_do_not_leak_or_submit(self):
        for code in (401, 403, 429, 503):
            with self.subTest(code=code), patch.object(hub, "listing", return_value=None), \
                    patch.object(hub.urllib.request, "build_opener") as opener, \
                    patch.object(hub, "publish") as publish:
                opener.return_value.open.side_effect = urllib.error.HTTPError(
                    hub.HOST, code, self.env["SKILLHUB_TOKEN"], {}, None)
                with self.assertRaises(art.Blocked) as exc:
                    hub.submit(self.m, self.raw, self.records, self.env)
                self.assertIn(str(code), str(exc.exception))
                self.assertNotIn(self.env["SKILLHUB_TOKEN"], str(exc.exception))
                self.assertFalse(self.records.writes)
                publish.assert_not_called()

    def test_marketplace_failure_leaves_github_index_intact_for_store_only_retry(self):
        release.promote(self.records, self.m)
        index = self.records.read("update.json")
        with patch.object(hub, "listing", side_effect=[TimeoutError(), None]), \
                patch.object(hub, "account"), patch.object(hub, "preflight", return_value=("cli", "payload")), \
                patch.object(hub, "publish", return_value={"skillId": 123, "status": "pending_review"}) as publish:
            with self.assertRaises(TimeoutError):
                hub.submit(self.m, self.raw, self.records, self.env)
            self.assertEqual(self.records.read("update.json"), index)
            publish.assert_not_called()
            self.assertEqual(hub.submit(self.m, self.raw, self.records, self.env), ("pending_review", "123"))
            publish.assert_called_once()
            self.assertEqual(self.records.read("update.json"), index)

    def test_pending_readback_replay_and_id_pinning(self):
        with patch.object(hub, "listing", return_value=None) as listing, patch.object(hub, "account"), \
                patch.object(hub, "preflight", return_value=("cli", "payload")), \
                patch.object(hub, "publish", return_value={"skillId": 123, "status": "pending_review"}) as publish:
            for _ in range(2):
                self.assertEqual(hub.submit(self.m, self.raw, self.records, self.env), ("pending_review", "123"))
            listing.return_value = self.m["version"]
            pinned = dict(self.env, SKILLHUB_ITEM_ID="123")
            self.assertEqual(hub.submit(self.m, self.raw, self.records, pinned, reconcile=True),
                             ("available", "123"))
            with self.assertRaises(art.Blocked):
                hub.submit(dict(self.m, sha256="wrong"), self.raw, self.records, self.env)
            with self.assertRaises(art.Blocked):
                hub.submit(dict(self.m, version="1.2.0"), self.raw, self.records, self.env)
            newer = dict(self.m, version="1.2.0", skill_id="123")
            self.assertEqual(hub.submit(newer, self.raw, self.records, dict(self.env, SKILLHUB_ITEM_ID="123")),
                             ("pending_review", "123"))
            self.assertEqual(publish.call_count, 2)

    def test_ambiguous_post_and_rejection_never_blindly_retry(self):
        for error, result in ((TimeoutError(), None), (None, {"skillId": 777, "status": "rejected"})):
            records = Records()
            with patch.object(hub, "listing", return_value=None), patch.object(hub, "account"), \
                    patch.object(hub, "preflight", return_value=("cli", "payload")), \
                    patch.object(hub, "publish", side_effect=error, return_value=result) as publish:
                for _ in range(2):
                    with self.assertRaises((art.Blocked, TimeoutError)):
                        hub.submit(self.m, self.raw, records, self.env)
                self.assertEqual(publish.call_count, 1)
                state = records.read(f"submissions/{self.m['version']}.json")[0]["state"]
                self.assertEqual(state, "unknown" if error else "rejected")


if __name__ == "__main__":
    unittest.main()
