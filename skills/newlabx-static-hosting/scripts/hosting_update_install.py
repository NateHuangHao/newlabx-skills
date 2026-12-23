"""Explicit in-place upgrade or opt-in switch to the team's direct Release.

Directory handoff and rollback use same-volume renames. The durable journal
sits outside the host's scanned skills tree. It never stores login secrets.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import hosting_update_source as releases
from hosting_update import locked, write_json
from hosting_update_source import LEGACY, SKILL, UpdateError, require

# Known 1.0.0 package, normalized LF. An unknown package must be reviewed manually.
LEGACY_FILES = {
    "config.example.json": "f932c9cbf6bc630e7c5fecaab86e5c09c2debb33db0479bc5c23c5c2682aa46f",
    "SKILL.md": "9ec2aac20b97ad54adc38182e8e91f8b8a28ec4e8c5dde2ac40ff2072607db05",
    "scripts/hosting_cli.py": "22790361baa3c3ddafa10a2c806b7c5d4fc6b5ec24ccd7bfc0e7aec3c4ea5b9e",
}
LEGACY_OWNER_ID = "870785"
LOCKFILE = ".skills_store_lock.json"


def _location(path):
    require(path.is_absolute() and path.resolve() == path and not path.is_symlink(),
            "请指定所选技能的真实绝对路径，不支持符号链接。")
    base = path.parent.parent if path.parent.name.startswith("@") else path.parent
    require(base.name == "skills" and base.is_dir() and not (base.parent / ".git").exists(),
            "仅允许处理实际 skills 目录下的安装，不可修改源码仓库。")
    return base


def _files(root):
    require(root.is_dir() and not root.is_symlink())
    result = {}
    for entry in root.rglob("*"):
        require(not entry.is_symlink() and not (getattr(entry.lstat(), "st_file_attributes", 0) & 1024),
                "技能目录含符号链接或重解析点，停止替换。")
        if entry.is_dir():
            continue
        rel = entry.relative_to(root)
        if ("__pycache__" in rel.parts and entry.suffix == ".pyc") or rel.as_posix() == "_meta.json":
            continue
        require(entry.is_file() and entry.stat().st_size <= releases.MAX_PACKAGE)
        result[rel.as_posix()] = hashlib.sha256(entry.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return result


def _check_cli(path, wanted):
    active = releases.trust(path)
    require(active["version"] == wanted)
    result = subprocess.run([sys.executable, "-E", "-s", "-B", str(path / "scripts" / "hosting_cli.py"), "--version"],
                            cwd=path, env=releases.clean_env(), timeout=15, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    require(result.returncode == 0 and result.stdout.strip() == wanted.encode("ascii"),
            "CLI 版本自检失败。")
    return active


def _store(base):
    path = base / LOCKFILE
    require(not path.is_symlink())
    if not path.exists():
        return {"skills": {}}
    data = releases.read_json(path)
    require(isinstance(data.get("skills"), dict), "SkillHub 安装记录无效。")
    return data


def _verify_owner(record, metadata, selected, canonical):
    """Check available numeric identities separately from the display slug."""
    namespace = record.get("namespace", {})
    ids = {str(data[field]) for data in (namespace, record) for field in ("ownerId", "userId")
           if field in data}
    if canonical == LEGACY:
        ids.add(LEGACY_OWNER_ID)
    elif metadata is not None:
        require(record.get("source") == "community", "缺少技能商店的安装记录，已保留原安装。")
        # SkillHub CLI 2026.8.5 stores handles in the lockfile and only puts
        # ownerId in _meta.json. Match it to the first protected store receipt.
        if not ids:
            c = releases.trust(selected)
            url = c["update_url"].rsplit("/", 1)[0] + "/marketplace.json"
            proof = releases.as_dict(releases.fetch(url))
            item = str(proof.get("item_id", ""))
            require(proof.get("publisher") == c["publisher"] and proof.get("slug") == c["slug"]
                    and item.isascii() and item.isdecimal() and int(item) > 0
                    and all(not val or str(val) == item for val in
                            (c["skill_id"], record.get("skillId"), metadata.get("skillId"), namespace.get("skillId"))),
                    "无法从团队发布记录核实技能条目，已保留原安装。")
            ids.add(str(proof.get("account_id")))
    if metadata is not None:
        ids.add(str(metadata.get("ownerId")))
    require(len(ids) <= 1 and all(value.isascii() and value.isdecimal() and int(value) > 0 for value in ids)
            and (canonical == LEGACY or LEGACY_OWNER_ID not in ids),
            "发布者编号与商店记录不一致，已保留原安装。")
    if canonical != LEGACY:
        expected = releases.trust(selected)["skill_id"]
        item_ids = {str(row["skillId"]) for row in (metadata or {}, record, namespace) if "skillId" in row}
        if expected:
            item_ids.add(str(expected))
        require(len(item_ids) <= 1 and all(value.isascii() and value.isdecimal() for value in item_ids),
                "技能条目编号与发布配置不一致，已保留原安装。")


def _entry(base, selected, canonical, expected):
    """Resolve the exact key installed by SkillHub, never use fuzzy slug matches."""
    owner, slug = canonical[1:].split("/")
    path = selected / "_meta.json"
    metadata = releases.read_json(path) if path.exists() else None
    if metadata is not None:
        require(metadata.get("slug") == slug and metadata.get("version") == expected,
                "技能商店元数据与所选技能不一致，拒绝替换。")
    found = []
    for key, item in _store(base)["skills"].items():
        require(isinstance(item, dict))
        recorded = item.get("installDir") or item.get("targetDir") or key
        directory = (base / recorded).resolve()
        require(key != canonical or directory == selected, "安装记录指向另一份副本，请核对安装路径。")
        if directory == selected:
            namespace = item.get("namespace", {})
            require(key == canonical and item.get("version") == expected
                    and item.get("source") in ("community", "github-release")
                    and item.get("publicSlug", slug) == slug and item.get("internalSlug", slug) == slug
                    and isinstance(namespace, dict) and namespace.get("handle", owner) == owner
                    and namespace.get("canonicalName", canonical) == canonical
                    and namespace.get("publicSlug", slug) == slug
                    and (selected.parent.name == "@" + owner or
                         (namespace.get("handle") == owner and namespace.get("canonicalName") == canonical)),
                    "安装来源或版本不一致，已保留原安装。")
            found.append(item)
    require(len(found) <= 1)
    record = found[0] if found else None
    if metadata is not None or record is not None:
        _verify_owner(record or {}, metadata, selected, canonical)
    return record


def _record_change(base, journal, undo=False):
    key = journal["key"]
    before, after = journal["before"], journal["after"]
    if undo:
        before, after = after, before
    data = _store(base)
    rows = data["skills"]
    if rows.get(key) == after:
        return
    require(rows.get(key) == before, "安装记录已变更，无法安全覆盖。")
    if after is None:
        rows.pop(key, None)
    else:
        rows[key] = after
    return data


def _update_record(base, journal, undo=False):
    data = _record_change(base, journal, undo)
    if data is not None:
        write_json(base / LOCKFILE, data)


def _rollback(base, old, state, journal, c):
    require(journal["old"] == str(old) and journal["status"] in ("replacing", "installed"))
    dest = Path(journal["path"])
    migration = journal["key"] == LEGACY
    key = LEGACY if migration else f"@{c['publisher']}/{c['slug']}"
    require(journal["repository"] == releases.source(c) and journal["key"] == key)
    require(old.name in ({SKILL} if migration else {SKILL, c["slug"]}))
    require(old.parent == base or old.parent.name == key.split("/")[0])
    require(_location(dest) == base and dest == (base / c["slug"] if migration else old))
    tx = journal["transaction"]
    require(len(tx) == 32 and tx.isalnum())
    backup = state / tx / "previous"
    require(backup.resolve() == backup)
    rejected = backup.parent / "rejected"
    # Check ownership before the first rename, then re-read just before writing
    # because an independent SkillHub process may have changed the lockfile.
    _record_change(base, journal, undo=True)
    moved_active = moved_backup = False
    try:
        if backup.exists():
            require(old == dest or not old.exists(), "旧路径已有其他安装，不能回退。")
            require(_files(backup) == journal["original"], "备份已修改，停止回退。")
            if dest.exists():
                require(_files(dest) == journal["installed"], "新安装已有修改，停止回退。")
                require(not rejected.exists() and not rejected.is_symlink())
                dest.rename(rejected)
                moved_active = True
            require(not old.exists() and not old.is_symlink())
            backup.rename(old)
            moved_backup = True
        require(_files(old) == journal["original"])
        _update_record(base, journal, undo=True)
    except BaseException:
        if moved_backup and not backup.exists():
            old.rename(backup)
        if moved_active and not dest.exists():
            rejected.rename(dest)
        raise
    journal["status"] = "restored"
    write_json(state / "record.json", journal)
    return {"status": "restored", "path": str(old), "reload_required": True}


def _switch(base, state, old, dest, package, item, key, entry, original):
    tx = uuid.uuid4().hex
    txn = state / tx
    txn.mkdir(mode=0o700)
    # A cross-publisher migration is a direct GitHub installation. Preserve ACE's
    # exact entry in the journal, never assign a fictitious store id to the team.
    after = None
    if entry and key != LEGACY:
        after = {**entry, "version": item["version"], "source": "github-release",
                 "zip_url": item["zip_url"], "update_url": item["update_url"]}
    journal = {
        "status": "replacing", "transaction": tx, "old": str(old), "path": str(dest),
        "original": original, "installed": _files(package), "key": key, "before": entry,
        "after": after, "version": item["version"], "repository": releases.source(item),
        "tag": item["tag"], "sha256": item["sha256"],
    }
    requiring_clean_copy = "本地安装有自定义修改或存在同名副本，已停止。"
    require(_files(old) == original and (dest == old or not dest.exists()), requiring_clean_copy)
    write_json(state / "record.json", journal)
    try:
        old.rename(txn / "previous")
        require(not dest.exists() and not dest.is_symlink(), requiring_clean_copy)
        package.rename(dest)
        _update_record(base, journal)
        _check_cli(dest, item["version"])
        journal["status"] = "installed"
        write_json(state / "record.json", journal)
    except BaseException as exc:
        try:
            _rollback(base, old, state, journal, item)
        except releases.UPDATE_ERRORS:
            raise UpdateError("切换中断，已保留备份。请从独立升级工具执行 update --rollback 原绝对路径 --yes。") from None
        if isinstance(exc, (KeyboardInterrupt, *releases.UPDATE_ERRORS)):
            raise UpdateError("切换失败，旧安装及记录已恢复。") from None
        raise
    return {"status": "installed", "version": item["version"], "path": str(dest),
            "source": releases.source(item), "rollback_path": str(old), "reload_required": True,
            "next": "重新加载客户端后，从新安装目录运行 --version 和 update --verify 新绝对路径。"}


def _install(old, dest, base, state, c, item, previous, key, entry, migration):
    with tempfile.TemporaryDirectory(dir=state) as tmp:
        if migration:
            original = LEGACY_FILES
        else:
            require(previous == c["version"])
            baseline = releases.lookup(c, previous)
            original = _files(releases.unpack_verified(c, baseline, Path(tmp) / "baseline"))
        require(_files(old) == original, "安装文件与受信版本不一致，请先保留和检查本地自定义修改。")
        package = releases.unpack_verified(c, item, Path(tmp) / "next")
        _check_cli(package, item["version"])
        # Do not install a withdrawn version even if it was available at download time.
        latest = releases.lookup(c)
        require((latest["tag"], latest["sha256"]) == (item["tag"], item["sha256"]),
                "下载期间稳定版已改变，请重新检查。")
        return _switch(base, state, old, dest, package, item, key, entry, original)


def manage(root, current, args):
    old = args.rollback or args.verify or args.migrate or root
    base = _location(old)
    if args.verify:
        require(root == old, "请从已选安装的 CLI 执行版本核对。")
        c = _check_cli(old, current)
        key = f"@{c['publisher']}/{c['slug']}"
        require(old.name in {SKILL, c["slug"]} and (old.parent == base or old.parent.name == "@" + c["publisher"]))
        entry = _entry(base, old, key, current)
        return {"path": str(old), "source": releases.source(c), "cli_version": current,
                "store_entry": key if entry else None,
                "host": "请核对客户端当前加载的入口与上述路径一致。"}
    state = base.parent / ".newlabx-hosting-updates" / hashlib.sha256(
        os.path.normcase(str(old)).encode()).hexdigest()
    require(state.resolve() == state)
    record = state / "record.json"
    c = releases.trust(root)
    require(current == c["version"])
    if args.rollback:
        require(args.yes, "回退需要明确授权 --yes。")
        with locked(state.parent):
            return _rollback(base, old, state, releases.read_json(record), c)
    migration = args.migrate is not None
    key = LEGACY if migration else f"@{c['publisher']}/{c['slug']}"
    require(old.name in ({SKILL} if migration else {SKILL, c["slug"]}))
    require(old.parent == base or old.parent.name == key.split("/")[0])
    dest = base / c["slug"] if migration else old
    require(dest.resolve() == dest and not dest.is_symlink())
    if migration:
        require(base not in root.parents, "请从技能目录之外的受信工具执行迁移。")
        require(dest != old)
    # Different copies under this client share the same store lockfile.
    with locked(state.parent):
        state.mkdir(mode=0o700, exist_ok=True)
        journal = releases.read_json(record) if record.exists() else {}
        require(journal.get("status") != "replacing", "检测到中断，请先运行 update --rollback 原绝对路径 --yes。")
        if migration and journal.get("status") == "installed" and not old.exists():
            match = releases.trust(dest)
            releases.match(c, match)
            _check_cli(dest, match["version"])
            return {"status": "already_migrated", "path": str(dest), "version": match["version"]}
        require(old.is_dir() and (old == dest or not dest.exists()), "来源不存在或目标已安装，请先核对路径。")
        if migration:
            require(_files(old) == LEGACY_FILES, "旧安装无法识别或文件已修改，已停止。")
        previous = "1.0.0" if migration else current
        entry = _entry(base, old, key, previous)
        if migration:
            require(not (base / ("@" + c["publisher"]) / c["slug"]).exists(),
                    "发现另一份团队安装，请先核对安装目录。")
        item = releases.lookup(c)
        if releases.version(item["version"]) <= releases.version(previous):
            return {"status": "up_to_date", "version": previous}
        if not args.yes:
            return {"status": "confirmation_required", "from": key if entry else f"local {previous}",
                    "to": releases.source(c), "publisher": f"@{c['publisher']}/{c['slug']}",
                    "target_version": item["version"], "old_path": str(old), "target_path": str(dest),
                    "rollback": "update --rollback 原绝对路径 --yes", "requires_source_consent": migration}
        if migration:
            require(args.accept_source == releases.source(c) and args.target_version == item["version"],
                    "换源需明确确认 --accept-source OWNER/REPO@ID 及 --target-version VERSION。")
        if args.target_version:
            require(args.target_version == item["version"], "稳定版与确认版本不符。")
        if os.name == "nt":
            cwd = Path.cwd().resolve()
            require(old != cwd and old not in cwd.parents,
                    "请在技能目录之外运行升级命令，以免 Windows 占用正在切换的目录。")
        return _install(old, dest, base, state, c, item, previous, key, entry, migration)
