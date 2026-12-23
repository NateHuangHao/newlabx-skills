"""Exercise the shared release policy with local Git objects and no configured remote."""

import base64
import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import artifacts as art

NOTES = "newlabx-notes"
TOOLS = "tools-v2-v3"
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def document(skill=NOTES, version="1.0.0"):
    return (f"---\nname: {skill}\nslug: {skill}\ndisplayName: NewLabX 笔记整理\nversion: {version}\n"
            "description: 将会议笔记整理成摘要和行动清单。\nlicense: MIT\n---\n"
            "请根据用户提供的会议记录，整理决定、负责人和截止日期。\n").encode()


def contents():
    return {"SKILL.md": document(TOOLS),
            "references/usage.md": b"Read the instructions.",
            "assets/ui/icon.png": PIXEL,
            "assets/data/table.csv": b"col,value\nexample,2",
            "scripts/helpers/example.py": b"raise RuntimeError('never execute a skill during discovery')"}


def hashes(files):
    return {name: art.sha(data) for name, data in files.items()}


def manifest(files):
    return art.build_manifest(files, art.pack(files), "a" * 40, "2026-12-23T00:00:00Z", "release", "sample")


class SkillPolicyTests(unittest.TestCase):
    def test_strict_tag_suffix_and_reserved_alias(self):
        for key in (NOTES, TOOLS, "a1", "z" * 128, art.SKILL):
            self.assertEqual(art.parse_tag(f"{key}-v10.5.2"), (key, "10.5.2"))
        for key in ("", "a", "x" * 129, "Two", "/two", "aa/../two", "-two", "a--b",
                    "a-", "two_two", "a.b", "中文", "two\n", art.HOSTING_SLUG):
            with self.subTest(key=key), self.assertRaises(art.Blocked):
                art.parse_tag(f"{key}-v1.2.3")
        for tag in ("v1.0.0", "ab-v1.0", "ab-v01.0.0", "ab-v1.0.0-beta", "ab-v1.0.0+build",
                    "ab-v2.1.0\n", "ab-v1.0.0-v1.0.1", "ab-1.0.0"):
            with self.subTest(tag=tag), self.assertRaises(art.Blocked):
                art.parse_tag(tag)

    def test_windows_device_names_cannot_be_skill_ids_on_any_platform(self):
        for skill in ("con", "nul", "prn", "aux", "com1", "com9", "lpt1", "lpt8"):
            with self.subTest(skill=skill, source="tag"), self.assertRaises(art.Blocked):
                art.parse_tag(f"{skill}-v1.0.0")
            with self.subTest(skill=skill, source="metadata"), self.assertRaises(art.Blocked):
                art.metadata({"SKILL.md": document(skill)})
        for skill in ("con-help", "company", "com10", "lpt11", "notes-nul"):
            self.assertEqual(art.parse_tag(f"{skill}-v1.0.0"), (skill, "1.0.0"))

    def test_windows_device_names_are_blocked_in_files_and_parent_directories(self):
        for name in ("assets/AuX .txt", "references/LPT7 .backup/guide.md",
                     "scripts/CoM1.backup.py", "assets/PrN/notes.txt", "assets/com¹.json"):
            files = {"SKILL.md": document(), name: b"example"}
            with self.subTest(name=name), self.assertRaises(art.Blocked):
                art.unpack(art.pack(files), hashes(files))
        valid = {"SKILL.md": document(), "assets/con-help/com10.txt": b"ok"}
        self.assertEqual(art.unpack(art.pack(valid), hashes(valid)), valid)

    def test_minimal_skill_no_cli_config_or_manual_identity(self):
        data = document().replace(b"1.0.0", b"'1.0.0'")
        cfg = art.metadata({"SKILL.md": data})
        self.assertEqual((cfg["skill"], cfg["slug"], cfg["version"]), (NOTES, NOTES, "1.0.0"))
        self.assertEqual((cfg["repository"], cfg["repository_id"], cfg["publisher"], cfg["skill_id"]),
                         ("NateHuangHao/newlabx-skills", "1508031368", "user_e80c6639", ""))
        self.assertTrue(cfg["update_url"].endswith(f"/release-index/{NOTES}/update.json"))
        for key in ("repository", "repository_id", "publisher", "slug", "skill_id", "update_url"):
            with self.subTest(key=key), self.assertRaises(art.Blocked):
                art.check_identity({**cfg, key: "123"})

    def test_metadata_is_unambiguous_and_cannot_select_any_other_identity(self):
        fields = document().splitlines()
        for idx in range(1, 7):
            with self.subTest(missing=idx), self.assertRaises(art.Blocked):
                art.metadata({"SKILL.md": b"\n".join(fields[:idx] + fields[idx + 1:])})
            with self.subTest(duplicate=idx), self.assertRaises(art.Blocked):
                art.metadata({"SKILL.md": b"\n".join(fields[:idx] + [fields[idx]] + fields[idx:])})
        for data in (document(art.SKILL), document(art.HOSTING_SLUG), document(NOTES, "1.0.0-beta"),
                     document().replace(b"MIT", b"unlicensed"), document().replace(b"MIT", b'"MIT'),
                     document().replace(b"slug: newlabx-notes", b"slug: other"),
                     document().replace(b"MIT", b"MIT\npublisher: someone"),
                     document().replace(b"MIT", b"MIT\nskills: [other]"),
                     document().replace(b"MIT", b"MIT\n  slug: hijack"),
                     document().replace(b"MIT", b"MIT\n<<: *untrusted"),
                     document().replace(b"MIT", b"MIT\nskill_id: 1234"),
                     b"\n".join(fields[:-1]), b"\xff"):
            with self.subTest(data=data), self.assertRaises(art.Blocked):
                art.metadata({"SKILL.md": data})

    def test_nested_assets_and_single_skill_manifest(self):
        files = contents()
        raw = art.pack(files)
        self.assertEqual(art.pack(dict(reversed(files.items()))), raw)
        record = manifest(files)
        self.assertEqual(record["tag"], f"{TOOLS}-v1.0.0")
        self.assertEqual(record["files"], hashes(files))
        name = f"{TOOLS}-1.0.0.zip"
        self.assertTrue(record["zip_url"].endswith(f"/releases/download/{record['tag']}/{name}"))
        self.assertNotIn(art.SKILL, str(record))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).write_bytes(raw)
            (root / "release.json").write_bytes(art.encoded(record))
            (root / "SHA256SUMS").write_bytes(art.sums(name, record))
            self.assertEqual(art.verify_bundle(root, files, record["commit"]), (raw, record))
            extracted = root / "out"
            self.assertEqual(art.unpack(raw, hashes(files), extracted), files)
            self.assertEqual(art.skill_files(extracted), files)
            (root / "release.json").write_bytes(art.encoded(manifest({"SKILL.md": document()})))
            with self.assertRaises(art.Blocked):
                art.verify_bundle(root, files, record["commit"])

    def test_archive_directory_entries_match_only_the_target_files(self):
        files = contents()
        for directory in ("assets/ui/", "other/", "assets/../"):
            raw = io.BytesIO(art.pack(files))
            with zipfile.ZipFile(raw, "a") as archive:
                archive.writestr(directory, b"")
                archive.writestr("_meta.json", b"{}")
            if directory == "assets/ui/":
                self.assertEqual(art.unpack(raw.getvalue(), hashes(files), marketplace=True), files)
            else:
                with self.assertRaises(art.Blocked):
                    art.unpack(raw.getvalue(), hashes(files), marketplace=True)

    def test_two_same_version_skills_cannot_swap_stable_indexes(self):
        first = manifest({"SKILL.md": document()})
        other = manifest(contents())
        self.assertEqual(art.updated_index(None, first), first)
        with self.assertRaises(art.Blocked):
            art.updated_index(first, other)
        newer = manifest({"SKILL.md": document(version="1.1.0")})
        updated = art.updated_index(first, newer)
        self.assertEqual(updated["skill_id"], "")
        self.assertEqual(updated["version"], "1.1.0")
        self.assertEqual(first["update_url"], updated["update_url"])
        self.assertNotEqual(other["update_url"], updated["update_url"])
        with self.assertRaises(art.Blocked):
            art.updated_index(updated, first)

    def test_invalid_layout_cannot_be_extracted_even_with_matching_digests(self):
        for name in ("config.json", "SKILL-2.md", "tests/fixture.py", "scripts/.env", "assets/cache/out.txt",
                     "assets/secrets.json", "scripts/node_modules/main.js", "scripts/__pycache__/bad.py",
                     "assets/payload.exe", "assets/wrong.png", "scripts/../secret.py", "scripts/C:test.py",
                     "scripts/a\\b.py", "scripts/aux.py", "assets/a\nb.json", "assets/logo.png:payload.txt",
                     "assets/CON.txt", "references/.git/name.md", "scripts/--command.py", "assets/ .txt"):
            files = {"SKILL.md": document(), name: b"example"}
            with self.subTest(name=name), self.assertRaises(art.Blocked):
                art.unpack(art.pack(files), hashes(files))

    def test_conflicting_paths_and_limits(self):
        for extra in ({"assets/Logo.txt": b"", "assets/logo.txt": b""},
                      {"assets/Ab/one.txt": b"", "assets/ab/two.txt": b""},
                      {"assets/ab.txt": b"", "assets/ab.txt/one.txt": b""},
                      {"assets/file.txt": b"a" * art.MAX_BYTES},
                      {f"assets/{i}.txt": b"a" for i in range(art.MAX_FILES)}):
            with self.assertRaises(art.Blocked):
                art.metadata({"SKILL.md": document(), **extra})

    def test_static_hosting_source_keeps_specific_contract(self):
        files = art.skill_files()
        cfg = art.metadata(files)
        self.assertEqual((cfg["skill"], cfg["slug"]), (art.SKILL, art.HOSTING_SLUG))
        self.assertEqual(set(files), art.PINNED)
        self.assertEqual(manifest(files)["compatibility"], "Python >= 3.9")
        for extra in ({"assets/extra.txt": b"not allowed"},
                      {"scripts/hosting_cli.py": b'VERSION = "9.9.9"'},
                      {"config.json": files["config.json"].replace(b"{", b'{"schema": 1,', 1)},
                      {"config.json": art.encoded({**cfg, "extra": True})}):
            with self.assertRaises(art.Blocked):
                art.metadata({**files, **extra})


class SkillSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patched = patch.object(art, "ROOT", self.root)
        self.addCleanup(patched.stop)
        patched.start()
        self.git("init", "-q")
        self.write(NOTES, {"SKILL.md": document()})

    def git(self, *args, data=b""):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=offline@example.invalid",
             "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false", *args],
            cwd=self.root, check=True, input=data, capture_output=True).stdout.decode().strip()

    def snapshot(self):
        return self.git("commit-tree", self.git("write-tree"), "-m", "local fixture")

    def write(self, skill, files):
        for name, data in files.items():
            path = self.root / "skills" / skill / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def test_discovery_and_fixed_commit_do_not_mix_skills_or_checkout_changes(self):
        self.write(TOOLS, contents())
        self.assertEqual(set(art.discover()), {NOTES, TOOLS})
        self.git("add", "skills")
        commit = self.snapshot()
        self.write(NOTES, {"SKILL.md": document(version="2.0.0"), "assets/new.txt": b"new"})
        self.assertEqual(art.files_at(commit, NOTES), {"SKILL.md": document()})
        self.assertEqual(art.files_at(commit, TOOLS), contents())
        self.git("add", "skills")
        next_commit = self.snapshot()
        self.assertEqual(art.metadata(art.files_at(next_commit, NOTES))["version"], "2.0.0")
        self.assertEqual(art.files_at(next_commit, TOOLS), art.files_at(commit, TOOLS))
        for invalid in (commit[:8], "HEAD", self.git("write-tree")):
            with self.assertRaises(art.Blocked):
                art.files_at(invalid, NOTES)
        for invalid in ("../other", "missing", art.HOSTING_SLUG):
            with self.assertRaises(art.Blocked):
                art.files_at(commit, invalid)

    def test_folder_identity_and_legacy_alias_are_protected(self):
        self.write(TOOLS, {"SKILL.md": document()})
        with self.assertRaises(art.Blocked):
            art.discover()
        self.git("add", "skills")
        with self.assertRaises(art.Blocked):
            art.files_at(self.snapshot(), TOOLS)
        self.write(TOOLS, contents())
        legacy = art.skill_files()
        cfg = json.loads(legacy["config.json"])
        for patch_cfg in ({"publisher": "other"}, {"skill_id": "123"}):
            self.write(art.SKILL, {**legacy, "config.json": art.encoded({**cfg, **patch_cfg})})
            with self.assertRaises(art.Blocked):
                art.discover()
        self.write(art.SKILL, legacy)
        self.assertEqual(len(art.discover()), 3)
        self.write(art.HOSTING_SLUG, legacy)
        with self.assertRaises(art.Blocked):
            art.discover()

    def test_git_symlinks_are_rejected_even_on_windows(self):
        self.git("add", "skills")
        oid = self.git("hash-object", "-w", "--stdin", data=b"../../other/SKILL.md")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},skills/{NOTES}/assets/shortcut.md")
        with self.assertRaisesRegex(art.Blocked, "Non-regular"):
            art.files_at(self.snapshot(), NOTES)

    def test_malformed_script_cache_or_embedded_credential_blocks_release(self):
        for name, raw in (("scripts/module.py", b"import !"), ("assets/data.txt", b"skh_" + b"a" * 24),
                          ("assets/ui.png", PIXEL + b"ghp_" + b"x" * 28),
                          ("scripts/__pycache__/helper.pyc", b"cache")):
            self.write(NOTES, {name: raw})
            self.git("add", "-f", "skills")
            with self.subTest(name=name), self.assertRaises(art.Blocked):
                art.files_at(self.snapshot(), NOTES)
            (self.root / "skills" / NOTES / name).unlink()


if __name__ == "__main__":
    unittest.main()
