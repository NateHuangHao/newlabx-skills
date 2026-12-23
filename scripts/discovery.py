"""Read skill contents as inert files, with the same policy in a checkout and a Git tree."""

import io
import os
import re
import stat
import subprocess
import unicodedata
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
MAX_FILES = 512
_DOCUMENTS = {".md", ".txt", ".json", ".toml", ".yaml", ".yml", ".csv", ".tsv"}
_IMAGES = {
    ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"), ".webp": (b"RIFF",),
}
_ALLOWED = {
    "scripts": _DOCUMENTS | {".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".bash", ".ps1"},
    "references": _DOCUMENTS,
    "assets": _DOCUMENTS | set(_IMAGES),
}
_CACHES = {"__pycache__", "node_modules", "cache", "venv", "dist", "build", "coverage"}
_SENSITIVE = re.compile(
    rb"skh_[a-zA-Z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[\w]{20,}|LTAI[\w]{14,}"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}"
    rb"""|(?i:\b(?:NEWLABX_HOSTING_KEY|SKILLHUB_TOKEN|GITHUB_TOKEN|API_KEY|ACCESS_TOKEN|PASSWORD)"""
    rb"""["']?\s*[:=]\s*["']?[\w/+.=-]{8,})"""
)


class Blocked(RuntimeError):
    """Errors safe to print in CI, containing no secrets or subprocess output."""


def check(ok, reason):
    if not ok:
        raise Blocked(reason)


def frontmatter(raw):
    """Support flat, single-line metadata only. Do not resolve YAML tags or aliases."""
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise Blocked("Invalid UTF-8 in SKILL.md") from None
    check(lines and lines[0] == "---" and "---" in lines[1:], "Invalid SKILL.md")
    end = lines.index("---", 1)
    check(any(line.strip() for line in lines[end + 1:]), "Missing skill instructions")
    fields = {}
    allowed = {"name", "slug", "version", "displayName", "license", "summary", "description",
               "homepage", "tags", "iconUrl"}
    for line in lines[1:end]:
        if not line.strip() or line.startswith("#"):
            continue
        key, _, value = line.partition(":")
        check(key in allowed and key not in fields and value.startswith(" "), "Invalid or repeated field")
        value = value.strip()
        if value.startswith(("'", '"')):
            check(len(value) >= 2 and value[-1] == value[0] and value[0] not in value[1:-1]
                  and "\\" not in value, "Ambiguous quoted value")
            value = value[1:-1]
        else:
            check(not value.startswith(("#", "!", "|", ">", "&", "*", "{", "%", "@", "\x60"))
                  and " #" not in value and ": " not in value
                  and (key == "tags" or not value.startswith("[")), "Unsupported metadata syntax")
        check(value.strip() and value.lower() not in {"null", "~"} and "\0" not in value,
              "Empty metadata field")
        fields[key] = value
    return fields


def is_windows_device(part):
    """Apply the same rule on Linux runners and Windows clients, including AUX .txt."""
    stem = unicodedata.normalize("NFKC", part).partition(".")[0].rstrip(" ").casefold()
    return re.fullmatch(r"con|prn|aux|nul|com\d|lpt\d", stem) is not None


def validate_paths(files, pinned=None):
    check(0 < len(files) <= MAX_FILES and sum(map(len, files.values())) <= MAX_BYTES,
          "Incomplete or oversized skill")
    if pinned is not None:
        check(set(files) == pinned, "Unexpected static hosting files")
        return
    seen = {}
    for name in files:
        if name == "SKILL.md":
            continue
        parts = name.split("/")
        check(len(parts) > 1 and parts[0] in _ALLOWED and len(name.encode()) <= 240
              and Path(name).suffix.lower() in _ALLOWED[parts[0]], "Unexpected file in skill")
        for i, part in enumerate(parts):
            # Check every component, including common parents of otherwise different files.
            check(unicodedata.normalize("NFKC", part) == part
                  and re.fullmatch(r"[\w-][\w. -]*", part) and not part.endswith((".", " "))
                  and not part.startswith("-") and part.casefold() not in _CACHES
                  and not is_windows_device(part),
                  "Unsafe skill path")
            prefix = "/".join(parts[:i + 1])
            entry = (prefix, i == len(parts) - 1)
            check(seen.setdefault(prefix.casefold(), entry) == entry, "Conflicting skill paths")
        stem = parts[-1].split(".")[0].casefold()
        check(stem not in {"credentials", "secrets", "passwords", "id_rsa", "id_ed25519", "token", "env"},
              "Private file in skill")


