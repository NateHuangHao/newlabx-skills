"""SkillHub CLI adapter. Keep the release credentials out of argv, logs and GitHub CLI."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from scripts.artifacts import Blocked, check, sha, unpack, version_number

HOST = "https://api.skillhub.cn"
CLI_VERSION = "2026.8.5"
CLI_URL = ("https://skillhub-1388575217.cos.ap-guangzhou.myqcloud.com/"
           f"install/skillhub-cli-{CLI_VERSION}.tar.gz")
CLI_SHA256 = "3bbe2ba15ada2eb7a94a2b760fead83be5f4164ab28a6c8b0944dbc539f7e236"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, *, token=None, optional=False):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    opener = urllib.request.build_opener(NoRedirect) if token else urllib.request.build_opener()
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=25) as r:
            data = r.read(8 * 1024 * 1024 + 1)
            check(len(data) <= 8 * 1024 * 1024, "SkillHub data exceeds size limit")
            return data
    except urllib.error.HTTPError as exc:
        if optional and exc.code == 404:
            return None
        raise Blocked(f"SkillHub lookup failed (HTTP {exc.code})") from None


def cli_files(folder):
    raw = fetch(CLI_URL)
    check(sha(raw) == CLI_SHA256, "Unexpected SkillHub CLI source digest")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for name in ("skills_store_cli.py", "skills_upgrade.py", "version.json", "metadata.json"):
            member = archive.getmember(f"cli/{name}")
            check(member.isfile(), "Unexpected CLI entry")
            (folder / name).write_bytes(archive.extractfile(member).read())
    check(json.loads((folder / "version.json").read_bytes())["version"] == CLI_VERSION,
          "Unexpected SkillHub CLI version")
    return folder / "skills_store_cli.py"


def publish(cli, skill, manifest, token=None):
    cmd = [sys.executable, "-B", str(cli), "--skip-self-upgrade", "publish", str(skill),
           "--json", "--host", HOST, "--changelog", manifest["release_notes"]]
    # Neither GitHub credentials nor an existing local login are available to the CLI.
    env = {"PATH": os.environ["PATH"], "HOME": str(cli.parent), "USERPROFILE": str(cli.parent),
           "PYTHONUTF8": "1"}
    if token:
        env["SKILLHUB_TOKEN"] = token
    else:
        cmd.append("--dry-run")
    proc = subprocess.run(cmd, check=False, env=env, cwd=cli.parent, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=90)
    check(proc.returncode == 0, "SkillHub CLI failed. Check approval and reconcile before retrying")
    return json.loads(proc.stdout)


def preflight(raw, manifest, directory):
    target = directory / "payload"
    unpack(raw, manifest["files"], target)
    cli = cli_files(directory)
    result = publish(cli, target, manifest)
    check(result.get("dryRun") and result["slug"] == manifest["slug"]
          and result["version"] == manifest["version"], "SkillHub dry-run failed")
    return cli, target


def _match_ids(expected, *values, required, message):
    """A matching alias cannot override another field with a different ID."""
    ids = [str(value) for value in values if value is not None]
    check((not required or ids) and all(
        value.isascii() and value.isdecimal() and value == str(expected) for value in ids
    ), message)


def account(token, cfg, account_id):
    info = json.loads(fetch(f"{HOST}/api/v1/auth/me", token=token))
    user = info.get("user", info)
    check(user.get("handle") == cfg["publisher"], "SkillHub publisher mismatch")
    _match_ids(account_id, user.get("id"), user.get("userId"),
               required=True, message="SkillHub publisher mismatch")


def _namespace(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,79}", value)
          and value.lower() not in ("auto", "user_3488f6a4"), "Invalid or reserved SkillHub namespace")
    return value


def _coordinates(data, slug, expected=""):
    """Treat an assigned namespace as a hint until the actual public package is checked."""
    names = [expected] if expected else []
    ns = data.get("namespace")
    if isinstance(ns, str):
        names.append(ns)
        ns = {}
    check(ns is None or isinstance(ns, dict), "Invalid SkillHub namespace")
    ns = ns or {}
    check(ns.get("publicSlug", slug) == slug, "Public slug mismatch")
    for value in (ns.get("handle"), data.get("namespaceHandle")):
        if value is not None:
            names.append(value)
    for canonical in (ns.get("canonicalName"), data.get("canonicalName")):
        if canonical is not None:
            check(isinstance(canonical, str) and canonical.startswith("@")
                  and canonical.partition("/")[2] == slug, "Unexpected SkillHub coordinate")
            names.append(canonical[1:].partition("/")[0])
    if data.get("publicUrl"):
        url = urllib.parse.urlsplit(data["publicUrl"])
        check(url.scheme == "https" and url.netloc == "skillhub.cn" and not url.query and not url.fragment,
              "Untrusted SkillHub receipt URL")
        parts = url.path.rstrip("/").split("/")
        check(len(parts) == 4 and parts[:2] == ["", "skills"] and parts[-1] == slug,
              "Unexpected SkillHub receipt path")
        names.append(parts[2])
    names = {_namespace(value) for value in names}
    check(len(names) <= 1, "SkillHub namespace conflict")
    return next(iter(names), "")


def listing(cfg, item_id, account_id, *, namespace=None, observed=None):
    """None keeps legacy same-handle lookup. Empty string is unscoped first-publish discovery."""
    slug, owner = cfg["slug"], cfg["publisher"]
    expected = owner if namespace is None else namespace
    query = "?namespace=" + _namespace(expected) if expected else ""
    data = fetch(f"{HOST}/api/v1/skills/{slug}{query}", optional=True)
    if data is None:
        return None
    check(item_id != "NEW", "SkillHub slug already in use or previous submission unresolved")
    detail = json.loads(data)
    actual = _coordinates(detail, slug, expected)
    internal = detail["skill"]["slug"]
    check(actual and detail["namespace"].get("canonicalName") == f"@{actual}/{slug}"
          and detail["owner"]["handle"] == owner
          and isinstance(internal, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}", internal)
          and internal != "newlabx-static-hosting"
          and (internal == slug or detail["namespace"].get("publicSlug") == slug),
          "SkillHub entry identity mismatch")
    skill = detail["skill"]
    latest = detail["latestVersion"]["version"]
    check(version_number(latest) <= version_number(cfg["version"]), "Newer marketplace release exists")
    # A new POST requires a live item ID. A readback can use the existing receipt
    # only after verifying the entire downloaded payload and its numeric owner.
    _match_ids(item_id, skill.get("skillId"), skill.get("id"), detail.get("skillId"), detail.get("id"),
               required=latest != cfg["version"], message="Missing or conflicting SkillHub entry ID")
    _match_ids(account_id, detail["owner"].get("id"), detail["owner"].get("userId"),
               detail.get("ownerId"), skill.get("ownerId"),
               required=False, message="SkillHub owner ID mismatch")
    if latest == cfg["version"]:
        args = urllib.parse.urlencode({"slug": slug, "namespace": actual, "version": latest})
        raw = fetch(f"{HOST}/api/v1/download?{args}")
        unpack(raw, cfg["files"], marketplace=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            check(z.namelist().count("_meta.json") == 1, "Missing unique marketplace record")
            meta = json.loads(z.read("_meta.json"))
            check(meta["slug"] in (slug, internal) and meta["version"] == latest
                  and str(meta["ownerId"]) == account_id, "Downloaded publisher metadata mismatch")
            _match_ids(item_id, meta.get("skillId"), required=False, message="Downloaded skill ID mismatch")
    if observed is not None:
        observed.update(namespace=actual, internal_slug=internal)
    return latest


def submit(manifest, raw, records, env, *, reconcile=False):
    """Reserve a single submission before the network call. Never replay an ambiguous write."""
    m = manifest
    owner, slug, version = m["publisher"], m["slug"], m["version"]
    account_id, configured_id = env["SKILLHUB_ACCOUNT_ID"], env["SKILLHUB_ITEM_ID"]
    check(re.fullmatch(r"[1-9][0-9]*", account_id) and account_id != "870785"
          and (configured_id == "NEW" or re.fullmatch(r"[1-9][0-9]*", configured_id)),
          "Configure the SkillHub account and item IDs")
    identity = {"publisher": owner, "slug": slug, "account_id": account_id}
    marker = f"submissions/{version}.json"
    previous, record_sha = records.read(marker)
    binding, binding_sha = records.read("marketplace.json")
    if binding:
        check(all(binding.get(k) == v for k, v in identity.items()), "Store binding changed")
        check(configured_id == str(binding["item_id"]) or
              (configured_id == "NEW" and binding["first_version"] == version and previous),
              "Pin the ID returned by the first submission before any further release")
    else:
        check(configured_id == "NEW", "No trusted SkillHub binding")
    item_id = str(binding["item_id"]) if binding else configured_id
    # The first release cannot contain the ID assigned after its initial submission.
    first_receipt = binding and binding["first_version"] == version and previous and item_id.isdigit()
    check((m["skill_id"] == "" and (configured_id == "NEW" or first_receipt))
          or configured_id == str(m["skill_id"]), "Unexpected configured listing ID")
    record = dict(identity, version=version, sha256=m["sha256"], commit=m["commit"], run=m["run_url"])
    if previous:
        check(all(previous.get(k) == v for k, v in record.items()), "Conflicting previous submission")
        if previous.get("item_id"):
            check(str(previous["item_id"]) == item_id, "Receipt ID mismatch")

    # The publishing account signs in before SkillHub assigns its public
    # namespace. Never infer one from the other or rewrite the signed manifest.
    requested = env.get("SKILLHUB_NAMESPACE", owner)
    auto = requested == "AUTO"
    bound = (binding or {}).get("namespace", "")
    if bound:
        check(auto or requested == bound, "SkillHub namespace differs from receipt")
    namespace = bound or ("" if auto else _namespace(requested))
    if binding and "verified" in binding and not binding["verified"]:
        check(first_receipt, "Reconcile first publication before submitting another version")
    observed = {"namespace": namespace} if namespace else {}
    latest = listing(m, item_id, account_id, namespace=namespace, observed=observed)
    if binding and binding.get("internal_slug") and latest is not None:
        check(observed["internal_slug"] == binding["internal_slug"], "SkillHub internal slug changed")
    if latest == version:
        check(binding and previous and item_id.isdigit(), "Live untracked version requires manual reconciliation")
        check(previous["state"] in ("pending_review", "available") and previous.get("item_id") == item_id,
              "Require a matching submission receipt")
        check(observed.get("namespace"), "No verified namespace in public response")
        if not binding.get("verified"):
            records.write("marketplace.json", {**binding, **observed, "verified": True}, binding_sha)
        if previous["state"] != "available":
            records.write(marker, {**record, "item_id": item_id, "state": "available"}, record_sha)
        return "available", item_id
    if previous:
        check(previous["state"] == "pending_review", "No safe automatic retry. Reconcile in SkillHub")
        return "pending_review", item_id
    check(not reconcile, "No previous submission")
    check((latest is None) == (configured_id == "NEW"), "Cannot prove listing ownership")
    token = env.get("SKILLHUB_TOKEN", "")
    check(token and token.startswith("skh_"), "No dedicated SkillHub Token")
    account(token, m, account_id)
    with tempfile.TemporaryDirectory() as temp:
        cli, payload = preflight(raw, m, Path(temp))
        # Durably reserve both the first binding and this version, without exposing credentials.
        if not binding:
            binding = dict(identity, first_version=version, item_id="NEW", namespace=namespace, verified=False)
            binding_sha = records.write("marketplace.json", binding, None)
        record_sha = records.write(marker, {**record, "state": "submitting"}, record_sha)
        try:
            result = publish(cli, payload, m, token)
            actual = str(result.get("skillId") or "")
            check(re.fullmatch(r"[1-9][0-9]*", actual) and (configured_id == "NEW" or actual == configured_id),
                  "Unexpected SkillHub receipt ID")
            _match_ids(account_id, result.get("ownerId"), result.get("userId"),
                       required=False, message="Unexpected receipt owner")
            check(result.get("version", version) == version and result.get("publicSlug", slug) == slug,
                  "Unexpected SkillHub receipt")
            assigned = _coordinates(result, slug, namespace)
            if configured_id == "NEW":
                records.write("marketplace.json", {**binding, "item_id": actual, "namespace": assigned},
                              binding_sha)
            state = result.get("status")
            if state in ("rejected", "failed"):
                records.write(marker, {**record, "item_id": actual, "state": "rejected"}, record_sha)
                raise Blocked("Rejected by SkillHub")
            check(state in ("pending_review", "approved", "published", "active", "success"),
                  "Unknown store response")
        except Exception:
            # Don't mark a known rejection as an unknown result. A crash here leaves
            # a reservation and requires reconciliation rather than another POST.
            last, last_sha = records.read(marker)
            if last and last_sha == record_sha and last["state"] == "submitting":
                records.write(marker, {**record, "state": "unknown"}, last_sha)
            raise
        records.write(marker, {**record, "item_id": actual, "state": "pending_review"}, record_sha)
    return "pending_review", actual
