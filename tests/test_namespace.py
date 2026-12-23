"""Offline SkillHub first-publish and readback tests with an assigned namespace."""

import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import artifacts as art
from scripts import marketplace as hub
from tests.test_release import Records, fixture


class NamespaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = fixture()
        cls.raw = art.pack(cls.files)
        cls.manifest = art.build_manifest(cls.files, cls.raw, "1" * 40, "2026-12-23T00:00:00Z",
                                          "fixture", "https://example.invalid/run")
        cls.slug = cls.manifest["slug"]
        cls.version = cls.manifest["version"]
        cls.url = f"https://skillhub.cn/skills/indiv-demo/{cls.slug}"

    def setUp(self):
        self.records = Records()
        self.env = {"SKILLHUB_ACCOUNT_ID": "10", "SKILLHUB_ITEM_ID": "NEW",
                    "SKILLHUB_NAMESPACE": "AUTO", "SKILLHUB_TOKEN": "skh_fixture"}
        self.user = {"id": 10, "handle": "sample"}
        self.receipt = {"skillId": 123, "status": "pending_review"}
        self.namespace = {"handle": "indiv-demo", "publicSlug": self.slug,
                          "canonicalName": f"@indiv-demo/{self.slug}"}
        self.detail = {"namespace": self.namespace, "owner": self.user,
                       "skill": {"slug": "internal-123", "skillId": 123},
                       "latestVersion": {"version": self.version}}
        self.meta = {"slug": "internal-123", "version": self.version, "ownerId": 10, "skillId": 123}
        self.live = False
        self.lookups = []
        self.contents = self.files
        self._mock("fetch", side_effect=self._fetch)
        self.preflight = self._mock("preflight", return_value=("cli", "payload"))
        self.post = self._mock("publish", return_value=self.receipt)

    def _mock(self, name, **kwargs):
        mock = patch.object(hub, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def _fetch(self, url, *, token=None, optional=False):
        self.assertTrue(url.startswith(hub.HOST + "/api/v1/"))
        parts = urlsplit(url)
        if parts.path == "/api/v1/auth/me":
            self.assertEqual(token, self.env["SKILLHUB_TOKEN"])
            return art.encoded({"user": self.user})
        self.assertIsNone(token)
        query = parse_qs(parts.query)
        if parts.path == f"/api/v1/skills/{self.slug}":
            self.assertTrue(optional)
            self.lookups.append(query.get("namespace", []))
            return art.encoded(self.detail) if self.live else None
        self.assertEqual(parts.path, "/api/v1/download")
        self.assertTrue(self.live)
        self.assertEqual(query["version"], [self.version])
        self.assertIn((query["slug"], query.get("namespace", [])),
                      [([self.slug], ["indiv-demo"]), ([f"@indiv-demo/{self.slug}"], [])])
        return art.pack({**self.contents, "_meta.json": art.encoded(self.meta)})

    def submit(self, *, reconcile=False):
        env = self.env.copy()
        if reconcile:
            env.pop("SKILLHUB_TOKEN")
        return hub.submit(self.manifest, self.raw, self.records, env, reconcile=reconcile)

    def binding(self):
        return self.records.read("marketplace.json")[0]

    def first(self, **fields):
        self.receipt.update(fields)
        self.assertEqual(self.submit(), ("pending_review", "123"))
        self.assertEqual(self.lookups[0], [])
        self.assertIs(self.binding()["verified"], False)
        self.assertEqual(self.binding()["publisher"], "sample")
        self.assertEqual(str(self.binding()["item_id"]), "123")
        self.env["SKILLHUB_ITEM_ID"] = "123"

    def verify(self):
        self.live = True
        self.assertEqual(self.submit(reconcile=True), ("available", "123"))
        binding = self.binding()
        self.assertIs(binding["verified"], True)
        self.assertEqual(binding["publisher"], "sample")
        self.assertEqual(binding["namespace"], "indiv-demo")
        self.assertEqual(binding["internal_slug"], "internal-123")
        self.post.assert_called_once()

    def test_public_url_then_verified_download(self):
        self.first(publicUrl=self.url)
        self.assertEqual(self.binding()["namespace"], "indiv-demo")
        self.assertEqual(self.submit(), ("pending_review", "123"))
        self.verify()
        self.assertEqual(self.lookups[-1], ["indiv-demo"])
        self.verify()

    def test_structured_receipt_still_requires_public_readback(self):
        self.first(namespace=self.namespace, status="approved")
        self.assertEqual(self.binding()["namespace"], "indiv-demo")
        self.assertEqual(self.submit(reconcile=True), ("pending_review", "123"))
        self.verify()

    def test_missing_coordinate_can_be_confirmed_by_operator(self):
        self.first()
        self.assertFalse(self.binding().get("namespace"))
        self.assertEqual(self.submit(), ("pending_review", "123"))
        self.env["SKILLHUB_NAMESPACE"] = "indiv-demo"
        self.verify()
        self.assertEqual(self.lookups[-1], ["indiv-demo"])

    def test_missing_coordinate_discovered_from_matching_public_listing(self):
        self.first()
        self.verify()
        self.assertIn([], self.lookups[1:])

    def test_public_slug_collision_blocks_first_post(self):
        self.live = True
        with self.assertRaises(art.Blocked):
            self.submit()
        self.assertEqual(self.lookups, [[]])
        self.preflight.assert_not_called()
        self.post.assert_not_called()
        self.assertFalse(self.records.writes)

    def test_wrong_authenticated_owner_cannot_reserve_slug(self):
        for account in ({"handle": "other", "id": 10}, {"handle": "sample", "id": 11}):
            with self.subTest(account=account), self.assertRaises(art.Blocked):
                self.user = account
                self.submit()
        self.post.assert_not_called()
        self.assertFalse(self.records.writes)

    def test_forged_or_conflicting_receipt_never_reposts(self):
        for fields in ({"publicUrl": self.url.replace("skillhub.cn", "skillhub.cn.example.invalid")},
                       {"publicUrl": self.url.replace(self.slug, "other")},
                       {"publicUrl": self.url.replace("indiv-demo", "user_3488f6a4")},
                       {"namespace": self.namespace, "ownerId": 11},
                       {"publicUrl": self.url.replace("indiv-demo", "indiv-other"), "namespace": self.namespace}):
            with self.subTest(fields=fields):
                self.records = Records()
                self.post.reset_mock()
                self.post.return_value = {**self.receipt, **fields}
                for _ in range(2):
                    with self.assertRaises(art.Blocked):
                        self.submit()
                self.post.assert_called_once()
                self.assertFalse(self.binding().get("verified"))

    def test_reconciliation_rejects_identity_and_payload_changes(self):
        self.first(publicUrl=self.url)
        self.live = True
        for fields in ({"owner": {"handle": "other", "id": 10}},
                       {"skill": {"slug": "internal-123", "skillId": 124}},
                       {"namespace": {**self.namespace, "handle": "indiv-other",
                                      "canonicalName": f"@indiv-other/{self.slug}"}}):
            with self.subTest(fields=fields), patch.dict(self.detail, fields), self.assertRaises(art.Blocked):
                self.submit(reconcile=True)
            self.assertIs(self.binding()["verified"], False)
        with patch.dict(self.meta, ownerId=11), self.assertRaises(art.Blocked):
            self.submit(reconcile=True)
        self.contents = {**self.files, "SKILL.md": b"changed"}
        with self.assertRaises(art.Blocked):
            self.submit(reconcile=True)
        self.assertIs(self.binding()["verified"], False)
        self.post.assert_called_once()

    def test_verified_binding_cannot_be_redirected_or_silently_renamed(self):
        self.first(namespace=self.namespace)
        self.verify()
        writes = self.records.writes.copy()
        with patch.dict(self.env, SKILLHUB_NAMESPACE="indiv-other"), self.assertRaises(art.Blocked):
            self.submit(reconcile=True)
        with (patch.dict(self.detail["skill"], slug="different-internal"),
              patch.dict(self.meta, slug="different-internal"), self.assertRaises(art.Blocked)):
            self.submit(reconcile=True)
        self.assertEqual(self.records.writes, writes)
        self.assertEqual(self.binding()["internal_slug"], "internal-123")
        self.post.assert_called_once()

    def test_next_version_waits_for_verified_binding_and_uses_assigned_namespace(self):
        self.first(namespace=self.namespace)
        newer = dict(self.manifest, version="1.2.0", skill_id="123")
        with self.assertRaises(art.Blocked):
            hub.submit(newer, self.raw, self.records, self.env)
        self.verify()
        self.receipt.update(version="1.2.0")
        self.assertEqual(hub.submit(newer, self.raw, self.records, self.env), ("pending_review", "123"))
        self.assertEqual(self.lookups[-1], ["indiv-demo"])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.binding()["namespace"], "indiv-demo")
