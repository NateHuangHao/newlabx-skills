"""Build one deterministic, allowlisted skill payload and validate it at each boundary."""

import ast
import hashlib
import io
import json
import re
import stat
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = "newlabx-static-hosting"
SOURCE = ROOT / "skills" / SKILL
BRANCH = "release-index"
INDEX = f"{SKILL}/update.json"
PINNED = {"SKILL.md", "config.json", "scripts/hosting_cli.py", "scripts/hosting_update.py",
          "scripts/hosting_update_source.py", "scripts/hosting_update_install.py"}
MAX_BYTES = 4 * 1024 * 1024


class Blocked(RuntimeError):
    """Errors safe to print in CI, containing no secrets or subprocess output."""


def check(ok, reason):
    if not ok:
        raise Blocked(reason)


def version_number(value):
    check(re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", value or "", re.ASCII),
          "A stable MAJOR.MINOR.PATCH version is required")
    return tuple(map(int, value.split(".")))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def check_identity(cfg):
    """Require the pinned repository and SkillHub identity before packaging."""
    check(cfg.get("schema") == 1 and cfg.get("skill") == SKILL, "Unknown skill")
    version_number(cfg.get("version"))
    repo = cfg["repository"]
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][\w.-]+", repo, re.ASCII)
          and re.fullmatch("[1-9][0-9]*", str(cfg["repository_id"])), "Set the approved GitHub owner, repo and ID")
    check(cfg.get("update_url") == f"https://raw.githubusercontent.com/{repo}/{BRANCH}/{INDEX}",
          "Update URL must match the skill-specific release index")
    check(re.fullmatch(r"[A-Za-z0-9_-]{2,80}", cfg["publisher"])
          and cfg["publisher"].lower() != "user_3488f6a4", "Set a verified team publisher")
    check(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", cfg["slug"])
          and cfg["slug"] != SKILL, "Choose the new team slug")
    check(cfg["skill_id"] == "" or str(cfg["skill_id"]).isdigit(), "Invalid SkillHub item ID")


def authorize(cfg, env, codeowners):
    check_identity(cfg)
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


def skill_files(base=SOURCE):
    files = {}
    check(not base.is_symlink() and not base.parent.is_symlink(), "Linked source directory")
    for p in sorted(base.rglob("*")):
        name = p.relative_to(base).as_posix()
        check(not p.is_symlink(), "No symlinks in skill")
        if p.is_dir():
            continue
        if "__pycache__" in p.parts and p.suffix == ".pyc":
            continue
        check(p.is_file() and p.stat().st_size <= MAX_BYTES and
              name in PINNED,
              "Unexpected file in skill")
        data = p.read_bytes()
        text = data.decode("utf-8")
        check(not re.search(r"skh_[a-zA-Z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[\w]{20,}"
                            r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}"
                            r"""|(?i:NEWLABX_HOSTING_KEY\s*=\s*["'][^"']{8,})""", text),
              "Sensitive material detected in skill")
        if name.endswith(".py"):
            compile(data, name, "exec")
        files[name] = data
    check(PINNED <= set(files) and sum(map(len, files.values())) <= MAX_BYTES,
          "Incomplete or oversized skill")
    return files


def metadata(files):
    cfg = json.loads(files["config.json"])
    check_identity(cfg)
    lines = files["SKILL.md"].decode().splitlines()
    check(lines and lines[0] == "---" and "---" in lines[1:], "Invalid SKILL.md")
    fields = {}
    for line in lines[1:lines.index("---", 1)]:
        key, _, value = line.partition(":")
        if key in {"name", "slug", "license", "version", "summary", "displayName"}:
            check(key not in fields, "Duplicate metadata")
            fields[key] = value.strip().strip("\"'")
    check(fields.get("slug") == fields.get("name") == cfg["slug"]
          and fields.get("version") == cfg["version"] and fields.get("license") == "MIT"
          and fields.get("displayName") and fields.get("summary"), "Inconsistent SKILL.md")
    tree = ast.parse(files["scripts/hosting_cli.py"])
    versions = [ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets)]
    check(versions == [cfg["version"]], "CLI version mismatch")
    return cfg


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
        check(sum(i.file_size for i in entries) <= MAX_BYTES * 2, "Oversized extracted archive")
        for i in entries:
            name = i.filename
            check(stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR),
                  "Unexpected member type")
            if i.is_dir():
                check(name == "scripts/", "Unexpected directory")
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
    metadata(files)
    if target is not None:
        target.mkdir(exist_ok=False)
        for name, data in files.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    return files


def build_manifest(files, payload, commit, published_at, notes, run):
    cfg = metadata(files)
    ver = cfg["version"]
    tag = f"{SKILL}-v{ver}"
    name = f"{SKILL}-{ver}.zip"
    return dict(cfg, channel="stable", tag=tag, commit=commit, release_notes=notes,
                compatibility="Python >= 3.9", published_at=published_at, run_url=run,
                zip_url=f"https://github.com/{cfg['repository']}/releases/download/{tag}/{name}",
                size=len(payload), sha256=sha(payload),
                files={k: sha(v) for k, v in files.items()})


def verify_bundle(folder, files, commit):
    cfg = metadata(files)
    name = f"{SKILL}-{cfg['version']}.zip"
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
