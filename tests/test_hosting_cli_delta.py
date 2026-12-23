"""Exercise the shipped CLI against a loopback-only server with recorded requests."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills/newlabx-static-hosting/scripts/hosting_cli.py"
with patch.object(sys, "path", [str(CLI.parent), *sys.path]):
    import hosting_cli

TEST_KEY = "test-only-no-real-credentials"
TARGET = "samples/网站 A"
PREVIEW = "https://preview.example/h/samples/%E7%BD%91%E7%AB%99%20A/"


def manifest(files):
    return {
        name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in files.items()
    }


def summary(files):
    return {
        "path": TARGET,
        "kind": "directory",
        "content_type": "text/html; charset=utf-8",
        "size": sum(len(data) for data in files.values()),
        "preview_url": PREVIEW,
    }


def exists(files=None, *, delta=True):
    info = {"exists": files is not None, **summary(files or {})}
    if files is None:
        info.update(kind="", content_type="", preview_url="")
    if delta:
        info.update(protocol="delta-v1", files=manifest(files or {}), revision="r1" if files else "0")
    return info


def receipt(before, after):
    changed = {name for name in after if before.get(name) != after[name]}
    stats = {
        "added": len(after.keys() - before.keys()),
        "deleted": len(before.keys() - after.keys()),
        "modified": len(changed & before.keys()),
        "skipped": len(after.keys() - changed),
        "changed_bytes": sum(len(after[name]) for name in changed),
    }
    return {**summary(after), "stats": stats, "revision": "r2"}


def read_parts(content_type, data):
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = BytesParser(policy=policy.default).parsebytes(header + data)
    fields = {}
    blobs = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="Content-Disposition")
        body = part.get_payload(decode=True)
        if part.get_filename():
            blobs[name] = (part.get_filename(), part.get_content_type(), body)
        else:
            fields[name] = body.decode()
    return fields, blobs


def unpack(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        return {m.name: archive.extractfile(m).read() for m in archive}


class Recorder(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _respond(self, reply):
        status, result = reply
        data = result if isinstance(result, bytes) else json.dumps(result).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/other")
        self.send_header("Content-Length", str(len(data) + self.server.extra_length))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.probes.append((urlsplit(self.path), self.headers.get("Authorization")))
        if self.server.on_probe:
            self.server.on_probe()
        self._respond(self.server.probe_reply)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path, self.headers["Content-Type"], data))
        if self.server.upload_reply is None:
            self.close_connection = True  # request accepted but receipt lost
            return
        self._respond(self.server.upload_reply)


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        cls.base = f"http://127.0.0.1:{cls.http.server_port}"
        cls.worker = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.worker.join()
        cls.http.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = self.root / "site"
        self.site.mkdir()
        self.http.probes = []
        self.http.posts = []
        self.http.probe_reply = (200, exists())
        self.http.upload_reply = (500, {})
        self.http.on_probe = None
        self.http.extra_length = 0

    def cli(self, *args, exit_code=0):
        env = {
            **{name: os.environ[name] for name in ("PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP")
               if name in os.environ},
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root),
            "APPDATA": str(self.root),
            "NEWLABX_HOSTING_KEY": TEST_KEY,
            "NEWLABX_HOSTING_NO_UPDATE_CHECK": "1",
            "NEWLABX_HOSTING_URL": self.base,
            "NO_PROXY": "*",
            "PYTHONUTF8": "1",
        }
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), *args],
            env=env, cwd=self.root, capture_output=True, encoding="utf-8", timeout=60, check=False,
        )
        self.assertNotIn(TEST_KEY, result.stdout + result.stderr)
        self.assertEqual(result.returncode, exit_code, (result.stderr, result.stdout))
        if "--json" in args:
            return json.loads(result.stdout)
        return result.stdout

    def upload(self, *, exit_code=0, overwrite=True, as_json=True):
        args = ["upload", str(self.site), "--dir", TARGET]
        if overwrite:
            args.append("--overwrite")
        if as_json:
            args.append("--json")
        return self.cli(*args, exit_code=exit_code)

    def write_files(self, files):
        for name, data in files.items():
            path = self.site / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)

    def single_post(self, endpoint):
        self.assertEqual(len(self.http.posts), 1)
        path, content_type, raw = self.http.posts[0]
        self.assertEqual(path, "/api/hosting/" + endpoint)
        return read_parts(content_type, raw)

    def check_delta(self, before, after, *, overwrite=True, as_json=True):
        self.http.probe_reply = (200, exists(before))
        expected = receipt(before or {}, after)
        self.http.upload_reply = (200, expected)
        result = self.upload(overwrite=overwrite, as_json=as_json)
        self.assertEqual(len(self.http.probes), 1)
        url, auth = self.http.probes[0]
        self.assertEqual(url.path, "/api/hosting/exists")
        self.assertEqual(parse_qs(url.query), {"path": [TARGET], "manifest": ["1"]})
        self.assertEqual(auth, "Bearer " + TEST_KEY)
        fields, blobs = self.single_post("delta")
        self.assertEqual(fields["path"], TARGET)
        self.assertEqual(fields["overwrite"], "1" if overwrite else "0")
        self.assertEqual(fields["base_revision"], "r1" if before else "0")
        self.assertRegex(fields["request_id"], "^[a-f0-9]{32}$")
        name, mime, raw = blobs["manifest"]
        self.assertEqual((name, mime), ("manifest.json", "application/json"))
        self.assertEqual(json.loads(raw), {"files": manifest(after)})
        changed = {name: data for name, data in after.items() if (before or {}).get(name) != data}
        if changed:
            self.assertEqual(set(blobs), {"manifest", "archive"})
            self.assertEqual(blobs["archive"][1], "application/gzip")
            self.assertEqual(unpack(blobs["archive"][2]), changed)
        else:
            self.assertEqual(set(blobs), {"manifest"})
        counts = expected["stats"]
        counts["request_bytes"] = len(self.http.posts[0][2])
        counts["archive_bytes"] = len(blobs["archive"][2]) if changed else 0
        counts["metadata_bytes"] = counts["request_bytes"] - counts["archive_bytes"]
        if as_json:
            self.assertEqual(result, expected)
        else:
            for label, key in (("新增", "added"), ("修改", "modified"), ("删除", "deleted"),
                               ("跳过", "skipped"), ("变化文件原始大小", "changed_bytes"),
                               ("压缩包", "archive_bytes"), ("清单及表单开销", "metadata_bytes"),
                               ("上传请求体", "request_bytes")):
                self.assertIn(f"{label} {counts[key]}", result)

    def test_one_equal_size_change_among_1079_files(self):
        old = {"index.html": b"old", **{f"assets/{i}.js": b"x" for i in range(1078)}}
        self.write_files(old)
        index = self.site / "index.html"
        ts = index.stat().st_mtime_ns
        index.write_bytes(b"new")
        os.utime(index, ns=(ts, ts))
        self.check_delta(old, {**old, "index.html": b"new"})

    def test_first_upload_and_private_paths(self):
        files = {"index.html": b"root", "_next/app.js": b"x", "manifest.json": b"{}", "子目录/空 格.txt": b""}
        self.write_files({**files, ".env": b"hidden", ".git/file.html": b"hidden"})
        self.check_delta(None, files, overwrite=False)

    def test_three_additions(self):
        old = {"index.html": b"site"}
        new = {**old, "a.js": b"", "b.css": b"*{}", "c.json": b"{}"}
        self.write_files(new)
        self.check_delta(old, new)

    def test_delete_only_no_archive(self):
        new = {"index.html": b"home"}
        old = {**new, "a.js": b"a", "b.js": b"b"}
        self.write_files(new)
        self.check_delta(old, new)

    def test_rename(self):
        old = {"index.html": b"home", "old.txt": b"same"}
        new = {"index.html": b"home", "new.txt": b"same"}
        self.write_files(new)
        self.check_delta(old, new)

    def test_mixed_change_and_text_stats(self):
        old = {"index.html": b"old", "main.css": b"css", "stale.txt": b"txt"}
        new = {"index.html": b"new", "main.css": b"css", "new.txt": b""}
        self.write_files(new)
        self.check_delta(old, new, as_json=False)

    def test_no_change_and_zero_bytes_skip_post_only_if_authorized(self):
        files = {"index.html": b""}
        self.write_files(files)
        self.http.probe_reply = (200, exists(files))
        conflict = self.upload(overwrite=False, exit_code=5)
        self.assertEqual(conflict["error"]["code"], "TARGET_EXISTS")
        result = self.upload()
        self.assertEqual(result["revision"], "r1")
        self.assertEqual(result["preview_url"], PREVIEW)
        self.assertEqual(result["stats"], {
            "added": 0, "modified": 0, "deleted": 0, "skipped": 1,
            "changed_bytes": 0, "archive_bytes": 0, "metadata_bytes": 0, "request_bytes": 0,
        })
        self.assertEqual(self.http.posts, [])

    def test_legacy_exists_allows_one_full_upload(self):
        new = {"index.html": b"new", "a.js": b"ok"}
        self.write_files(new)
        self.http.probe_reply = (200, exists({"index.html": b"old"}, delta=False))
        self.http.upload_reply = (200, summary(new))
        self.assertEqual(self.upload(), summary(new))
        fields, blobs = self.single_post("upload")
        self.assertEqual(fields, {"path": TARGET, "kind": "directory", "overwrite": "1"})
        self.assertEqual(set(blobs), {"archive"})
        self.assertEqual(unpack(blobs["archive"][2]), new)

    def test_replacing_a_single_file_requires_full_content(self):
        files = {"index.html": b"x"}
        self.write_files(files)
        self.http.probe_reply = (200, {**exists({}), "kind": "file", "size": 17})
        self.http.upload_reply = (200, receipt({}, files))
        self.upload()
        _, blobs = self.single_post("delta")
        self.assertEqual(unpack(blobs["archive"][2]), files)

    def test_no_legacy_fallback_on_http_error_or_unrecognized_reply(self):
        self.write_files({"index.html": b"ok"})
        for status, reply, code in [
            (401, {"error": {"code": "INVALID_KEY", "message": "wrong key"}}, 3),
            (503, {"error": {"code": "UNAVAILABLE", "message": "unavailable"}}, 1),
            (302, b"", 1), (200, b"{", 1), (200, {"exists": False}, 1),
            (200, b'{"exists":true,' + json.dumps(exists(delta=False)).encode()[1:], 1),
            (200, {**exists(), "error": {"code": "UNAVAILABLE"}}, 1),
            (200, {**exists(), "protocol": "future"}, 1),
            (200, {**exists(), "revision": ""}, 1),
            (200, {**exists(), "files": []}, 1),
            (200, {**exists(), "path": "another"}, 1),
            (200, {**exists(delta=False), "files": {}}, 1),
            (200, {**exists(delta=False), "kind": "file"}, 1),
            (200, {**exists({"bad": b""}), "files": {"bad": {"size": 0, "sha256": "bad"}}}, 1),
        ]:
            with self.subTest(status=status, payload=reply):
                self.http.probes.clear()
                self.http.probe_reply = (status, reply)
                result = self.upload(exit_code=code)
                self.assertTrue(result["error"]["message"])
                self.assertEqual(len(self.http.probes), 1)
                self.assertFalse(self.http.posts)

    def test_truncated_legacy_probe_cannot_enable_fallback(self):
        self.write_files({"index.html": b"ok"})
        self.http.probe_reply = (200, exists(delta=False))
        self.http.extra_length = 4
        result = self.upload(exit_code=1)
        self.assertIn("尚未上传", result["error"]["hint"])
        self.assertFalse(self.http.posts)

    def test_typed_413_preserves_code_and_redacts_echoed_credentials(self):
        self.write_files({"index.html": b"ok"})
        self.http.upload_reply = (413, {"error": {"code": "TOO_LARGE", "message": "limit " + TEST_KEY}})
        result = self.upload(exit_code=7)
        self.assertEqual(result["error"]["code"], "TOO_LARGE")
        self.assertEqual(result["error"]["message"], "limit ***")
        self.single_post("delta")

    def test_unknown_commit_result_is_not_replayed(self):
        self.write_files({"index.html": b"ok"})
        for reply in (None, (503, b"Unavailable"), (200, b""), (200, summary({"index.html": b"ok"}))):
            with self.subTest(reply=reply):
                self.http.posts.clear()
                self.http.upload_reply = reply
                result = self.upload(exit_code=1)
                fields, _ = self.single_post("delta")
                self.assertIn(fields["request_id"], result["error"]["hint"])

    def test_gateway_and_revision_conflict(self):
        self.write_files({"index.html": b"ok"})
        self.http.upload_reply = (413, b"<html>Too Large</html>")
        self.assertEqual(self.upload(exit_code=7)["error"]["code"], "REQUEST_TOO_LARGE")
        self.single_post("delta")
        self.http.posts.clear()
        self.http.upload_reply = (409, {"error": {"code": "REVISION_CONFLICT", "message": "conflict"}})
        reply = self.upload(exit_code=5)
        self.assertEqual(reply["error"]["code"], "REVISION_CONFLICT")
        self.assertIn("重新比对", reply["error"]["hint"])
        self.single_post("delta")

    def test_local_mutation_aborts_without_submitting(self):
        self.write_files({"index.html": b"ok"})
        self.http.on_probe = lambda: self.write_files({"unseen.txt": b"file added during scan"})
        result = self.upload(exit_code=1)
        self.assertIn("重新上传", result["error"]["message"])
        self.assertFalse(self.http.posts)

    def test_mutation_during_packing_with_same_mtime_and_size(self):
        self.write_files({"index.html": b"old"})
        index = self.site / "index.html"
        ts = index.stat().st_mtime_ns
        original = tarfile.TarFile.addfile

        def pack_then_change(archive, member, data):
            original(archive, member, data)
            index.write_bytes(b"new")
            os.utime(index, ns=(ts, ts))

        changed = patch.object(tarfile.TarFile, "addfile", pack_then_change)
        local = patch.dict(os.environ, {"NO_PROXY": "*"})
        with changed, local, self.assertRaisesRegex(hosting_cli.CliError, "打包期间"):
            hosting_cli._upload_directory(self.site, TARGET, self.base, TEST_KEY, True)
        self.assertFalse(self.http.posts)

    def test_probe_timeout_stops_after_one_attempt(self):
        self.write_files({"index.html": b"ok"})
        timeout = patch("urllib.request.OpenerDirector.open", side_effect=TimeoutError)
        with timeout as send, self.assertRaises(hosting_cli.CliError) as caught:
            hosting_cli._upload_directory(self.site, TARGET, self.base, TEST_KEY, True)
        self.assertIn("尚未上传", caught.exception.hint)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[0].method, "GET")

    def test_old_single_file_upload_and_pure_url_output(self):
        self.write_files({"page.html": b"html"})
        self.http.upload_reply = (200, {
            "kind": "file", "path": "page.html", "size": 4,
            "content_type": "text/html", "preview_url": self.base + "/h/page.html",
        })
        response = self.cli("upload", str(self.site / "page.html"), "--json")
        self.assertEqual(response["kind"], "file")
        self.assertEqual(self.http.probes, [])
        fields, blobs = self.single_post("upload")
        self.assertEqual(fields["kind"], "file")
        self.assertEqual(blobs["file"][2], b"html")
        self.http.probe_reply = (200, exists({"index.html": b"ok"}, delta=False))
        self.assertEqual(self.cli("url", TARGET), PREVIEW + "\n")
        self.assertEqual(self.cli("--version"), "1.1.0\n")

    def test_missing_index_or_oversize_stops_before_http(self):
        self.assertIn("index.html", self.upload(exit_code=2)["error"]["message"])
        with (self.site / "index.html").open("wb") as stream:
            stream.truncate(20 * 1024 * 1024 + 1)
        self.upload(exit_code=7)
        self.assertFalse(self.http.probes)
        self.assertFalse(self.http.posts)

    def test_login_switch_keeps_stale_keyring_value_out_of_new_service(self):
        previous = "https://previous.invalid"
        env = patch.dict(os.environ, {"NEWLABX_HOSTING_KEY": "", "NEWLABX_HOSTING_URL": "",
                                      "NEWLABX_HOSTING_NO_UPDATE_CHECK": "1"})
        with env, patch.object(hosting_cli, "config_dir", return_value=self.root), \
                patch.object(hosting_cli, "_keyring") as keyring, \
                patch.object(hosting_cli, "api_exists", return_value=exists({"index.html": b"ok"})) as query, \
                patch.object(sys, "stdin", io.StringIO(TEST_KEY + "\n")), \
                patch.object(sys, "stdout", io.StringIO()) as stdout:
            hosting_cli._write_private_json(hosting_cli.config_path(), {"base_url": previous})
            backend = keyring.return_value
            backend.get_password.return_value = "old-fixture"
            self.assertEqual(hosting_cli.load_key(previous), "old-fixture")
            backend.set_password.side_effect = RuntimeError("locked")
            self.assertEqual(hosting_cli.main(["login", "--url", self.base, "--key-stdin", "--json"]), 0)
            self.assertEqual(json.loads(stdout.getvalue())["stored_in"], "file")
            self.assertNotIn(TEST_KEY, stdout.getvalue())
            self.assertEqual(hosting_cli.main(["exists", TARGET, "--json"]), 0)
            query.assert_called_with(self.base, TEST_KEY, TARGET)
            self.assertIsNone(hosting_cli.load_key(previous))
            self.assertEqual(backend.get_password.call_count, 1)

    def test_interrupted_login_never_reuses_new_key_on_previous_service(self):
        previous = "https://previous.invalid"
        write = hosting_cli._write_private_json

        def fail_final_commit(path, record):
            if record.get("credential_backend") == "keyring":
                raise PermissionError
            write(path, record)

        with patch.dict(os.environ, {"NEWLABX_HOSTING_KEY": ""}), \
                patch.object(hosting_cli, "config_dir", return_value=self.root), \
                patch.object(hosting_cli, "_keyring") as keyring, \
                patch.object(hosting_cli, "_write_private_json", side_effect=fail_final_commit):
            write(hosting_cli.config_path(), {"base_url": previous})
            keyring.return_value.get_password.return_value = TEST_KEY
            with self.assertRaises(PermissionError):
                hosting_cli.save_key(TEST_KEY, self.base)
            self.assertIsNone(hosting_cli.load_key(previous))
            self.assertIsNone(hosting_cli.load_key(self.base))

    def test_failed_logout_is_reported_and_disables_saved_credentials(self):
        env = patch.dict(os.environ, {"NEWLABX_HOSTING_KEY": "", "NEWLABX_HOSTING_URL": ""})
        with env, patch.object(hosting_cli, "config_dir", return_value=self.root), \
                patch.object(hosting_cli, "_keyring") as keyring, \
                patch.object(sys, "stdout", io.StringIO()) as stdout:
            backend = keyring.return_value
            backend.get_password.return_value = TEST_KEY
            backend.delete_password.side_effect = RuntimeError(TEST_KEY)
            hosting_cli.save_key(TEST_KEY, self.base)
            self.assertEqual(hosting_cli.main(["logout", "--json"]), 1)
            self.assertEqual(json.loads(stdout.getvalue())["error"]["code"], "CLI_ERROR")
            self.assertNotIn(TEST_KEY, stdout.getvalue())
            self.assertIsNone(hosting_cli.load_key(self.base))
            backend.delete_password.side_effect = None
            hosting_cli.remove_key()
            self.assertIsNone(hosting_cli.load_key(self.base))

    def test_keyring_failure_uses_file_then_clears_fallback_on_recovery(self):
        folder = patch.object(hosting_cli, "config_dir", return_value=self.root)
        env = patch.dict(os.environ, {"NEWLABX_HOSTING_KEY": ""})
        with folder, env, patch.object(hosting_cli, "_keyring") as keyring:
            backend = keyring.return_value
            backend.set_password.side_effect = RuntimeError(TEST_KEY)
            backend.get_password.side_effect = RuntimeError(TEST_KEY)
            self.assertEqual(hosting_cli.save_key(TEST_KEY), "file")
            self.assertEqual(hosting_cli.load_key(), TEST_KEY)
            backend.set_password.side_effect = None
            backend.get_password.side_effect = None
            backend.get_password.return_value = TEST_KEY
            self.assertEqual(hosting_cli.save_key(TEST_KEY), "keyring")
            self.assertFalse(hosting_cli.credentials_path().exists())
            self.assertEqual(hosting_cli.load_key(), TEST_KEY)
            hosting_cli.remove_key()
            backend.delete_password.assert_called_once_with(hosting_cli.KEYRING_SERVICE, hosting_cli.KEYRING_USERNAME)


if __name__ == "__main__":
    unittest.main()
