"""Optional release discovery. Checking never installs a package."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import hosting_update_source as releases
from hosting_update_source import UpdateError, require

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400


def add_commands(sub):
    cmd = sub.add_parser("update", help="检查团队稳定版，管理提醒或在授权后升级")
    cmd.set_defaults(update_command=True)
    group = cmd.add_mutually_exclusive_group()
    for flag in ("check", "install", "later", "disable", "enable"):
        group.add_argument("--" + flag, action="store_true")
    group.add_argument("--skip", metavar="VERSION")
    for flag in ("migrate", "rollback", "verify"):
        group.add_argument("--" + flag, type=Path, metavar="ABS_DIR")
    cmd.add_argument("--yes", action="store_true", help="明确授权指定操作")
    cmd.add_argument("--accept-source", metavar="OWNER/REPO@ID", help="确认迁移到指定发布源")
    cmd.add_argument("--target-version", metavar="VERSION", help="确认目标版本")
    cmd.add_argument("--json", action="store_true")


@contextmanager
def locked(folder):
    """Kernel lock, released on process exit. Never wait behind another worker."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "lock").open("a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UpdateError("另一个更新进程正在处理此安装。") from None
        yield


def write_json(path, obj):
    fd, tmp = tempfile.mkstemp(prefix=".newlabx-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _cache(folder, name):
    try:
        return releases.read_json(folder / name)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UpdateError):
        # If consent settings are unreadable, never silently opt back in.
        return {"disabled": True} if name == "preferences.json" else {}


def _settings(config_dir):
    digest = hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()
    return config_dir / "updates" / digest


def _spawn():
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen([sys.executable, "-E", "-s", "-B", str(Path(__file__).resolve()), "check-cache"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=releases.clean_env(), **kwargs)


def _remember(folder, c):
    cache = folder / "release.json"
    try:
        item = releases.lookup(c)
    except Exception:
        # A revoked or mismatched index must not leave a cached recommendation.
        with locked(folder):
            cache.unlink(missing_ok=True)
        raise
    with locked(folder):
        write_json(cache, item)
    return item


def _summary(item):
    return {key: item[key] for key in ("version", "release_notes", "published_at", "compatibility")}


def notify(current, config_dir, json_mode=False):
    """Fast path only reads cached metadata. Never let updates break hosting."""
    if os.getenv("NEWLABX_HOSTING_NO_UPDATE_CHECK") == "1":
        return
    try:
        c = releases.trust(ROOT)
        require(current == c["version"])
        folder = _settings(config_dir)
        now = time.time()
        with locked(folder):
            prefs = _cache(folder, "preferences.json")
            if prefs.get("disabled"):
                return
            clock = _cache(folder, "clock.json")
            if now - clock.get("last", 0) >= DAY:
                write_json(folder / "clock.json", {"last": now})
                _spawn()
            item = releases.validate(c, _cache(folder, "release.json"))
            if (json_mode or releases.version(item["version"]) <= releases.version(current)
                    or prefs.get("skip") == item["version"] or prefs.get("later", 0) > now):
                return
            notes = ascii_safe(item["release_notes"])[:240]
            print(f"NewLabX 静态托管 {current} → {item['version']}  {notes}\n"
                  "可选择升级、稍后提醒、跳过此版本或关闭检查。当前操作不受影响。",
                  file=sys.stderr)
    except releases.UPDATE_ERRORS:
        return


def ascii_safe(value):
    return "".join(char if char.isprintable() else " " for char in value)


def _execute(args, current, config_dir):
    folder = _settings(config_dir)
    if args.skip or args.later or args.enable or args.disable:
        with locked(folder):
            prefs = _cache(folder, "preferences.json")
            if args.skip:
                releases.version(args.skip)
                prefs["skip"] = args.skip
            elif args.later:
                prefs["later"] = int(time.time()) + DAY
            else:
                prefs["disabled"] = args.disable
            write_json(folder / "preferences.json", prefs)
        return {"updated_preferences": prefs}
    if args.rollback or args.verify or args.install or args.migrate:
        import hosting_update_install
        return hosting_update_install.manage(ROOT, current, args)
    c = releases.trust(ROOT)
    require(c["version"] == current)
    latest = _remember(folder, c)
    return {"current": current, **_summary(latest), "source": releases.source(c),
            "available": releases.version(latest["version"]) > releases.version(current)}


def run(args, current, config_dir):
    try:
        result = _execute(args, current, config_dir)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            for key, value in result.items():
                print(f"{key}: {ascii_safe(str(value))}")
        return 0
    except releases.UPDATE_ERRORS as exc:
        reason = str(exc) if isinstance(exc, UpdateError) else "更新操作异常，请检查来源、网络与目录权限后重试。"
        if args.json:
            print(json.dumps({"error": {"code": "UPDATE_ERROR", "message": reason}}, ensure_ascii=False))
        else:
            print(reason, file=sys.stderr)
        return 1


if __name__ == "__main__" and sys.argv[1:] == ["check-cache"]:
    from hosting_cli import config_dir
    folder = _settings(config_dir())
    if not _cache(folder, "preferences.json").get("disabled"):
        _remember(folder, releases.trust(ROOT))
