"""Isolated release, update and rollback tests. No user credentials, network or installed skills."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/newlabx-static-hosting/scripts"
sys.path.insert(0, str(SCRIPTS))
import hosting_update as upd
import hosting_update_install as install
import hosting_update_source as src

sys.path.pop(0)

REPO = "unit-fixture/test-skills"
TEAM = "newlabx-static-hosting-team"
CURRENT, NEXT = "1.1.0", "1.2.0"


def cfg(version=CURRENT):
    return {"schema": 1, "skill": src.SKILL, "publisher": "unit-team", "slug": TEAM,
            "version": version, "repository": REPO, "repository_id": "8371", "skill_id": "437",
            "update_url": f"https://raw.githubusercontent.com/{REPO}/release-index/{src.SKILL}/update.json"}


def package(ver):
    contents = {f"scripts/{f.name}": f.read_bytes() for f in SCRIPTS.glob("hosting*.py")}
    cli = "scripts/hosting_cli.py"
    contents[cli] = contents[cli].replace(b'VERSION = "1.1.0"', f'VERSION = "{ver}"'.encode())
    contents["config.json"] = json.dumps(cfg(ver)).encode()
    contents["SKILL.md"] = f"---\nslug: {TEAM}\nname: {TEAM}\nversion: {ver}\n---\n".encode()
    return contents


def populate(path, files):
    for name, content in files.items():
        out = path / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content)
    return path


def fixture(version, files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    raw = stream.getvalue()
    tag = f"{src.SKILL}-v{version}"
    item = dict(cfg(version), channel="stable", release_notes="changes", tag=tag, published_at="2026-12-23",
                compatibility="Python >= 3.9", commit="f" * 40, size=len(raw),
                zip_url=f"{src.release_base(cfg(), version)}/{src.SKILL}-{version}.zip",
                sha256=hashlib.sha256(raw).hexdigest(),
                files={p: hashlib.sha256(b).hexdigest() for p, b in files.items()})
    return item, raw


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.prefs = self.home / "outside"
        self.base = self.home / ".codex/skills"
        self.root = populate(self.base / TEAM, package(CURRENT))
        self.patch(upd, "ROOT", self.root)
        self.item, self.data = fixture(NEXT, package(NEXT))
        self.prev, self.old_zip = fixture(CURRENT, package(CURRENT))
        self.registry = {f"https://api.github.com/repos/{REPO}": {"id": 8371, "full_name": REPO}}
        for it, payload in ((self.item, self.data), (self.prev, self.old_zip)):
            self.registry[src.release_base(cfg(), it["version"]) + "/release.json"] = it
            self.registry[it["zip_url"]] = payload
        self.registry[cfg()["update_url"]] = self.item
        self.requests = self.patch(src, "fetch", mock.Mock(side_effect=self.fetch))
        self.verifier = self.patch(src, "attest", mock.Mock())
        self.worker = self.patch(upd, "_spawn", mock.Mock())
        env = mock.patch.dict(os.environ, {"NEWLABX_HOSTING_NO_UPDATE_CHECK": "",
                                            "NEWLABX_HOSTING_KEY": "private-fixture"})
        env.start()
        self.addCleanup(env.stop)
        self.parser = argparse.ArgumentParser()
        upd.add_commands(self.parser.add_subparsers())

    def patch(self, obj, name, replacement):
        change = mock.patch.object(obj, name, replacement)
        self.addCleanup(change.stop)
        return change.start()

    def fetch(self, url, limit=src.MAX_JSON):
        raw = self.registry[url]
        return raw if isinstance(raw, bytes) else json.dumps(raw).encode()

    def action(self, *argv, expect=0):
        args = self.parser.parse_args(["update", "--json", *map(str, argv)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = upd.run(args, src.trust(upd.ROOT)["version"], self.prefs)
        self.assertEqual(code, expect, out.getvalue())
        self.assertNotIn("private-fixture", out.getvalue())
        return json.loads(out.getvalue())

    def reminders(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            upd.notify(CURRENT, self.prefs)
        return out.getvalue()

    def test_check_output_scoped_to_public_source(self):
        result = self.action("--check")
        self.assertTrue(result["available"])
        for field in ("version", "compatibility", "published_at", "release_notes"):
            self.assertEqual(result[field], self.item[field])
        self.assertEqual([c.args[0] for c in self.requests.call_args_list],
                         [f"https://api.github.com/repos/{REPO}", cfg()["update_url"]])
        self.assertNotIn("NEWLABX_HOSTING_KEY", src.clean_env())
        self.assertNotIn("GH_TOKEN", src.clean_env())
        self.assertIn(NEXT, self.reminders())
        self.action("--install")
        self.assertEqual(src.trust(self.root)["version"], CURRENT)

    def test_background_dedup_delay_skip_and_disable(self):
        with mock.patch.object(upd.time, "time", return_value=20000 * upd.DAY) as clock:
            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(lambda i: upd.notify(CURRENT, self.prefs), range(16)))
            self.worker.assert_called_once()
            self.requests.assert_not_called()
            self.action("--check")
            self.action("--later")
            self.assertFalse(self.reminders())
            clock.return_value += upd.DAY
            self.assertIn(NEXT, self.reminders())
            self.assertEqual(self.worker.call_count, 2)
            self.action("--skip", NEXT)
            self.assertFalse(self.reminders())
            self.registry[cfg()["update_url"]] = fixture("1.3.0", package("1.3.0"))[0]
            self.action("--check")
            self.assertIn("1.3.0", self.reminders())
            self.action("--disable")
            clock.return_value += upd.DAY
            self.assertFalse(self.reminders())
            self.action("--check")
            self.assertEqual(self.worker.call_count, 2)
            self.action("--enable")
            self.assertIn("1.3.0", self.reminders())
            self.assertEqual(self.worker.call_count, 3)

    def test_corrupt_cache_offline_and_up_to_date(self):
        self.registry[cfg()["update_url"]] = self.prev
        self.assertFalse(self.action()["available"])
        self.assertFalse(self.reminders())
        (upd._settings(self.prefs) / "release.json").write_bytes(b"{broken")
        self.assertFalse(self.reminders())
        self.requests.side_effect = TimeoutError("private-fixture")
        self.action("--check", expect=1)
        self.assertFalse(self.reminders())
        self.assertFalse(self.verifier.called)

    def test_withdrawal_clears_cached_offer_and_damaged_preferences_pause_auto_checks(self):
        self.action("--check")
        self.assertIn(NEXT, self.reminders())
        self.registry[cfg()["update_url"]] = dict(self.item, channel="withdrawn", withdrawn=True)
        self.action("--check", expect=1)
        self.assertFalse(self.reminders())
        folder = upd._settings(self.prefs)
        self.action("--disable")
        (folder / "preferences.json").write_bytes(b"{")
        (folder / "clock.json").unlink()
        self.worker.reset_mock()
        self.assertFalse(self.reminders())
        self.worker.assert_not_called()
        self.action("--enable")
        self.reminders()
        self.worker.assert_called_once()

    def test_reject_foreign_identity_and_stale_or_withdrawn_entry(self):
        for key, value in (("channel", "prerelease"), ("withdrawn", True), ("tag", "other"),
                           ("zip_url", "https://untrusted.invalid/pkg"), ("publisher", "other"),
                           ("skill_id", "777"), ("repository_id", "987"), ("version", "1.0.0-beta")):
            with self.subTest(key=key):
                self.registry[cfg()["update_url"]] = {**self.item, key: value}
                self.action("--install", "--yes", expect=1)
        self.registry[f"https://api.github.com/repos/{REPO}"]["id"] = 44
        self.action("--check", expect=1)
        self.verifier.assert_not_called()

    def test_reject_tampering_and_path_escape(self):
        self.registry[self.item["zip_url"]] = self.data[:-1]
        self.action("--install", "--yes", expect=1)
        self.registry[self.item["zip_url"]] = self.data
        self.registry[cfg()["update_url"]] = {**self.item, "commit": "1" * 40}
        self.action("--install", "--yes", expect=1)
        bad, blob = fixture(NEXT, {**package(NEXT), "../injected": b"x"})
        self.registry[cfg()["update_url"]] = bad
        self.registry[src.release_base(cfg(), NEXT) + "/release.json"] = bad
        self.registry[bad["zip_url"]] = blob
        self.action("--install", "--yes", expect=1)
        self.assertEqual(src.trust(self.root)["version"], CURRENT)
        self.assertFalse(list(self.home.rglob("injected")))

    def test_fail_closed_on_invalid_proof_or_missing_cli(self):
        self.verifier.side_effect = src.UpdateError("Invalid proof")
        self.action("--install", "--yes", expect=1)
        self.assertEqual(src.trust(self.root)["version"], CURRENT)

    def test_skillhub_in_place_upgrade_and_restore(self):
        target = self.base / "@unit-team" / TEAM
        target.parent.mkdir()
        self.root.rename(target)
        self.patch(upd, "ROOT", target)
        record = {"name": TEAM, "version": CURRENT, "source": "community", "installDir": str(target)}
        key = "@unit-team/" + TEAM
        lock = self.base / install.LOCKFILE
        upd.write_json(lock, {"skills": {key: record, "other": {"version": "1.0.0"}}})
        self.assertEqual(self.action("--install", "--yes")["version"], NEXT)
        entries = src.read_json(lock)["skills"]
        self.assertEqual(entries[key]["version"], NEXT)
        self.assertEqual(entries[key]["source"], "github-release")
        self.assertEqual(entries["other"]["version"], "1.0.0")
        self.assertEqual([c.args[2].name for c in self.verifier.call_args_list],
                         ["release.json", f"{src.SKILL}-{CURRENT}.zip", "release.json", f"{src.SKILL}-{NEXT}.zip"])
        self.action("--rollback", target, "--yes")
        self.assertEqual(src.read_json(lock)["skills"][key], record)
        self.assertEqual(src.trust(target)["version"], CURRENT)

    def test_store_lock_without_numeric_ids_checks_the_published_receipt(self):
        key = "@unit-team/" + TEAM
        path = self.base / key
        path.parent.mkdir()
        self.root.rename(path)
        self.patch(upd, "ROOT", path)
        row = {"source": "community", "version": CURRENT, "installDir": str(path),
               "namespace": {"handle": "unit-team", "canonicalName": key, "publicSlug": TEAM},
               "internalSlug": TEAM, "publicSlug": TEAM}
        upd.write_json(self.base / install.LOCKFILE, {"skills": {key: row}})
        upd.write_json(path / "_meta.json", {"slug": TEAM, "version": CURRENT, "ownerId": 4421})
        url = cfg()["update_url"].rsplit("/", 1)[0] + "/marketplace.json"
        binding = {"publisher": "unit-team", "slug": TEAM, "account_id": "4421", "item_id": "437"}
        for wrong in ({"item_id": "NEW"}, {"account_id": "33"}, {"publisher": "different"}):
            self.registry[url] = {**binding, **wrong}
            self.action("--install", "--yes", expect=1)
            self.assertEqual(src.trust(path)["version"], CURRENT)
        self.registry[url] = binding
        self.assertEqual(self.action("--install", "--yes")["version"], NEXT)

    def test_team_store_owner_and_item_evidence_must_agree_before_replacement(self):
        key = "@unit-team/" + TEAM
        path = self.base / key
        path.parent.mkdir()
        self.root.rename(path)
        self.patch(upd, "ROOT", path)
        record = {"source": "community", "version": CURRENT, "installDir": str(path),
                  "ownerId": "4421", "skillId": cfg()["skill_id"],
                  "namespace": {"handle": "unit-team", "canonicalName": key}}
        meta = {"slug": TEAM, "version": CURRENT, "ownerId": 4421}
        lock = self.base / install.LOCKFILE
        for bad_record, bad_meta in (
            (record, {**meta, "ownerId": install.LEGACY_OWNER_ID}),
            (record, {**meta, "ownerId": 44}),
            ({k: v for k, v in record.items() if k != "ownerId"}, meta),
            ({**record, "ownerId": install.LEGACY_OWNER_ID}, {**meta, "ownerId": install.LEGACY_OWNER_ID}),
            ({**record, "skillId": "999"}, meta),
            (record, {**meta, "skillId": "888"}),
            ({**record, "source": "unknown"}, meta),
            ({**record, "namespace": {"handle": "someone-else"}}, meta),
        ):
            with self.subTest(record=bad_record, meta=bad_meta):
                upd.write_json(lock, {"skills": {key: bad_record}})
                upd.write_json(path / "_meta.json", bad_meta)
                self.action("--install", "--yes", expect=1)
                self.assertEqual(src.trust(path)["version"], CURRENT)
                self.assertEqual(install._store(self.base)["skills"][key], bad_record)
                self.verifier.assert_not_called()
        upd.write_json(lock, {"skills": {key: record}})
        upd.write_json(path / "_meta.json", meta)
        self.assertEqual(self.action("--install", "--yes")["version"], NEXT)
        self.action("--rollback", path, "--yes")
        self.assertEqual(src.read_json(path / "_meta.json"), meta)
        self.assertEqual(install._store(self.base)["skills"][key], record)

    def test_customization_and_ambiguous_record(self):
        (self.root / "note.txt").write_text("custom")
        self.action("--install", "--yes", expect=1)
        self.assertEqual((self.root / "note.txt").read_text(), "custom")
        upd.write_json(self.base / install.LOCKFILE, {"skills": {
            "@imposter/" + TEAM: {"version": CURRENT, "installDir": str(self.root)}}})
        self.action("--install", "--yes", expect=1)
        self.assertEqual(src.trust(self.root)["version"], CURRENT)

    def allocated_store(self, *, flat=False, internal=TEAM):
        handle = "indiv-fixture"
        key = f"@{handle}/{TEAM}"
        target = self.base / internal if flat else self.base / ("@" + handle) / internal
        target.parent.mkdir(exist_ok=True)
        if target != self.root:
            self.root.rename(target)
            self.patch(upd, "ROOT", target)
        # The first immutable bundle predates assignment of both IDs and the public namespace.
        first = {**package(CURRENT), "config.json": json.dumps(dict(cfg(), skill_id="")).encode()}
        populate(target, first)
        prev, raw = fixture(CURRENT, first)
        prev["skill_id"] = ""
        self.registry[src.release_base(cfg(), CURRENT) + "/release.json"] = prev
        self.registry[prev["zip_url"]] = raw
        binding = {"publisher": "unit-team", "slug": TEAM, "account_id": "4421", "item_id": "437",
                   "namespace": handle, "verified": True}
        if internal != TEAM:
            binding["internal_slug"] = internal
        url = cfg()["update_url"].rsplit("/", 1)[0] + "/marketplace.json"
        self.registry[url] = binding
        row = {"source": "community", "version": CURRENT, "installDir": str(target),
               "namespace": {"handle": handle, "canonicalName": key, "publicSlug": TEAM},
               "internalSlug": internal, "publicSlug": TEAM}
        upd.write_json(self.base / install.LOCKFILE, {"skills": {key: row}})
        upd.write_json(target / "_meta.json", {"slug": internal, "version": CURRENT, "ownerId": 4421})
        return key, target, url, binding

    def test_post_publish_namespace_survives_second_upgrade_and_offline_rollback(self):
        key, path, url, binding = self.allocated_store(internal="skill_4421.team")
        self.assertEqual(self.action("--verify", path)["store_entry"], key)
        self.assertEqual(self.action("--install")["publisher"], key)
        self.assertEqual(self.action("--install", "--yes")["version"], NEXT)
        self.assertEqual(src.trust(path)["publisher"], "unit-team")
        self.assertFalse((path / "_meta.json").exists())
        first_update = install._store(self.base)
        self.assertEqual(first_update["skills"][key]["source"], "github-release")
        latest, raw = fixture("1.3.0", package("1.3.0"))
        self.registry[cfg()["update_url"]] = latest
        self.registry[src.release_base(cfg(), "1.3.0") + "/release.json"] = latest
        self.registry[latest["zip_url"]] = raw
        self.registry[url] = dict(binding, namespace="indiv-unrelated")
        self.action("--install", "--yes", expect=1)
        self.registry[url] = binding
        self.assertEqual(self.action("--install", "--yes")["version"], "1.3.0")
        self.requests.reset_mock()
        self.requests.side_effect = TimeoutError()
        self.assertEqual(self.action("--rollback", path, "--yes")["status"], "restored")
        self.requests.assert_not_called()
        self.assertEqual(install._store(self.base), first_update)
        self.assertEqual(src.trust(path)["version"], NEXT)

    def test_allocated_flat_install_requires_verified_binding_and_matching_identifiers(self):
        key, path, url, binding = self.allocated_store(flat=True)
        original = install._store(self.base)
        lock = self.base / install.LOCKFILE
        for field, bad in (("namespace", None), ("namespace", "auto"), ("verified", None), ("verified", 1),
                           ("verified", False), ("account_id", 0), ("account_id", "870785"),
                           ("publisher", "indiv-fixture"), ("slug", "other"), ("internal_slug", "unrelated"),
                           ("item_id", "NEW"), ("item_id", "438")):
            with self.subTest(field=field, value=bad):
                self.registry[url] = {**binding, field: bad}
                if bad is None:
                    del self.registry[url][field]
                self.action("--install", "--yes", expect=1)
                self.assertEqual(install._store(self.base), original)
                self.assertEqual(src.trust(path)["version"], CURRENT)
        self.registry[url] = binding
        row = original["skills"][key]
        for field, bad in (("ownerId", 987), ("skillId", 654), ("internalSlug", "other"),
                           ("namespace", dict(row["namespace"], handle="unit-team"))):
            with self.subTest(field=field):
                upd.write_json(lock, {"skills": {key: {**row, field: bad}}})
                self.action("--install", "--yes", expect=1)
        self.verifier.assert_not_called()
        upd.write_json(lock, original)
        self.assertEqual(self.action("--install", "--yes")["status"], "installed")
        self.requests.side_effect = TimeoutError()
        self.action("--rollback", path, "--yes")
        self.assertEqual(install._store(self.base), original)
        self.assertTrue((path / "_meta.json").exists())

    def test_allocated_store_accepts_only_bound_internal_or_public_metadata_slug(self):
        key, path, _, _ = self.allocated_store(internal="team_437")
        meta = src.read_json(path / "_meta.json")
        for bad in ({"slug": "stranger"}, {"ownerId": 42}, {"skillId": "999"}, {"internalSlug": "wrong"}):
            with self.subTest(bad=bad):
                upd.write_json(path / "_meta.json", {**meta, **bad})
                self.action("--verify", path, expect=1)
        upd.write_json(path / "_meta.json", dict(meta, slug=TEAM))
        self.assertEqual(self.action("--verify", path)["store_entry"], key)

    def test_legacy_migration_detects_allocated_team_copy_without_fetching_store(self):
        old, base = self.old(".workbuddy")
        duplicate = base / "@indiv-fixture" / TEAM
        duplicate.mkdir(parents=True)
        self.action(*self.migrate(old), expect=1)
        duplicate.rmdir()
        data = install._store(base)
        data["skills"]["@indiv-fixture/" + TEAM] = {"installDir": "team_437", "publicSlug": TEAM}
        upd.write_json(base / install.LOCKFILE, data)
        self.action(*self.migrate(old), expect=1)
        self.requests.assert_not_called()
        del data["skills"]["@indiv-fixture/" + TEAM]
        upd.write_json(base / install.LOCKFILE, data)
        self.assertEqual(self.action(*self.migrate(old))["status"], "installed")
        self.assertFalse(any(call.args[0].endswith("/marketplace.json") for call in self.requests.call_args_list))

    def old(self, host, from_store=True):
        # Isolated known legacy fixture. The real 1.0.0 snapshot stays in Gitee.
        base = self.home / host / "skills"
        path = base / LEGACY_KEY if from_store else base / src.SKILL
        old = populate(path, {"SKILL.md": b"version: 1.0.0", "scripts/hosting_cli.py": b"print('old')"})
        if from_store:
            record = {"version": "1.0.0", "source": "community", "installDir": str(old)}
            upd.write_json(base / install.LOCKFILE, {"skills": {LEGACY_KEY: record, "sibling": {"version": "1"}}})
            upd.write_json(old / "_meta.json", {"ownerId": install.LEGACY_OWNER_ID, "slug": src.SKILL, "version": "1.0.0"})
        self.patch(install, "LEGACY_FILES", install._files(old))
        return old, base

    @staticmethod
    def migrate(old):
        return ["--migrate", old, "--yes", "--target-version", NEXT,
                "--accept-source", src.source(cfg())]

    def test_legacy_approval_is_explicit_and_bound_to_source_version(self):
        old, base = self.old(".workbuddy")
        before = (base / install.LOCKFILE).read_bytes()
        info = self.action("--migrate", old)
        self.assertEqual(info["from"], LEGACY_KEY)
        self.assertEqual(info["to"], src.source(cfg()))
        self.assertEqual(info["target_version"], NEXT)
        self.assertTrue(info["requires_source_consent"])
        self.action("--migrate", old, "--yes", expect=1)
        self.action(*self.migrate(old)[:-1], "another/repo@12", expect=1)
        self.action("--migrate", old, "--yes", "--accept-source", info["to"], "--target-version", CURRENT, expect=1)
        self.assertEqual((base / install.LOCKFILE).read_bytes(), before)
        self.assertTrue(old.exists())
        self.verifier.assert_not_called()

    def test_codex_workbuddy_cutover_preserves_preferences_and_handles_rollback(self):
        bootstrap = self.home / "bootstrap"
        self.root.rename(bootstrap)
        self.patch(upd, "ROOT", bootstrap)
        populate(self.prefs, {"credentials.json": b"local-only fixture", "config.json": b"private-address",
                              "prefs.json": b"keep"})
        before = {p: (p.read_bytes(), p.stat().st_mode) for p in self.prefs.iterdir()}
        for host in (".codex", ".workbuddy"):
            with self.subTest(host=host):
                old, base = self.old(host)
                store = install._store(base)
                result = self.action(*self.migrate(old))
                self.assertTrue(result["reload_required"])
                new = Path(result["path"])
                self.assertEqual(new, base / TEAM)
                self.assertEqual(list(base.rglob("SKILL.md")), [new / "SKILL.md"])
                self.assertFalse(old.exists())
                self.assertEqual(install._store(base)["skills"], {"sibling": {"version": "1"}})
                self.assertEqual(self.action(*self.migrate(old))["status"], "already_migrated")
                actual = subprocess.run([sys.executable, "-B", str(new / "scripts/hosting_cli.py"), "update",
                                         "--verify", str(new), "--json"], capture_output=True, check=True)
                self.assertEqual(json.loads(actual.stdout)["cli_version"], NEXT)
                self.action("--rollback", old, "--yes")
                self.assertEqual(install._store(base), store)
                self.assertEqual(install._files(old), install.LEGACY_FILES)
                self.assertFalse(new.exists())
                self.assertEqual(self.action(*self.migrate(old))["status"], "installed")
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mode) for p in self.prefs.iterdir()}, before)

    def test_original_store_zip_same_source_reinstall_recovery_and_migration(self):
        archive = os.environ.get("NEWLABX_LEGACY_ZIP")
        if not archive:
            self.skipTest("Set NEWLABX_LEGACY_ZIP to the original SkillHub 1.0.0 ZIP")
        with zipfile.ZipFile(archive) as z:
            names = [f.filename for f in z.infolist() if not f.is_dir()]
            self.assertCountEqual(names, list(install.LEGACY_FILES) + ["_meta.json"])
            self.assertLess(sum(f.file_size for f in z.infolist()), 1024 * 1024)
            files = {name: z.read(name) for name in names}
        for name, expected in install.LEGACY_FILES.items():
            self.assertEqual(hashlib.sha256(files[name].replace(b"\r\n", b"\n")).hexdigest(), expected)
        meta = json.loads(files["_meta.json"])
        self.assertEqual((str(meta["ownerId"]), meta["slug"], meta["version"]),
                         (install.LEGACY_OWNER_ID, src.SKILL, "1.0.0"))
        bootstrap = self.home / "bootstrap"
        self.root.rename(bootstrap)
        self.patch(upd, "ROOT", bootstrap)
        isolated = dict(src.clean_env(), HOME=str(self.home), APPDATA=str(self.home),
                        XDG_CONFIG_HOME=str(self.home), USERPROFILE=str(self.home))
        for host in (".codex", ".workbuddy"):
            with self.subTest(host=host):
                base = self.home / host / "skills"
                old = populate(base / LEGACY_KEY, files)
                self.assertFalse((old / "config.json").exists())
                namespace = {"canonicalName": LEGACY_KEY, "handle": LEGACY_KEY[1:].split("/")[0],
                             "publicSlug": src.SKILL}
                entry = {"source": "community", "version": "1.0.0", "installDir": str(old),
                         "namespace": namespace, "publicSlug": src.SKILL, "internalSlug": src.SKILL}
                store = {"skills": {LEGACY_KEY: entry, "sibling": {"version": "other"}}}
                upd.write_json(base / install.LOCKFILE, store)
                # Explicit, same-source manual reinstall into an empty path. Check
                # the old CLI before attempting any change of publisher.
                def old_check(base=base, old=old, entry=entry):
                    self.assertEqual(install._entry(base, old, LEGACY_KEY, "1.0.0"), entry)
                    self.assertEqual(install._files(old), install.LEGACY_FILES)
                    help_result = subprocess.run(
                        [sys.executable, "-I", "-B", "-X", "utf8", str(old / "scripts/hosting_cli.py"), "--help"],
                        env=isolated, cwd=self.home, capture_output=True, check=True)
                    self.assertIn(b"upload", help_result.stdout)
                    self.assertIn(b"exists", help_result.stdout)

                old_check()
                backup = self.home / (host + "-original")
                old.rename(backup)
                populate(old, files)
                old_check()
                old.rename(self.home / (host + "-reinstalled"))
                backup.rename(old)
                old_check()
                self.assertEqual(install._store(base), store)
                self.assertTrue(self.action("--migrate", old)["requires_source_consent"])
                self.assertEqual(install._store(base), store)
                active = Path(self.action(*self.migrate(old))["path"])
                self.assertEqual(src.trust(active)["version"], NEXT)
                self.action("--rollback", old, "--yes")
                old_check()
                self.assertEqual(install._store(base), store)

    def test_manual_copy_does_not_create_skillhub_record(self):
        old, base = self.old(".workbuddy", from_store=False)
        self.assertEqual(self.action(*self.migrate(old))["status"], "installed")
        self.assertFalse((base / install.LOCKFILE).exists())
        self.action("--rollback", old, "--yes")
        self.assertFalse((base / install.LOCKFILE).exists())

    def test_invalid_store_metadata_blocks_legacy_migration(self):
        old, _ = self.old(".workbuddy")
        for field, value in (("slug", "different-skill"), ("version", "1.0.1"), ("ownerId", "123")):
            with self.subTest(field=field):
                meta = {"ownerId": install.LEGACY_OWNER_ID, "slug": src.SKILL, "version": "1.0.0", field: value}
                upd.write_json(old / "_meta.json", meta)
                self.action(*self.migrate(old), expect=1)
                self.verifier.assert_not_called()
                self.assertTrue(old.exists())

    def test_wrong_store_namespace_on_selected_copy(self):
        old, base = self.old(".workbuddy")
        store = install._store(base)
        store["skills"][LEGACY_KEY]["namespace"] = {"handle": "different-owner"}
        upd.write_json(base / install.LOCKFILE, store)
        self.action(*self.migrate(old), expect=1)
        self.verifier.assert_not_called()
        self.assertTrue(old.exists())

    def test_migrated_installation_stays_on_team_channel_without_store_entry(self):
        old, base = self.old(".workbuddy")
        active = Path(self.action(*self.migrate(old))["path"])
        self.patch(upd, "ROOT", active)
        self.assertEqual(self.action("--check")["source"], src.source(cfg()))
        self.action("--disable")
        next_item, raw = fixture("1.3.0", package("1.3.0"))
        self.registry[cfg()["update_url"]] = next_item
        self.registry[src.release_base(cfg(), "1.3.0") + "/release.json"] = next_item
        self.registry[next_item["zip_url"]] = raw
        self.assertTrue(self.action("--check")["available"])
        self.assertEqual(src.trust(active)["version"], NEXT)
        self.action("--install", "--yes", "--target-version", "1.3.0")
        self.assertEqual(self.action("--verify", active)["cli_version"], "1.3.0")
        self.assertEqual(install._store(base)["skills"], {"sibling": {"version": "1"}})
        upd.notify("1.3.0", self.prefs)
        self.worker.assert_not_called()
        self.action("--rollback", active, "--yes")
        self.assertEqual(src.trust(active)["version"], NEXT)

    def test_refuse_ambiguous_identity_and_preserve_recreated_path_on_rollback(self):
        old, base = self.old(".workbuddy")
        lock = base / install.LOCKFILE
        store = install._store(base)
        store["skills"][LEGACY_KEY]["installDir"] = str(base / "elsewhere")
        upd.write_json(lock, store)
        self.action(*self.migrate(old), expect=1)
        self.verifier.assert_not_called()
        store["skills"][LEGACY_KEY]["installDir"] = str(old)
        upd.write_json(lock, store)
        self.action(*self.migrate(old))
        populate(old, {"SKILL.md": b"local"})
        self.action("--rollback", old, "--yes", expect=1)
        self.assertEqual((old / "SKILL.md").read_bytes(), b"local")
        self.assertEqual(src.trust(base / TEAM)["version"], NEXT)

    def test_customized_legacy_target_or_duplicate_blocks_migration(self):
        old, base = self.old(".workbuddy")
        original = install._files(old)
        (base / TEAM).mkdir()
        self.action(*self.migrate(old), expect=1)
        self.assertEqual(install._files(old), original)
        (base / TEAM).rmdir()
        (old / "SKILL.md").write_text("customized")
        self.action(*self.migrate(old), expect=1)
        self.assertEqual((old / "SKILL.md").read_text(), "customized")
        self.verifier.assert_not_called()

    def test_recovery_after_install_error_and_post_install_self_check_failure(self):
        old, base = self.old(".workbuddy")
        store = install._store(base)
        original = install._check_cli
        for failure in (PermissionError, KeyboardInterrupt, src.UpdateError):
            def fail_when_switched(path, version, error=failure):
                if path == base / TEAM:
                    raise error("denied")
                return original(path, version)

            with self.subTest(failure=failure), mock.patch.object(install, "_check_cli", side_effect=fail_when_switched):
                self.action(*self.migrate(old), expect=1)
                self.assertEqual(install._store(base), store)
                self.assertEqual(install._files(old), install.LEGACY_FILES)
                self.assertFalse((base / TEAM).exists())

    def test_conflicting_record_stops_rollback_before_either_directory_moves(self):
        old, base = self.old(".workbuddy")
        active = Path(self.action(*self.migrate(old))["path"])
        previous = install._store(base)
        foreign = {"skills": {**previous["skills"], LEGACY_KEY: {"version": "9.0.0"}}}
        upd.write_json(base / install.LOCKFILE, foreign)
        with mock.patch.object(Path, "rename", side_effect=AssertionError("unsafe rename")):
            self.action("--rollback", old, "--yes", expect=1)
        self.assertEqual(src.trust(active)["version"], NEXT)
        self.assertFalse(old.exists())
        self.assertEqual(install._store(base), foreign)
        upd.write_json(base / install.LOCKFILE, previous)
        self.assertEqual(self.action("--rollback", old, "--yes")["status"], "restored")

    def test_rollback_compensates_for_lockfile_write_failure_and_can_retry(self):
        old, base = self.old(".workbuddy")
        active = Path(self.action(*self.migrate(old))["path"])
        previous = install._store(base)
        with mock.patch.object(install, "write_json", side_effect=PermissionError):
            self.action("--rollback", old, "--yes", expect=1)
        self.assertFalse(old.exists())
        self.assertEqual(src.trust(active)["version"], NEXT)
        self.assertEqual(install._store(base), previous)
        self.assertEqual(self.action("--rollback", old, "--yes")["status"], "restored")
        self.assertEqual(install._files(old), install.LEGACY_FILES)

    def test_rollback_does_not_clobber_local_edits(self):
        old, _ = self.old(".workbuddy")
        result = self.action(*self.migrate(old))
        active = Path(result["path"])
        (active / "notes.txt").write_text("custom")
        self.action("--rollback", old, "--yes", expect=1)
        self.assertEqual((active / "notes.txt").read_text(), "custom")

    def test_interrupted_transaction_can_be_recovered(self):
        old, base = self.old(".workbuddy")
        record = install._store(base)
        with mock.patch.object(install, "_update_record", side_effect=PermissionError()), \
                mock.patch.object(install, "_rollback", side_effect=PermissionError()):
            self.action(*self.migrate(old), expect=1)
        self.action(*self.migrate(old), expect=1)
        self.action("--rollback", old, "--yes")
        self.assertEqual(install._files(old), install.LEGACY_FILES)
        self.assertEqual(install._store(base), record)

    def test_real_verification_invocation_cleans_environment_and_matches_asset(self):
        path = self.home / "verified.zip"
        with mock.patch.object(src.shutil, "which", return_value=str(self.home / "gh")), \
                mock.patch.object(src.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            _REAL_ATTEST(cfg(), self.item, path)
            command = run.call_args.args[0]
            self.assertEqual(command[1:], ["release", "verify-asset", self.item["tag"], str(path), "--repo", REPO])
            self.assertNotIn("NEWLABX_HOSTING_KEY", run.call_args.kwargs["env"])
            run.return_value.returncode = 1
            with self.assertRaises(src.UpdateError):
                _REAL_ATTEST(cfg(), self.item, path)


_REAL_ATTEST = src.attest
LEGACY_KEY = src.LEGACY

if __name__ == "__main__":
    unittest.main()
