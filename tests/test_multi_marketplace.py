"""Offline multi-skill first submissions, trusted receipts and repeat releases."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import artifacts as art
from scripts import marketplace as hub
from tests.test_release import Records


def release(skill, version="1.0.0"):
    data = (f"---\nname: {skill}\nslug: {skill}\ndisplayName: Example\nversion: {version}\n"
            "description: A documentation skill.\nlicense: MIT\n---\nExample skill.\n")
    files = {"SKILL.md": data.encode()}
    if skill == "notes-two":
        files["scripts/help.py"] = b"raise RuntimeError('do not execute')\n"
        files["assets/sample.txt"] = b"Sample"
    payload = art.pack(files)
    manifest = art.build_manifest(files, payload, "a" * 40, "2026-12-23T03:00:00Z", "Update notes",
                                  "https://example.invalid/run")
    return manifest, payload


class AutomaticBindingTests(unittest.TestCase):
    def setUp(self):
        self.env = {"SKILLHUB_ACCOUNT_ID": "10", "SKILLHUB_TOKEN": "skh_fixture"}
        self.stores = {"notes-one": Records(), "notes-two": Records()}
        self.ids = {"notes-one": 120, "notes-two": 211}
        self.releases = {}
        self.live = {}
        self.details = {}
        self.receipt = {}
        self.posts = []
        self.queries = []
        self.mock("cli_files", side_effect=lambda folder: folder / "cli.py")
        self.mock("publish", side_effect=self.publish)
        self.mock("fetch", side_effect=self.fetch)

    def mock(self, name, **kwargs):
        mock = patch.object(hub, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def publish(self, cli, folder, manifest, token=None):
        expected = {"version": manifest["version"], "slug": manifest["slug"]}
        if not token:
            return {**expected, "dryRun": True}
        key = manifest["skill"], manifest["version"]
        self.posts.append(key)
        self.assertEqual(token, self.env["SKILLHUB_TOKEN"])
        self.assertEqual(self.binding(key[0])["pending_version"], key[1])
        self.assertEqual(self.entry(*key)["state"], "submitting")
        files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}
        self.assertEqual({k: art.sha(v) for k, v in files.items()}, manifest["files"])
        self.releases[key] = files
        if isinstance(self.receipt, Exception):
            raise self.receipt
        return {**expected, "skillId": self.ids[key[0]], "ownerId": 10, "status": "pending_review", **self.receipt}

    def fetch(self, url, *, token=None, optional=False):
        parts = urlsplit(url)
        self.assertEqual(parts.netloc, "api.skillhub.cn")
        if parts.path == "/api/v1/auth/me":
            self.assertEqual(token, self.env["SKILLHUB_TOKEN"])
            return art.encoded({"user": {"id": 10, "handle": release("notes-one")[0]["publisher"]}})
        self.assertIsNone(token)
        query = parse_qs(parts.query)
        if parts.path.startswith("/api/v1/skills/"):
            skill = parts.path.rsplit("/", 1)[1]
            self.assertTrue(optional)
            self.queries.append((skill, query.get("namespace")))
            if skill not in self.live:
                return None
            slug = "indiv-xyz"
            owner = release(skill)[0]["publisher"]
            return art.encoded({"skill": {"slug": "internal-" + skill, "skillId": self.ids[skill]},
                                "owner": {"handle": owner, "id": 10},
                                "latestVersion": {"version": self.live[skill]},
                                "namespace": {"publicSlug": skill, "canonicalName": f"@{slug}/{skill}"},
                                **self.details})
        self.assertEqual(parts.path, "/api/v1/download")
        self.assertEqual(query["namespace"], ["indiv-xyz"])
        skill, version = query["slug"][0], query["version"][0]
        self.assertEqual(version, self.live[skill])
        meta = {"slug": "internal-" + skill, "version": version, "ownerId": 10, "skillId": self.ids[skill]}
        return art.pack({**self.releases[skill, version], "_meta.json": art.encoded(meta)})

    def binding(self, name="notes-one"):
        return self.stores[name].read("marketplace.json")[0]

    def entry(self, name="notes-one", version="1.0.0"):
        return self.stores[name].read(f"submissions/{version}.json")[0]

    def submit(self, name="notes-one", version="1.0.0", *, poll=False):
        env = {"SKILLHUB_ACCOUNT_ID": "10"} if poll else self.env
        return hub.submit(*release(name, version), self.stores[name], env, reconcile=poll)

    def approve(self, name="notes-one", version="1.0.0"):
        self.live[name] = version
        self.assertEqual(self.submit(name, version, poll=True), ("available", str(self.ids[name])))
        record = self.binding(name)
        self.assertTrue(record["verified"])
        self.assertEqual(record["last_verified_version"], version)
        self.assertNotIn("pending_version", record)

    def test_two_skills_two_versions_without_per_skill_settings(self):
        for version in ("1.0.0", "1.0.1"):
            for name in self.stores:
                self.assertEqual(self.submit(name, version), ("pending_review", str(self.ids[name])))
                self.assertEqual(self.queries[-1], (name, None if version == "1.0.0" else ["indiv-xyz"]))
                self.assertEqual(self.submit(name, version, poll=True)[0], "pending_review")
                self.assertEqual(self.binding(name)["pending_version"], version)
            for name in reversed(self.stores):
                self.approve(name, version)
                saved = list(self.stores[name].writes)
                self.approve(name, version)
                self.assertEqual(self.stores[name].writes, saved)
                self.assertEqual(self.entry(name, version)["item_id"], str(self.ids[name]))
                self.assertEqual(self.binding(name)["internal_slug"], "internal-" + name)
        self.assertEqual(self.posts, [(skill, v) for v in ("1.0.0", "1.0.1") for skill in self.stores])

    def test_wrong_skill_registry_and_pending_older_version_block_writes(self):
        self.submit()
        with self.assertRaises(art.Blocked):
            hub.submit(*release("notes-two"), self.stores["notes-one"], self.env)
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.1")
        self.approve()
        self.submit(version="1.0.1")
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.2")
        self.assertIsNone(self.entry(version="1.0.2"))
        self.assertEqual(len(self.posts), 2)

    def test_bound_updates_verify_live_ids_and_previous_version(self):
        self.submit()
        self.approve()
        original = list(self.stores["notes-one"].writes)
        for fields in ({"skill": {"slug": "internal-notes-one"}},
                       {"skillId": 999}, {"ownerId": 999}, {"publicSlug": "notes-two"},
                       {"latestVersion": {"version": "0.8.0"}},
                       {"skill": {"slug": "newlabx-static-hosting", "skillId": 120}}):
            with self.subTest(fields=fields), self.assertRaises(art.Blocked):
                self.details = fields
                self.submit(version="1.1.0")
        self.assertEqual(self.stores["notes-one"].writes, original)
        self.assertEqual(len(self.posts), 1)

    def test_reject_mismatched_bundle_before_cli(self):
        manifest, raw = release("notes-one")
        with patch.object(hub, "cli_files") as cli:
            for fields in ({"size": 1}, {"sha256": "a" * 64}, {"slug": "notes-two"}, {"version": "1.1.0"}):
                with self.subTest(fields=fields), tempfile.TemporaryDirectory() as tmp, self.assertRaises(
                    art.Blocked
                ):
                    hub.preflight(raw, {**manifest, **fields}, Path(tmp))
            cli.assert_not_called()

    def test_initial_id_cannot_be_provided_by_a_skill(self):
        manifest, raw = release("notes-one")
        with self.assertRaises(art.Blocked):
            hub.submit(dict(manifest, skill_id="211"), raw, self.stores["notes-one"], self.env)
        self.assertFalse(self.queries)
        self.assertFalse(self.posts)

    def test_invalid_receipt_does_not_bind_or_resubmit(self):
        for receipt in ({"skillId": None}, {"id": 999}, {"ownerId": 11}, {"slug": "notes-two"},
                        {"dryRun": True}, {"publicSlug": "notes-two"}, {"version": "0.1.0"},
                        {"status": "unknown"}, TimeoutError()):
            with self.subTest(receipt=receipt):
                self.stores["notes-one"] = Records()
                self.posts.clear()
                self.receipt = receipt
                for _ in range(2):
                    with self.assertRaises((art.Blocked, TimeoutError)):
                        self.submit()
                self.assertEqual(len(self.posts), 1)
                self.assertEqual(self.entry()["state"], "unknown")
                self.assertEqual(self.binding()["pending_version"], "1.0.0")
                self.assertFalse(self.binding()["verified"])

    def test_higher_version_after_confirmed_rejection_requires_a_verified_listing(self):
        self.receipt = {"status": "rejected"}
        with self.assertRaises(art.Blocked):
            self.submit("notes-two")
        self.assertNotIn("pending_version", self.binding("notes-two"))
        with self.assertRaises(art.Blocked):
            self.submit("notes-two", "1.0.1")
        self.receipt = {}
        self.submit()
        self.approve()
        self.receipt = {"status": "rejected"}
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.1")
        self.assertNotIn("pending_version", self.binding())
        self.assertEqual(self.entry(version="1.0.1")["state"], "rejected")
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.1")
        self.receipt = {}
        self.assertEqual(self.submit(version="1.0.2")[0], "pending_review")
        self.approve(version="1.0.2")

    def test_reconciliation_can_finish_an_interrupted_confirmation(self):
        self.submit()
        self.live["notes-one"] = "1.0.0"
        store = self.stores["notes-one"]
        original_write = store.write

        def fail_binding(path, value, expected):
            if path == "marketplace.json":
                raise TimeoutError()
            return original_write(path, value, expected)

        with patch.object(store, "write", side_effect=fail_binding), self.assertRaises(TimeoutError):
            self.submit(poll=True)
        self.assertEqual(self.entry()["state"], "available")
        self.assertFalse(self.binding()["verified"])
        self.approve()
        self.assertEqual(len(self.posts), 1)

    def test_reconcile_never_reserves_a_new_version(self):
        with self.assertRaises(art.Blocked):
            self.submit(poll=True)
        self.assertFalse(self.stores["notes-one"].writes)
        self.assertFalse(self.posts)

    def test_two_channels_receive_identical_files_from_one_package_per_tag(self):
        import os

        from scripts import release as dist

        published = {}
        for version in ("1.0.0", "1.0.1"):
            for name, registry in self.stores.items():
                expected, raw = release(name, version)
                files = art.unpack(raw, expected["files"])
                cfg = art.metadata(files)
                tag, commit = expected["tag"], expected["commit"]
                artifacts = {}

                def command(*args, tag=tag, artifacts=artifacts, **kwargs):
                    if args[0] == "git":
                        return "2026-12-23T03:00:00+00:00"
                    if args[1] == "api":
                        return ""
                    self.assertEqual(args[:2], ("gh", "release"))
                    if args[2] == "upload":
                        self.assertNotIn(args[4].name, artifacts)
                        artifacts[args[4].name] = args[4].read_bytes()
                    elif args[2] == "download":
                        for path, data in artifacts.items():
                            (Path(args[-1])/path).write_bytes(data)
                    elif args[2] == "edit":
                        self.assertNotIn(tag, published)
                        published[tag] = {"tag_name": tag, "immutable": True, "draft": False,
                                          "prerelease": False, "assets": [
                                              {"name": filename, "size": len(body), "state": "uploaded",
                                               "digest": "sha256:" + art.sha(body)}
                                              for filename, body in artifacts.items()]}
                    elif args[2] == "verify-asset":
                        self.assertEqual(args[4].read_bytes(), artifacts[args[4].name])
                    else:
                        self.assertEqual(args[2], "create")
                    return ""

                def api(identity, route, tag=tag, **kwargs):
                    self.assertEqual(route, "/releases/tags/" + tag)
                    return published.get(tag)

                with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                        **self.env, "OPERATION": "publish", "GITHUB_RUN_ID": "12"}, clear=True), \
                        patch.object(dist, "WORK", Path(tmp)/"bundle"), \
                        patch.object(dist.provenance, "source_for_run", return_value=(files, cfg, commit, tag)), \
                        patch.object(dist, "github", side_effect=api), patch.object(dist, "run", command), \
                        patch.object(dist, "Registry", return_value=registry), \
                        patch.object(dist, "pack", wraps=art.pack) as build:
                    dist.main("package")
                    dist.main("publish")
                    dist.main("store")
                    self.live[name] = version
                    with patch.dict(os.environ, OPERATION="reconcile", SKILLHUB_TOKEN=""):
                        dist.main("reconcile")
                    with patch.dict(os.environ, OPERATION="store"):
                        dist.main("store")
                    build.assert_called_once()
                    self.assertEqual(self.entry(name, version)["state"], "available")
                    self.assertEqual(self.releases[name, version], files)
                    self.assertEqual(art.sha(artifacts[f"{name}-{version}.zip"]),
                                     registry.read("update.json")[0]["sha256"])
                    self.assertEqual(len(artifacts), 3)
        self.assertEqual(len(published), 4)
        self.assertEqual(len(self.posts), 4)
        self.assertNotEqual(self.binding("notes-one")["item_id"], self.binding("notes-two")["item_id"])

    def test_unknown_update_recovers_only_after_public_bytes_match_verified_binding(self):
        self.submit()
        self.approve()
        self.receipt = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.submit(version="1.0.1")
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.1", poll=True)
        self.live["notes-one"] = "1.0.1"
        with self.assertRaises(art.Blocked):
            self.submit(version="1.0.1")
        with patch.dict(self.releases["notes-one", "1.0.1"], {"SKILL.md": b"changed"}), self.assertRaises(art.Blocked):
            self.submit(version="1.0.1", poll=True)
        self.approve(version="1.0.1")
        self.assertEqual(self.entry(version="1.0.1")["state"], "available")
        self.assertEqual(len(self.posts), 2)
