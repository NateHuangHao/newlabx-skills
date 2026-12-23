"""Build one deterministic, allowlisted skill payload and validate it at each boundary."""

import ast
import hashlib
import io
import json
import re
import stat
import zipfile
from pathlib import Path

from scripts.discovery import (
    MAX_BYTES,
    MAX_FILES,
    Blocked,
    check,
    check_path,
    frontmatter,
    is_windows_device,
    read_tree,
    read_workspace,
    validate_contents,
    validate_paths,
)

REPOSITORY = "NateHuangHao/newlabx-skills"
REPOSITORY_ID = "1508031368"
PUBLISHER = "user_e80c6639"
ROOT = Path(__file__).resolve().parents[1]
SKILL = "newlabx-static-hosting"
HOSTING_SLUG = SKILL + "-team"
SOURCE = ROOT / "skills" / SKILL
BRANCH = "release-index"
INDEX = f"{SKILL}/update.json"
PINNED = {"SKILL.md", "config.json", "scripts/hosting_cli.py", "scripts/hosting_update.py",
          "scripts/hosting_update_source.py", "scripts/hosting_update_install.py"}


def version_number(value):
    pattern = r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}"
    check(isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII),
          "A stable MAJOR.MINOR.PATCH version is required")
    return tuple(map(int, value.split(".")))


def _skill_id(skill):
    check(isinstance(skill, str) and 2 <= len(skill) <= 128
          and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill)
          and skill != HOSTING_SLUG and not is_windows_device(skill), "Invalid or reserved skill ID")
    return skill


def parse_tag(tag):
    """Match the rightmost version suffix so skill names can contain -v and digits."""
    check(isinstance(tag, str), "Missing skill tag")
    skill, separator, version = tag.rpartition("-v")
    check(separator, "Missing stable version suffix")
    version_number(version)
    return _skill_id(skill), version


def _identity(skill, version):
    return {
        "schema": 1, "skill": skill, "version": version, "repository": REPOSITORY,
        "repository_id": REPOSITORY_ID, "publisher": PUBLISHER, "skill_id": "",
        "slug": HOSTING_SLUG if skill == SKILL else skill,
        "update_url": f"https://raw.githubusercontent.com/{REPOSITORY}/{BRANCH}/{skill}/update.json",
    }


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def check_identity(cfg):
    """Require the pinned repository and SkillHub identity before packaging."""
    skill = _skill_id(cfg.get("skill"))
    check(type(cfg.get("schema")) is int and cfg["schema"] == 1, "Unknown schema")
    if skill != SKILL:
        check(all(cfg.get(k) == v for k, v in _identity(skill, cfg.get("version")).items()),
              "Invalid repository or skill identity")
    version_number(cfg.get("version"))
    repo = cfg["repository"]
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][\w.-]+", repo, re.ASCII)
          and re.fullmatch("[1-9][0-9]*", str(cfg["repository_id"])), "Set the approved GitHub owner, repo and ID")
    check(cfg.get("update_url") == f"https://raw.githubusercontent.com/{repo}/{BRANCH}/{skill}/update.json",
          "Update URL must match the skill-specific release index")
    check(re.fullmatch(r"[A-Za-z0-9_-]{2,80}", cfg["publisher"])
          and cfg["publisher"].lower() != "user_3488f6a4", "Set a verified team publisher")
    check(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", cfg["slug"])
          and cfg["slug"] == (HOSTING_SLUG if skill == SKILL else skill), "Unexpected public slug")
    check(cfg["skill_id"] == "" or re.fullmatch(r"[1-9][0-9]*", str(cfg["skill_id"])), "Invalid SkillHub item ID")


