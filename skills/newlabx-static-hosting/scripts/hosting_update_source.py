"""Public release discovery and attestation. Never use a hosting URL/key here."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import urllib.parse
import urllib.request
import zipfile
import zlib
from http.client import HTTPException
from pathlib import Path

SKILL = "newlabx-static-hosting"
LEGACY = "@user_3488f6a4/" + SKILL
MAX_PACKAGE = 8 * 1024 * 1024
MAX_JSON = 128 * 1024
REQUIRED = {"SKILL.md", "config.json", "scripts/hosting_cli.py", "scripts/hosting_update.py",
            "scripts/hosting_update_source.py", "scripts/hosting_update_install.py"}


class UpdateError(Exception):
    """Safe to display to the user. Do not include raw transport exceptions."""


# Failures that can result from local state, untrusted release data or external tools.
UPDATE_ERRORS = (
    UpdateError, OSError, HTTPException, subprocess.SubprocessError,
    zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError,
    ValueError, TypeError, LookupError, OverflowError, RuntimeError,
)


def require(condition, message="更新来源、元数据或版本不匹配，已停止。"):
    if not condition:
        raise UpdateError(message)


def version(value):
    require(isinstance(value, str) and re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", value, re.ASCII),
            "需要有效的稳定版版本号。")
    return tuple(map(int, value.split(".")))


def as_dict(raw):
    item = json.loads(raw)
    require(isinstance(item, dict))
    return item


def read_json(path: Path):
    require(not path.is_symlink() and path.stat().st_size <= MAX_JSON)
    return as_dict(path.read_bytes())


def trust(root: Path):
    c = read_json(root / "config.json")
    require(c.get("schema") == 1 and c.get("skill") == SKILL)
    version(c.get("version"))
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][\w.-]+", c.get("repository", ""), re.ASCII)
            and re.fullmatch(r"[1-9]\d*", str(c.get("repository_id", "")), re.ASCII)
            and re.fullmatch(r"[\w-]{2,80}", c.get("publisher", ""), re.ASCII)
            and re.fullmatch(r"[0-9]*", str(c.get("skill_id")))
            and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", c.get("slug", "")),
            "团队发布源尚未配置或配置无效，保留现有版本。")
    require(c["publisher"].lower() != "user_3488f6a4" and c["slug"] != SKILL)
    require(c.get("update_url") == f"https://raw.githubusercontent.com/{c['repository']}/release-index/{SKILL}/update.json")
    return c


def match(c, other):
    require(re.fullmatch(r"[0-9]*", str(other.get("skill_id"))))
    for field in ("schema", "skill", "repository", "repository_id", "publisher", "slug", "update_url"):
        require(c[field] == other.get(field))
    if c.get("skill_id"):
        require(c["skill_id"] == other.get("skill_id"))


def source(c):
    return f"{c['repository']}@{c['repository_id']}"


class _AssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        require(urllib.parse.urlsplit(req.full_url).hostname == "github.com"
                and url.scheme == "https"
                and url.netloc in {"release-assets.githubusercontent.com", "objects.githubusercontent.com"})
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, limit=MAX_JSON):
    # Local fixed URLs only. No hosting client, proxy credentials, cookies or tokens.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _AssetRedirect())
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "NewLabX-Update"}), timeout=8) as r:
        raw = r.read(limit + 1)
        require(r.status == 200 and 0 < len(raw) <= limit)
        return raw


def release_base(c, value):
    version(value)
    return f"https://github.com/{c['repository']}/releases/download/{SKILL}-v{value}"


def validate(c, item):
    match(c, item)
    target = item.get("version")
    version(target)
    require(item.get("channel") == "stable" and not item.get("withdrawn"),
            "该版本未正式发布或已撤回推荐，原安装保持不变。")
    require(item.get("tag") == f"{SKILL}-v{target}")
    require(item.get("zip_url") == f"{release_base(c, target)}/{SKILL}-{target}.zip")
    require(re.fullmatch("[a-f0-9]{64}", item.get("sha256", ""))
            and re.fullmatch("[a-f0-9]{40}", item.get("commit", ""))
            and type(item.get("size")) is int and 0 < item["size"] <= MAX_PACKAGE)
    files = item.get("files")
    require(isinstance(files, dict) and REQUIRED <= files.keys())
    for name, digest in files.items():
        require(name in REQUIRED or re.fullmatch(r"scripts/hosting_update_[a-z0-9_]+\.py", name))
        require(re.fullmatch("[a-f0-9]{64}", digest))
    for field in ("release_notes", "published_at", "compatibility"):
        require(isinstance(item.get(field), str) and item[field].strip())
    return item


def lookup(c, previous=None):
    repo = as_dict(fetch(f"https://api.github.com/repos/{c['repository']}"))
    require(str(repo.get("id")) == str(c["repository_id"]) and repo.get("full_name") == c["repository"])
    url = c["update_url"] if previous is None else release_base(c, previous) + "/release.json"
    item = validate(c, as_dict(fetch(url)))
    if previous is not None:
        require(item["version"] == previous)
    return item


def clean_env():
    keep = ("SYSTEMROOT", "WINDIR", "USERPROFILE", "HOME", "PATH", "TEMP", "TMP", "TMPDIR",
            "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "LANG", "LC_ALL")
    return {key: os.environ[key] for key in keep if key in os.environ}


def attest(c, item, archive: Path):
    gh = shutil.which("gh")
    require(gh and Path(gh).is_absolute(), "缺少支持 release verify-asset 的 GitHub CLI，无法核验来源。")
    check = subprocess.run([gh, "release", "verify-asset", item["tag"], str(archive), "--repo", c["repository"]],
                           env=dict(clean_env(), GH_PROMPT_DISABLED="1", GH_HOST="github.com"),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           cwd=archive.parent, timeout=45, check=False)
    require(check.returncode == 0, "GitHub Release 来源证明验证失败，保留原安装。")


def unpack_verified(c, item, folder: Path):
    validate(c, item)
    folder.mkdir(mode=0o700)
    metadata_file = folder / "release.json"
    metadata_file.write_bytes(fetch(release_base(c, item["version"]) + "/release.json"))
    require(read_json(metadata_file) == item, "发布清单与稳定索引不匹配。")
    attest(c, item, metadata_file)
    archive = folder / f"{SKILL}-{item['version']}.zip"
    raw = fetch(item["zip_url"], item["size"])
    require(len(raw) == item["size"] and hashlib.sha256(raw).hexdigest() == item["sha256"],
            "下载包长度或 SHA-256 校验失败。")
    archive.write_bytes(raw)
    attest(c, item, archive)
    package = folder / "skill"
    package.mkdir()
    total = 0
    seen = set()
    digests = {}
    with zipfile.ZipFile(archive) as bundle:
        require(0 < len(bundle.infolist()) <= 256)
        for entry in bundle.infolist():
            name = entry.filename
            require(name == "scripts/" or name in item["files"])
            require(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR))
            require(name.lower() not in seen)
            seen.add(name.lower())
            if entry.is_dir():
                continue
            total += entry.file_size
            require(total <= MAX_PACKAGE * 3)
            dest = package / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                data = bundle.read(entry)
                digests[name] = hashlib.sha256(data).hexdigest()
                out.write(data)
    require(digests == item.get("files"), "发布清单与解压内容不一致。")
    packed = trust(package)
    match(item, packed)
    require(packed["version"] == item["version"])
    lines = (package / "SKILL.md").read_text(encoding="utf-8").splitlines()
    require(lines and lines[0] == "---" and "---" in lines[1:])
    metadata = "\n".join(lines[1:lines.index("---", 1)])
    for key, value in (("version", item["version"]), ("slug", c["slug"]), ("name", c["slug"])):
        require(len(re.findall(rf"^{key}:", metadata, re.MULTILINE)) == 1)
        require(re.search(rf"^{key}:[ \t]*['\"]?{re.escape(value)}['\"]?[ \t]*$", metadata, re.MULTILINE))
    return package
