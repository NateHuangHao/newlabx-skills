#!/usr/bin/env python3
"""NewLabX static web hosting CLI (Python standard library only, Python >= 3.9).

Commands: login / logout / upload / exists / url / delete / update.
It talks to the NewLabX hosting API:

* GET    <base>/api/hosting/exists?path=<logical path>
* POST   <base>/api/hosting/upload            (multipart/form-data)
* POST   <base>/api/hosting/delta             (multipart/form-data)
* DELETE <base>/api/hosting/item?path=<logical path>

See docs/static-hosting.md in the NewLabX repository for the full protocol.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import stat
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import hosting_update

VERSION = "1.1.0"
DEFAULT_BASE_URL = "https://newlabx.com"
KEY_ENV = "NEWLABX_HOSTING_KEY"
URL_ENV = "NEWLABX_HOSTING_URL"
KEYRING_SERVICE = "newlabx-hosting"
KEYRING_USERNAME = "api-key"

MAX_SINGLE_FILE_BYTES = 20 * 1024 * 1024
MAX_DIRECTORY_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_BYTES = 60 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 2000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_PATH_LENGTH = 300
MAX_PATH_SEGMENTS = 12
MAX_SEGMENT_LENGTH = 100
FORBIDDEN_PATH_CHARS = set('/\\:*?"<>|#%&')

EXIT_BY_STATUS = {401: 3, 404: 4, 409: 5, 415: 6, 413: 7}
UPLOAD_HINT = "提示：首次打开链接需输入上传时使用的同一密钥，验证通过后由浏览器 Cookie 记住。"


class CliError(Exception):
    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.hint = ""


class UsageError(CliError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 2)


class ApiError(CliError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message, EXIT_BY_STATUS.get(status, 1))
        self.status = status
        self.code = code


# --------------------------------------------------------------------------- config / credentials


def config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "newlabx-hosting"


def config_path() -> Path:
    return config_dir() / "config.json"


def credentials_path() -> Path:
    return config_dir() / "credentials.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(path.parent), 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    try:
        os.chmod(str(path), 0o600)
    except OSError:
        pass


def _keyring() -> Any:
    try:
        import keyring  # type: ignore
    except (ImportError, OSError, RuntimeError):
        return None
    return keyring


def _system_key(operation: str, *args: str) -> tuple[bool, str | None]:
    """Never log backend errors: third-party keyrings may include credentials."""
    try:
        backend = _keyring()
        if backend is not None:
            value = getattr(backend, operation)(KEYRING_SERVICE, KEYRING_USERNAME, *args)
            return True, value
    except Exception:  # noqa: BLE001 - plugins raise platform-specific exceptions
        return False, None
    return False, None


@contextmanager
def _credential_lock():
    try:
        with hosting_update.locked(config_dir()):
            yield
    except hosting_update.UpdateError:
        raise CliError("另一进程正在更改登录状态，请稍后重试。") from None


def save_key(key: str, base_url: str | None = None) -> str:
    """Select one backend and bind the saved credential to the verified URL."""
    address = normalize_base_url(base_url) if base_url else resolve_base_url(None)
    with _credential_lock():
        config = _read_json(config_path())
        # A crash or failed write must never pair the new key with the old URL.
        _write_private_json(config_path(), {**config, "credential_backend": "updating"})
        saved, _ = _system_key("set_password", key)
        if saved:
            _remove_file_key()
            backend = "keyring"
        else:
            creds = _read_json(credentials_path())
            creds["api_key"] = key
            _write_private_json(credentials_path(), creds)
            backend = "file"
        _write_private_json(config_path(), {**config, "base_url": address, "credential_backend": backend,
                                            "credential_generation": uuid.uuid4().hex})
        return backend


def load_key(base_url: str | None = None) -> str | None:
    env = os.environ.get(KEY_ENV, "").strip()
    if env:
        return env
    config = _read_json(config_path())
    if config_path().exists() and not isinstance(config.get("base_url"), str):
        return None
    address = normalize_base_url(config.get("base_url", DEFAULT_BASE_URL))
    if base_url and normalize_base_url(base_url) != address:
        return None
    backend = config.get("credential_backend")
    # A 1.0.0 installation has no backend marker. Keep its lookup order.
    value = None
    if backend in (None, "keyring"):
        _, value = _system_key("get_password")
    if backend in (None, "file") and not (isinstance(value, str) and value.strip()):
        value = _read_json(credentials_path()).get("api_key")
    # Re-read the generation in case another process switched accounts while
    # the keyring was prompting. Regular commands never need a writable home.
    if isinstance(value, str) and value.strip() and _read_json(config_path()) == config:
        return value.strip()
    return None


def remove_key() -> None:
    with _credential_lock():
        config = _read_json(config_path())
        # Stop using saved values immediately, even if the OS vault is locked.
        _write_private_json(config_path(), {**config, "credential_backend": "logging-out"})
        deleted, _ = _system_key("delete_password")
        _remove_file_key()
        if not deleted and (config.get("credential_backend") in ("keyring", "logging-out", "updating")
                            or _keyring() is not None):
            readable, remaining = _system_key("get_password")
            if not readable or remaining:
                raise CliError("已停用本机登录，无法确认系统凭据已删除。请解锁凭据库后重试退出。")
        _write_private_json(config_path(), {**config, "credential_backend": "signed-out"})


def _remove_file_key() -> None:
    path = credentials_path()
    try:
        creds = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except ValueError:
        raise CliError("本机凭据文件无法解析，请检查后重试。") from None
    if not isinstance(creds, dict):
        raise CliError("本机凭据文件格式无效，请检查后重试。")
    if "api_key" in creds:
        creds.pop("api_key", None)
        if creds:
            _write_private_json(path, creds)
        else:
            path.unlink(missing_ok=True)


def normalize_base_url(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(text)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or
                parsed.username is not None or parsed.query or parsed.fragment or parsed.port == 0):
            raise ValueError
    except ValueError:
        raise UsageError("服务地址不合法，请使用不含凭据的 HTTP 或 HTTPS 地址。") from None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def resolve_base_url(cli_value: str | None) -> str:
    if cli_value:
        return normalize_base_url(cli_value)
    env = os.environ.get(URL_ENV, "").strip()
    if env:
        return normalize_base_url(env)
    saved = _read_json(config_path()).get("base_url")
    if isinstance(saved, str) and saved.strip():
        return normalize_base_url(saved)
    return DEFAULT_BASE_URL


# --------------------------------------------------------------------------- path validation


def clean_logical_path(raw: str) -> str:
    path = (raw or "").strip().strip("/")
    if not path:
        raise UsageError("路径不能为空。")
    if len(path) > MAX_PATH_LENGTH:
        raise UsageError("路径过长：总长不能超过 300 个字符。")
    segments = path.split("/")
    if len(segments) > MAX_PATH_SEGMENTS:
        raise UsageError("路径层级过深：最多 12 层。")
    for segment in segments:
        if not 1 <= len(segment) <= MAX_SEGMENT_LENGTH:
            raise UsageError("路径不合法：每段需为 1-100 个字符。")
        if segment in (".", "..") or segment.startswith((".", "_")):
            raise UsageError("路径不合法：每段不能以 . 或 _ 开头，也不能是 . 或 ..。")
        if segment.endswith((".", " ")):
            raise UsageError("路径不合法：每段不能以 . 或空格结尾。")
        for char in segment:
            if char in FORBIDDEN_PATH_CHARS or ord(char) < 32 or ord(char) == 127:
                raise UsageError("路径不合法：不能包含 / \\ : * ? \" < > | # % & 及控制字符。")
    return path


def clean_remote_dir(raw: str | None) -> str:
    if raw is None:
        return ""
    return clean_logical_path(raw) if raw.strip() else ""


# --------------------------------------------------------------------------- HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never a valid API reply. Do not forward credentials or re-submit."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(
    method: str,
    url: str,
    key: str,
    *,
    body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = 300.0,
) -> tuple[int, bytes]:
    headers = {
        "Authorization": f"Bearer {key}",
        "User-Agent": f"newlabx-hosting-cli/{VERSION}",
        "Accept": "application/json",
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            # Bounded read() does not raise IncompleteRead on an early EOF.
            # A truncated probe must never authorize a legacy full upload.
            lengths = response.headers.get_all("Content-Length")
            if (len(raw) > MAX_RESPONSE_BYTES or response.status != 200
                    or (lengths and lengths != [str(len(raw))])):
                raise CliError("服务端响应异常，请检查服务地址和已发布版本。")
            return response.status, raw
    except urllib.error.HTTPError as exc:
        code, message = "HTTP_ERROR", f"HTTP {exc.code}"
        try:
            payload = json.loads(exc.read(65536).decode("utf-8"))
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            payload = None
        finally:
            exc.close()
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                code = str(error.get("code") or code)
                message = str(error.get("message") or message)
            elif isinstance(payload.get("detail"), str):
                message = payload["detail"]
        if exc.code == 413 and code == "HTTP_ERROR":
            code, message = "REQUEST_TOO_LARGE", "请求体超过网关限制，请减小上传包或联系管理员。"
        raise ApiError(exc.code, code.replace(key, "***"), message.replace(key, "***")) from exc
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        reason = str(getattr(exc, "reason", exc)).replace(key, "***")
        raise CliError(f"网络请求失败：{reason}", 1) from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _parse_json(raw: bytes, context: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise CliError(f"服务端返回了无法解析的响应（{context}）。", 1) from exc
    if not isinstance(payload, dict):
        raise CliError(f"服务端返回了意外的响应格式（{context}）。", 1)
    return payload


def api_exists(base_url: str, key: str, path: str) -> dict[str, Any]:
    url = f"{base_url}/api/hosting/exists?path={urllib.parse.quote(path, safe='')}"
    _, raw = _request("GET", url, key)
    return _parse_json(raw, "exists")


def api_delete(base_url: str, key: str, path: str) -> dict[str, Any]:
    url = f"{base_url}/api/hosting/item?path={urllib.parse.quote(path, safe='')}"
    _, raw = _request("DELETE", url, key)
    return _parse_json(raw, "delete")


def _encode_multipart(
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[bytes, str]:
    boundary = "----newlabx-hosting-" + secrets.token_hex(12)
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        parts.extend((value.encode("utf-8"), b"\r\n"))
    for field, filename, data, content_type in files:
        safe_name = filename.replace("\\", "_").replace('"', "_").replace("\r", "").replace("\n", "")
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{safe_name}"\r\nContent-Type: {content_type}\r\n\r\n'
            ).encode()
        )
        parts.extend((data, b"\r\n"))
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _valid_target(reply: dict[str, Any], path: str, *, exists: bool) -> bool:
    if "error" in reply or reply.get("path") != path or type(reply.get("size")) is not int or reply["size"] < 0:
        return False
    if not exists:
        return (reply["size"] == 0 and reply.get("kind") == "" and
                reply.get("preview_url") == "" and reply.get("content_type") == "")
    if reply.get("kind") not in ("file", "directory") or not isinstance(reply.get("content_type"), str):
        return False
    url = reply.get("preview_url")
    if not isinstance(url, str) or not reply["content_type"]:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        return parsed.scheme in ("http", "https") and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def _negotiate(base_url: str, key: str, path: str) -> dict[str, Any]:
    """Only a complete, valid legacy exists reply authorizes a full upload."""
    query = urllib.parse.urlencode({"path": path, "manifest": 1})
    try:
        _, raw = _request("GET", f"{base_url}/api/hosting/exists?{query}", key)
        info = _parse_json(raw, "exists")
    except CliError as exc:
        exc.hint = "尚未上传。请核对服务地址、鉴权与服务状态后重新比对。"
        raise
    invalid = CliError("服务端返回的上传协议或文件清单不完整，已停止上传，请检查服务端版本。")
    exists = info.get("exists")
    if type(exists) is not bool or not _valid_target(info, path, exists=exists):
        raise invalid
    if set(info) == {"path", "exists", "kind", "size", "content_type", "preview_url"}:
        return info
    files = info.get("files")
    if (info.get("protocol") != "delta-v1" or not isinstance(info.get("revision"), str)
            or not info["revision"].strip() or not isinstance(files, dict)):
        raise invalid
    for name, meta in files.items():
        if (not name or name.startswith("/") or "\\" in name or ".." in name.split("/")
                or not isinstance(meta, dict) or set(meta) != {"size", "sha256"}
                or type(meta["size"]) is not int or meta["size"] < 0
                or not isinstance(meta["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", meta["sha256"])):
            raise invalid
    # Replacing a legacy tree or file may explicitly require sending all content.
    if files and (info["kind"] != "directory" or sum(entry["size"] for entry in files.values()) != info["size"]):
        raise invalid
    return info


def _upload(
    base_url: str,
    key: str,
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
    *,
    kind: str,
    size: int,
) -> dict[str, Any]:
    delta = "base_revision" in fields
    endpoint = "delta" if delta else "upload"
    body, content_type = _encode_multipart(fields, files)
    try:
        _, raw = _request("POST", f"{base_url}/api/hosting/{endpoint}", key, body=body,
                          content_type=content_type, timeout=600.0)
        result = _parse_json(raw, endpoint)
        if (not _valid_target(result, fields["path"], exists=True)
                or result["kind"] != kind or result["size"] != size):
            raise CliError("服务端未返回可核实的上传结果。")
        if delta:
            stats = result.get("stats")
            if (not isinstance(result.get("revision"), str) or not result["revision"]
                    or not isinstance(stats, dict)
                    or any(type(stats.get(name)) is not int or stats[name] < 0
                           for name in ("added", "modified", "deleted", "skipped", "changed_bytes"))):
                raise CliError("服务端未返回完整的增量结果。")
            stats["request_bytes"] = len(body)
            stats["archive_bytes"] = sum(len(data) for field, _, data, _ in files if field == "archive")
            stats["metadata_bytes"] = len(body) - stats["archive_bytes"]
        return result
    except CliError as exc:
        if isinstance(exc, ApiError) and exc.status == 409:
            exc.hint = "请先查询远端版本和路径，重新比对后再提交。"
        elif not isinstance(exc, ApiError) or exc.status >= 500:
            exc.hint = "发布结果未知，请先核对远端内容。客户端未自动重发。"
            if delta:
                exc.hint += f" 请求编号 {fields['request_id']}"
        raise


# --------------------------------------------------------------------------- upload helpers


def _linked(st: os.stat_result) -> bool:
    # Windows junctions can escape the source directory just like symlinks.
    return stat.S_ISLNK(st.st_mode) or (
        os.name == "nt" and bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _signature(st: os.stat_result) -> tuple[int, ...]:
    # Windows lstat and fstat can report different creation/change times
    # for the same open file. These fields guard the read, not the diff.
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _read_file(path: Path, expected: tuple[int, ...]) -> bytes:
    with path.open("rb") as stream:
        st = os.fstat(stream.fileno())
        if st.st_size > MAX_SINGLE_FILE_BYTES:
            raise CliError(f"单个文件不能超过 20MB：{path.name}", 7)
        if not stat.S_ISREG(st.st_mode) or _signature(st) != expected:
            raise CliError("本地文件在扫描后已改变，请重新上传。")
        data = stream.read(st.st_size + 1)
        if len(data) != st.st_size or _signature(os.fstat(stream.fileno())) != expected:
            raise CliError("本地文件在读取期间已改变，请重新上传。")
    return data


def _inventory(source: Path, path: str) -> dict[str, tuple[int, ...]]:
    # os.walk normally ignores unreadable directories. Treating them as empty
    # could silently delete live files on an overwrite.
    def fail(error: OSError) -> None:
        raise error

    states = {}
    total = 0
    for root, dirs, names in os.walk(source, onerror=fail, followlinks=False):
        directory = Path(root)
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and
                         not _linked((directory / name).lstat()))
        for name in sorted(names):
            if name.startswith("."):
                continue
            full = directory / name
            st = full.lstat()
            if _linked(st) or not stat.S_ISREG(st.st_mode):
                continue
            relative = full.relative_to(source).as_posix()
            target = f"{path}/{relative}"
            if len(target) > MAX_PATH_LENGTH or len(target.split("/")) > MAX_PATH_SEGMENTS:
                raise UsageError(f"目标路径与相对路径合计不能超过 300 字符、12 层：{relative}")
            if st.st_size > MAX_SINGLE_FILE_BYTES:
                raise CliError(f"单个文件不能超过 20MB：{relative}", 7)
            total += st.st_size
            if total > MAX_DIRECTORY_BYTES:
                raise CliError("目录总大小不能超过 100MB。", 7)
            states[relative] = _signature(st)
            if len(states) > MAX_ARCHIVE_ENTRIES:
                raise CliError("目录条目数量不能超过 2000。", 7)
    if "index.html" not in states:
        raise UsageError("目录的根目录必须包含 index.html。")
    return states


def _upload_directory(source: Path, path: str, base_url: str, key: str, overwrite: bool) -> dict[str, Any]:
    states = _inventory(source, path)
    info = _negotiate(base_url, key, path)
    if info["exists"] and not overwrite:
        raise ApiError(409, "TARGET_EXISTS", f"目标已存在：{path}。如需覆盖请使用 --overwrite。")
    old = info.get("files", {})
    target: dict[str, dict[str, Any]] = {}
    changed = 0
    total = 0
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, expected in states.items():
            # Hash exactly the bytes used for packing. No second open between
            # the comparison and addfile, including equal-length modifications.
            data = _read_file(source / name, expected)
            total += len(data)
            target[name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            if target[name] == old.get(name):
                continue
            changed += 1
            member = tarfile.TarInfo(name=name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    # A generator can rewrite a file while preserving both size and mtime.
    # Recheck all content, including files for which no bytes will be sent.
    for name, expected in states.items():
        digest = hashlib.sha256(_read_file(source / name, expected)).hexdigest()
        if digest != target[name]["sha256"]:
            raise CliError("本地文件在打包期间已改变，请重新上传。")
    if _inventory(source, path) != states:
        raise CliError("本地目录在打包期间已改变，请重新上传。")
    packed = buffer.getvalue()
    if len(packed) > MAX_ARCHIVE_BYTES:
        raise CliError("目录压缩包不能超过 60MB。", 7)
    fields = {"path": path, "overwrite": "1" if overwrite else "0"}
    files = []
    if "protocol" in info:
        if target == old:
            return {
                **{name: info[name] for name in ("path", "kind", "size", "content_type", "preview_url", "revision")},
                "stats": {"added": 0, "modified": 0, "deleted": 0, "skipped": len(target),
                          "changed_bytes": 0, "request_bytes": 0, "archive_bytes": 0, "metadata_bytes": 0},
            }
        fields.update(base_revision=info["revision"], request_id=uuid.uuid4().hex)
        manifest = json.dumps({"files": target}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        files.append(("manifest", "manifest.json", manifest, "application/json"))
    else:
        fields.update(kind="directory")
    if changed:
        files.append(("archive", "site.tar.gz", packed, "application/gzip"))
    return _upload(base_url, key, fields, files, kind="directory", size=total)


# --------------------------------------------------------------------------- commands


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _require_key(base_url: str) -> str:
    key = load_key(base_url)
    if not key:
        raise CliError(
            "尚未配置访问密钥：请先执行 login [--url URL]，或设置环境变量 NEWLABX_HOSTING_KEY。",
            3,
        )
    return key


def cmd_login(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    if args.key_stdin:
        key = sys.stdin.readline().strip()
    else:
        key = getpass.getpass("请输入静态托管密钥: ").strip()
    if not key:
        raise UsageError("密钥不能为空。")
    # Probe the exists endpoint: a 200 proves both the URL and the key work.
    api_exists(base_url, key, "login-probe")
    backend = save_key(key, base_url)
    if as_json:
        _print_json({"ok": True, "base_url": base_url, "stored_in": backend})
    else:
        print(f"登录成功：已保存服务地址 {base_url} 与访问密钥，可开始使用 upload / exists / url / delete。")
    return 0


def cmd_logout(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    remove_key()
    if as_json:
        _print_json({"ok": True})
    else:
        print("已退出登录并删除本机保存的密钥（环境变量 NEWLABX_HOSTING_KEY 不受影响）。")
    return 0


def _upload_result(args: argparse.Namespace, result: dict[str, Any]) -> int:
    if args.json:
        _print_json(result)
    else:
        print(f"上传成功：{result.get('kind')} {result.get('path')}")
        print(f"path: {result.get('path')}")
        print(f"kind: {result.get('kind')}")
        print(f"size: {result.get('size')} bytes")
        print(f"content_type: {result.get('content_type')}")
        print(f"preview_url: {result.get('preview_url')}")
        if "stats" in result:
            stats = result["stats"]
            print(f"新增 {stats['added']}，修改 {stats['modified']}，删除 {stats['deleted']}，"
                  f"跳过 {stats['skipped']}")
            print(f"变化文件原始大小 {stats['changed_bytes']} bytes，"
                  f"压缩包 {stats['archive_bytes']} bytes，清单及表单开销 {stats['metadata_bytes']} bytes，"
                  f"上传请求体 {stats['request_bytes']} bytes")
        print(UPLOAD_HINT)
    return 0


def cmd_upload(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    key = _require_key(base_url)
    local = Path(args.source).expanduser()
    if not local.exists():
        raise UsageError(f"本地路径不存在：{args.source}")
    source_stat = local.lstat()
    if _linked(source_stat):
        raise UsageError("上传源不能是符号链接或目录联接。")
    target_dir = clean_remote_dir(args.dir)
    overwrite = "1" if args.overwrite else "0"

    if local.is_file():
        name = local.name
        if name.startswith("."):
            raise UsageError("不能上传隐藏文件。")
        target_path = clean_logical_path(f"{target_dir}/{name}" if target_dir else name)
        data = _read_file(local, _signature(source_stat))
        result = _upload(
            base_url, key,
            {"path": target_path, "kind": "file", "overwrite": overwrite},
            [("file", name, data, "application/octet-stream")], kind="file", size=len(data),
        )
        return _upload_result(args, result)

    if not local.is_dir():
        raise UsageError(f"不支持的本地路径类型：{args.source}")
    if not target_dir:
        local_name = local.resolve().name
        if not local_name or local_name.startswith("."):
            raise UsageError("无法从目录名推断远程路径，请使用 --dir 指定。")
        target_path = clean_logical_path(local_name)
    else:
        target_path = target_dir
    result = _upload_directory(local, target_path, base_url, key, args.overwrite)
    return _upload_result(args, result)


def cmd_exists(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    key = _require_key(base_url)
    path = clean_logical_path(args.path)
    result = api_exists(base_url, key, path)
    if args.json:
        _print_json(result)
    elif result.get("exists"):
        print(f"path: {result.get('path')}")
        print(f"kind: {result.get('kind')}")
        print(f"size: {result.get('size')} bytes")
        print(f"content_type: {result.get('content_type')}")
        print(f"preview_url: {result.get('preview_url')}")
    else:
        print(f"目标不存在：{result.get('path', path)}")
    return 0 if result.get("exists") else 4


def cmd_url(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    key = _require_key(base_url)
    path = clean_logical_path(args.path)
    result = api_exists(base_url, key, path)
    if args.json:
        _print_json(result)
    elif result.get("exists"):
        print(result.get("preview_url", ""))
    else:
        print(f"目标不存在：{result.get('path', path)}")
    return 0 if result.get("exists") else 4


def cmd_delete(args: argparse.Namespace, base_url: str, as_json: bool) -> int:
    key = _require_key(base_url)
    path = clean_logical_path(args.path)
    info = api_exists(base_url, key, path)
    if not info.get("exists"):
        raise ApiError(404, "NOT_FOUND", f"目标不存在：{path}")
    if info.get("kind") == "directory" and not args.yes:
        if sys.stdin.isatty():
            answer = input(f"确认删除目录 {path} 及其全部文件？[y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                if args.json:
                    _print_json({"ok": False, "cancelled": True, "path": path})
                else:
                    print("已取消。")
                return 0
        else:
            raise UsageError("删除目录需要确认：非交互终端请添加 --yes 参数。")
    result = api_delete(base_url, key, path)
    if args.json:
        _print_json(result)
    else:
        print(f"已删除：{result.get('path')}（{result.get('kind')}，移除 {result.get('removed')} 个对象）")
    return 0


# --------------------------------------------------------------------------- entrypoint


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hosting_cli.py",
        description="NewLabX 静态网页托管 CLI：上传/查询/删除静态页面并返回需密钥访问的公开链接。",
    )
    parser.add_argument("--base-url", default=None, help="NewLabX 服务地址（默认 https://newlabx.com）")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="校验并保存访问密钥与服务地址")
    login.add_argument("--url", default=None, help="NewLabX 服务地址（覆盖 --base-url 与环境变量）")
    login.add_argument("--base-url", dest="base_url_sub", default=None, help="同 --url")
    login.add_argument("--key-stdin", action="store_true", help="从标准输入读取密钥（否则交互式隐藏输入）")
    login.add_argument("--json", action="store_true")

    logout = sub.add_parser("logout", help="删除本机保存的访问密钥")
    logout.add_argument("--base-url", dest="base_url_sub", default=None)
    logout.add_argument("--json", action="store_true")

    upload = sub.add_parser("upload", help="上传单个 HTML/资源文件或整个静态页面目录")
    upload.add_argument("source", help="本地文件或目录路径")
    upload.add_argument("--dir", default=None, help="远程逻辑目录/路径（文件会放在该目录下，目录上传则作为目标路径）")
    upload.add_argument("--overwrite", action="store_true", help="覆盖已存在的目标")
    upload.add_argument("--base-url", dest="base_url_sub", default=None)
    upload.add_argument("--json", action="store_true")

    exists = sub.add_parser("exists", help="查询目标是否存在")
    exists.add_argument("path", help="远程逻辑路径")
    exists.add_argument("--base-url", dest="base_url_sub", default=None)
    exists.add_argument("--json", action="store_true")

    url = sub.add_parser("url", help="输出目标的 preview_url")
    url.add_argument("path", help="远程逻辑路径")
    url.add_argument("--base-url", dest="base_url_sub", default=None)
    url.add_argument("--json", action="store_true")

    delete = sub.add_parser("delete", help="删除单个文件或整个目录")
    delete.add_argument("path", help="远程逻辑路径")
    delete.add_argument("--yes", action="store_true", help="确认删除目录")
    delete.add_argument("--base-url", dest="base_url_sub", default=None)
    delete.add_argument("--json", action="store_true")
    hosting_update.add_commands(sub)
    return parser


def _effective_base_url(args: argparse.Namespace) -> str:
    if getattr(args, "url", None):
        return normalize_base_url(args.url)
    cli = getattr(args, "base_url_sub", None) or getattr(args, "base_url", None)
    return resolve_base_url(cli)


HANDLERS = {
    "login": cmd_login,
    "logout": cmd_logout,
    "upload": cmd_upload,
    "exists": cmd_exists,
    "url": cmd_url,
    "delete": cmd_delete,
}


def _emit_error(error: CliError, as_json: bool) -> None:
    status = error.status if isinstance(error, ApiError) else None
    code = error.code if isinstance(error, ApiError) else "CLI_ERROR"
    if as_json:
        payload = {"error": {"status": status, "code": code, "message": error.message}}
        if error.hint:
            payload["error"]["hint"] = error.hint
        print(json.dumps(payload, ensure_ascii=False))
    else:
        prefix = f"HTTP {status} {code}: " if status is not None else ""
        print(prefix + error.message, file=sys.stderr)
        if error.hint:
            print(error.hint, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    try:
        if getattr(args, "update_command", False):
            return hosting_update.run(args, VERSION, config_dir())
        base_url = _effective_base_url(args)
        status = HANDLERS[args.command](args, base_url, as_json)
        if status == 0:
            # notify handles its own errors. A missing home directory must
            # not change the outcome of a successful publish either.
            with suppress(OSError, RuntimeError):
                hosting_update.notify(VERSION, config_dir(), as_json)
        return status
    except CliError as error:
        _emit_error(error, as_json)
        return error.exit_code
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1
    except OSError as exc:
        _emit_error(CliError(f"本地文件操作失败：{exc.strerror or '请检查文件及权限'}。"), as_json)
        return 1


if __name__ == "__main__":
    sys.exit(main())