def validate_contents(files):
    for name, data in files.items():
        check(not _SENSITIVE.search(data), "Sensitive material detected in skill")
        suffix = Path(name).suffix.lower()
        if suffix in _IMAGES:
            check(data.startswith(_IMAGES[suffix]) and (suffix != ".webp" or data[8:12] == b"WEBP"),
                  "Unexpected image format")
            continue
        check(b"\0" not in data and not data.startswith(b"version https://git-lfs.github.com/spec/"),
              "Unexpected binary or Git LFS pointer")
        try:
            source = data.decode("utf-8")
            if suffix == ".py":
                compile(source, name, "exec", dont_inherit=True)
        except (UnicodeError, SyntaxError, ValueError):
            raise Blocked("Invalid text or script in skill") from None


def check_path(path):
    attrs = getattr(path.lstat(), "st_file_attributes", 0)
    check(not path.is_symlink() and not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT,
          "No links or junctions in skill")


def read_workspace(base):
    check(base.is_dir(), "Missing skill directory")
    check_path(base.parent)
    files, total = {}, 0
    pending = [base]
    while pending:
        folder = pending.pop()
        check_path(folder)
        for path in folder.iterdir():
            check_path(path)
            if path.is_dir():
                pending.append(path)
                continue
            if "__pycache__" in path.parts and path.suffix == ".pyc":
                # A local import may create ignored bytecode. Git blobs never get this exception.
                continue
            total += path.stat().st_size
            check(path.is_file() and len(files) < MAX_FILES and total <= MAX_BYTES,
                  "Unexpected or oversized file")
            files[path.relative_to(base).as_posix()] = path.read_bytes()
    return files


def read_tree(root, commit, skill):
    """Read exact tracked bytes without checkout, filters, submodules or attribute expansion."""
    check(re.fullmatch(r"[0-9a-f]{40}", commit), "Expected a full commit SHA")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "SystemRoot") if k in os.environ}

    def git(*args, data=b""):
        result = subprocess.run(["git", "--no-replace-objects", *args], cwd=root, env=env,
                                input=data, capture_output=True, timeout=45, check=False)
        check(result.returncode == 0, "Cannot read skill from commit")
        return result.stdout

    check(git("cat-file", "-t", commit).strip() == b"commit", "Expected a commit object")
    folders = git("ls-tree", "-z", "--name-only", f"{commit}:skills").split(b"\0")
    check([p for p in folders if p.lower() == skill.encode()] == [skill.encode()],
          "Missing or ambiguous skill directory")
    tree = git("ls-tree", "-rzl", f"{commit}:skills/{skill}")
    blobs, total = {}, 0
    for row in tree.rstrip(b"\0").split(b"\0"):
        header, _, path = row.partition(b"\t")
        check(path and len(blobs) < MAX_FILES, "Missing files or too many entries")
        mode, kind, oid, size = header.split()
        check(mode in (b"100644", b"100755") and kind == b"blob" and size.isdigit(),
              "Non-regular Git entry")
        total += int(size)
        check(total <= MAX_BYTES, "Oversized skill")
        try:
            name = path.decode("utf-8")
        except UnicodeError:
            raise Blocked("Invalid Git path") from None
        check(name not in blobs, "Duplicate Git path")
        blobs[name] = (oid, int(size))
    query = b"".join(oid + b"\n" for oid, _ in blobs.values())
    batch = io.BytesIO(git("cat-file", "--batch", data=query))
    files = {}
    for name, (oid, size) in blobs.items():
        check(batch.readline().split() == [oid, b"blob", str(size).encode()], "Git blob mismatch")
        files[name] = batch.read(size)
        check(batch.read(1) == b"\n", "Truncated Git blob")
    check(not batch.read(1), "Unexpected Git object")
    return files