def authorize(cfg, env, codeowners):
    """Compatibility guard for v2 static-hosting release fixtures."""
    check_identity(cfg)
    check(cfg["skill"] == SKILL, "Legacy guard only accepts the original skill")
    repo = cfg["repository"]
    allowed = {a.strip() for a in env["RELEASE_ACTORS"].split(",") if a.strip()}
    check(env["GITHUB_REPOSITORY"] == repo
          and str(cfg["repository_id"]) == env["GITHUB_REPOSITORY_ID"] == env["TRUSTED_REPOSITORY_ID"],
          "Unexpected source repository")
    check(env["GITHUB_ACTOR"] in allowed and env["GITHUB_TRIGGERING_ACTOR"] in allowed,
          "Tagger or rerun actor is not authorized")
    check(env["GITHUB_REF_PROTECTED"] == "true"
          and env["GITHUB_REF"] == f"refs/tags/{SKILL}-v{cfg['version']}"
          and re.fullmatch(r"[a-f0-9]{40}", env["GITHUB_SHA"]), "Invalid release ref")
    owner = "@" + repo.split("/")[0]
    rules = [line.split("#", 1)[0].split() for line in codeowners.splitlines()]
    rules = [rule for rule in rules if rule]
    def reviewed(rule):
        names = {item.lower() for item in rule[1:] if re.fullmatch(r"@[a-zA-Z0-9-]+", item)}
        return (any(item.startswith(owner + "/") for item in rule[1:]) or
                (owner.lower() in names and len(names) >= 2))
    check(any(rule[0] == "*" for rule in rules) and all(reviewed(rule) for rule in rules),
          "Configure a team or two independent CODEOWNERS for every rule")
    check(env["TRUSTED_SKILLHUB_REF"] == f"@{cfg['publisher']}/{cfg['slug']}",
          "Unapproved SkillHub identity")


def _unique_config(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "Duplicate config key")
    return result


def metadata(files):
    """Read identity from SKILL.md. Only the original client has a bundled config."""
    check("SKILL.md" in files, "Missing SKILL.md")
    fields = frontmatter(files["SKILL.md"])
    slug = fields.get("slug")
    check(slug and fields.get("name") == slug and fields.get("license") == "MIT"
          and fields.get("displayName") and fields.get("description"), "Inconsistent SKILL.md")
    version = fields.get("version")
    version_number(version)
    if slug != HOSTING_SLUG:
        check(slug != SKILL, "Reserved legacy listing")
        validate_paths(files)
        return _identity(_skill_id(slug), version)

    validate_paths(files, PINNED)
    try:
        cfg = json.loads(files["config.json"], object_pairs_hook=_unique_config)
        check(isinstance(cfg, dict) and cfg.keys() == _identity(SKILL, version).keys()
              and cfg["skill"] == SKILL and cfg["version"] == version and fields.get("summary"),
              "Inconsistent static hosting metadata")
        check_identity(cfg)
        tree = ast.parse(files["scripts/hosting_cli.py"])
        versions = [ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets)]
        check(versions == [version], "CLI version mismatch")
    except (ValueError, TypeError, SyntaxError):
        raise Blocked("Invalid static hosting configuration or version") from None
    return cfg


def _validate(files, skill=None):
    cfg = metadata(files)
    if skill is not None:
        check(cfg == _identity(_skill_id(skill), cfg["version"]), "Skill identity or directory mismatch")
    validate_contents(files)
    return cfg


def skill_files(base=SOURCE):
    """Inspect a working directory or an extracted payload, including untracked files."""
    base = Path(base)
    files = read_workspace(base)
    _validate(files, base.name if base.parent.name == "skills" else None)
    return files


def discover():
    """Check every skill on pull requests, without running skill-provided commands."""
    base = ROOT / "skills"
    check(base.is_dir(), "Missing skills directory")
    check_path(base)
    skills = {}
    for folder in sorted(base.iterdir()):
        skill = _skill_id(folder.name)
        skills[skill] = _validate(read_workspace(folder), skill)
    check(skills, "No skills found")
    return skills


def files_at(commit, skill):
    """The release source is the named skill in one commit, never the mutable checkout."""
    files = read_tree(ROOT, commit, _skill_id(skill))
    _validate(files, skill)
    return files


def pack(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return out.getvalue()


def unpack(raw, digests, target=None, *, marketplace=False):
    """Verify before writing any byte. Ignore only SkillHub's top-level generated metadata."""
    files = {}
    check(len(raw) < MAX_BYTES * 2, "Oversized archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        check(len(entries) <= MAX_FILES * 2 + 1, "Unexpected archive size")
        seen = set()
        dirs = {name[:i + 1] for name in digests for i, char in enumerate(name) if char == "/"}
        check(sum(i.file_size for i in entries) <= MAX_BYTES * 2, "Oversized extracted archive")
        for i in entries:
            name = i.filename
            check(i.orig_filename == name and name not in seen, "Duplicate or invalid archive path")
            seen.add(name)
            check(stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFDIR if i.is_dir() else stat.S_IFREG),
                  "Unexpected member type")
            if i.is_dir():
                check(name in dirs and i.file_size == 0, "Unexpected directory")
                continue
            if marketplace and name == "_meta.json":
                continue
            check(name in digests and name not in files and not name.startswith("/")
                  and "\\" not in name and ".." not in name.split("/") and ":" not in name,
                  "Unexpected payload entry")
            data = z.read(i)
            check(sha(data) == digests[name], "File digest mismatch")
            files[name] = data
    check(set(files) == set(digests), "Missing payload entry")
    _validate(files)
    if target is not None:
        target.mkdir(exist_ok=False)
        for name, data in files.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    return files


def build_manifest(files, payload, commit, published_at, notes, run):
    cfg = metadata(files)
    skill, ver = cfg["skill"], cfg["version"]
    tag = f"{skill}-v{ver}"
    name = f"{skill}-{ver}.zip"
    compatibility = "Python >= 3.9" if skill == SKILL else "SKILL.md"
    return dict(cfg, channel="stable", tag=tag, commit=commit, release_notes=notes,
                compatibility=compatibility, published_at=published_at, run_url=run,
                zip_url=f"https://github.com/{cfg['repository']}/releases/download/{tag}/{name}",
                size=len(payload), sha256=sha(payload),
                files={k: sha(v) for k, v in files.items()})


def verify_bundle(folder, files, commit):
    cfg = metadata(files)
    name = f"{cfg['skill']}-{cfg['version']}.zip"
    raw = (folder / name).read_bytes()
    manifest = json.loads((folder / "release.json").read_bytes())
    check((folder / "release.json").read_bytes() == encoded(manifest)
          and manifest == build_manifest(files, raw, commit, manifest["published_at"],
                                     manifest["release_notes"], manifest["run_url"]),
          "Release files or metadata do not match the pinned commit")
    check((folder / "SHA256SUMS").read_bytes() == sums(name, manifest), "Release checksum mismatch")
    unpack(raw, manifest["files"])
    return raw, manifest


def sums(name, manifest):
    return f"{manifest['sha256']}  {name}\n{sha(encoded(manifest))}  release.json\n".encode()


def updated_index(current, candidate, *, withdraw=False):
    check_identity(candidate)
    check(candidate["channel"] == "stable" and not candidate.get("withdrawn"),
          "Only stable releases are accepted")
    if current:
        for key in ("repository", "repository_id", "skill", "slug", "publisher"):
            check(current[key] == candidate[key], "Index source changed")
        if current["skill_id"]:
            check(current["skill_id"] == candidate["skill_id"], "SkillHub ID changed")
        new, old = version_number(candidate["version"]), version_number(current["version"])
        check(new >= old, "Refusing stale release")
        if new == old:
            check(candidate["sha256"] == current["sha256"] and candidate["commit"] == current["commit"],
                  "A different build already uses this version")
            if withdraw:
                return {**{k: v for k, v in current.items() if k != "zip_url"},
                        "withdrawn": True, "channel": "withdrawn"}
            check(current == candidate, "Version withdrawn or metadata changed")
            return current
    check(not withdraw, "Can only withdraw the current version")
    return candidate
