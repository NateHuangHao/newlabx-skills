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

from scripts.artifacts import (
    Blocked,
    check,
    check_identity,
    metadata,
    sha,
    unpack,
    version_number,
)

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
    check(len(raw) == manifest["size"] and sha(raw) == manifest["sha256"], "Wrong release archive")
    files = unpack(raw, manifest["files"], target)
    check(all(manifest.get(k) == v for k, v in metadata(files).items()), "Wrong release identity")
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
    check(ns.get("publicSlug", slug) == data.get("publicSlug", slug) == slug, "Public slug mismatch")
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
               detail.get("ownerId"), skill.get("ownerId"), detail["namespace"].get("ownerId"),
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
            _match_ids(item_id, meta.get("skillId"), meta.get("id"),
                       required=False, message="Downloaded skill ID mismatch")
    if observed is not None:
        observed.update(namespace=actual, internal_slug=internal)
    return latest


def _destination(manifest, env, identity, binding, previous):
    """Use this skill's protected receipt. Legacy operator pins may narrow it, never replace it."""
    version = manifest["version"]
    pin = env.get("SKILLHUB_ITEM_ID")
    requested = env.get("SKILLHUB_NAMESPACE", "AUTO" if pin is None else identity["publisher"])
    if binding is None:
        check(pin in (None, "NEW") and not manifest["skill_id"] and previous is None,
              "No trusted SkillHub binding")
        return "NEW", "" if requested == "AUTO" else _namespace(requested)

    check(all(binding.get(k) == v for k, v in identity.items()), "Store binding changed")
    check(binding.get("skill", manifest["skill"]) == manifest["skill"], "Wrong skill registry")
    check(binding.get("pending_version", version) == version,
          "Reconcile the outstanding submission before publishing a new version")
    item_id = str(binding["item_id"])
    check(re.fullmatch(r"[1-9][0-9]*", item_id), "Unresolved first submission. Verify with SkillHub")
    # A receipt must belong to the very release that reserved the first publication.
    first = binding["first_version"] == version and previous is not None
    check(pin is None or pin == item_id or (pin == "NEW" and first), "Incorrect SkillHub ID pin")
    check(str(manifest["skill_id"]) == item_id or
          (manifest["skill_id"] == "" and (pin is None or first)), "Unexpected configured listing ID")
    bound = binding.get("namespace", "")
    if bound:
        _namespace(bound)
        check(requested == "AUTO" or requested == bound, "SkillHub namespace differs from receipt")
    # Only old, manually pinned records can lack a verification bit. In particular,
    # a numeric ID in a pending or rejected receipt is not enough to ship an update.
    verified = binding.get("verified", pin == item_id)
    check(first or verified is True, "Reconcile first publication before submitting another version")
    if pin is None and verified:
        check(bound and binding.get("internal_slug"), "Missing verified SkillHub coordinate")
    return item_id, bound or ("" if requested == "AUTO" else _namespace(requested))


def _receipt(result, version, item_id, account_id, slug, namespace):
    actual = str(result.get("skillId") or "")
    check(re.fullmatch(r"[1-9][0-9]*", actual) and (item_id == "NEW" or actual == item_id),
          "Unexpected SkillHub receipt ID")
    _match_ids(actual, result.get("id"), required=False, message="Conflicting SkillHub receipt IDs")
    _match_ids(account_id, result.get("ownerId"), result.get("userId"),
               required=False, message="Unexpected receipt owner")
    check(result.get("version", version) == version and not result.get("dryRun")
          and result.get("publicSlug", result.get("slug", slug)) == slug,
          "Unexpected SkillHub receipt")
    assigned = _coordinates(result, slug, namespace)
    state = result.get("status")
    check(state in ("rejected", "failed", "pending_review", "approved", "published", "active", "success"),
          "Unknown store response")
    return actual, assigned, state


def submit(manifest, raw, records, env, *, reconcile=False):
    """Reserve one submission per skill. Readback never uses a token or repeats a POST."""
    m = manifest
    check_identity(m)
    check(getattr(records, "skill", m["skill"]) == m["skill"], "Wrong registry for release")
    slug, version = m["slug"], m["version"]
    account_id = env.get("SKILLHUB_ACCOUNT_ID", "")
    check(re.fullmatch(r"[1-9][0-9]*", account_id) and account_id != "870785",
          "Configure the team SkillHub account ID")
    identity = {"publisher": m["publisher"], "slug": slug, "account_id": account_id}
    marker = f"submissions/{version}.json"
    previous, record_sha = records.read(marker)
    binding, binding_sha = records.read("marketplace.json")
    item_id, namespace = _destination(m, env, identity, binding, previous)
    if binding and binding.get("last_verified_version"):
        check(version_number(version) >= version_number(binding["last_verified_version"]),
              "Refusing outdated SkillHub release")
    record = dict(identity, version=version, sha256=m["sha256"], commit=m["commit"], run=m["run_url"])
    recovering = bool(reconcile and previous and previous.get("state") in ("submitting", "unknown"))
    if previous is not None:
        check(all(previous.get(k) == v for k, v in record.items()), "Conflicting previous submission")
        if recovering:
            # A disrupted update can be proven from a previously verified binding
            # and the public copy. An unknown first submission needs the publisher.
            check(binding and binding.get("verified") is True and binding.get("pending_version") == version
                  and binding.get("internal_slug") and str(previous.get("item_id", item_id)) == item_id,
                  "Check the first submission or conflicting receipt with SkillHub")
        else:
            check(previous.get("state") in ("pending_review", "available")
                  and str(previous.get("item_id")) == item_id, "Missing or conflicting submission receipt")
    else:
        check(not reconcile, "No previous submission")

    observed = {"namespace": namespace} if namespace else {}
    latest = listing(m, item_id, account_id, namespace=namespace, observed=observed)
    if binding and binding.get("internal_slug") and latest is not None:
        check(observed.get("internal_slug") == binding["internal_slug"], "SkillHub internal slug changed")
    if latest == version:
        check(binding and previous and item_id.isdigit(), "Live untracked version requires manual reconciliation")
        check(observed.get("namespace"), "No verified namespace in public response")
        # Clear the reservation last. If the second write fails, the next poll can
        # recover from the durable receipt without issuing another submission.
        if previous["state"] != "available":
            records.write(marker, {**record, "item_id": item_id, "state": "available"}, record_sha)
        verified = {**binding, **observed, "verified": True, "last_verified_version": version}
        verified.pop("pending_version", None)
        if verified != binding:
            records.write("marketplace.json", verified, binding_sha)
        return "available", item_id
    if previous:
        check(not recovering, "Unknown update is not publicly verifiable yet. Do not resubmit")
        check(previous["state"] == "pending_review", "Published version is no longer visible")
        return "pending_review", item_id
    check((latest is None) == (item_id == "NEW"), "Cannot prove listing ownership")
    if binding and binding.get("last_verified_version"):
        check(latest == binding["last_verified_version"], "The live listing changed outside this workflow")
    token = env.get("SKILLHUB_TOKEN", "")
    check(token and token.startswith("skh_"), "No dedicated SkillHub Token")
    account(token, m, account_id)
    with tempfile.TemporaryDirectory() as temp:
        cli, payload = preflight(raw, m, Path(temp))
        # Reserve the entire skill and then this exact version before calling the
        # marketplace. A delayed job cannot overwrite another version's receipt.
        if not binding:
            binding = dict(identity, skill=m["skill"], first_version=version, item_id="NEW",
                           namespace=namespace, verified=False)
        binding = {**binding, "pending_version": version}
        binding_sha = records.write("marketplace.json", binding, binding_sha)
        record_sha = records.write(marker, {**record, "state": "submitting"}, record_sha)
        try:
            result = publish(cli, payload, m, token)
            actual, assigned, state = _receipt(result, version, item_id, account_id, slug, namespace)
        except Exception:
            # Keep pending_version. A timeout, malformed result or identity
            # mismatch blocks future writes until the operator checks SkillHub.
            records.write(marker, {**record, "state": "unknown"}, record_sha)
            raise
        if item_id == "NEW":
            binding = {**binding, "item_id": actual, "namespace": assigned}
            binding_sha = records.write("marketplace.json", binding, binding_sha)
        if state in ("rejected", "failed"):
            records.write(marker, {**record, "item_id": actual, "state": "rejected"}, record_sha)
            cleared = {key: value for key, value in binding.items() if key != "pending_version"}
            records.write("marketplace.json", cleared, binding_sha)
            raise Blocked("Rejected by SkillHub")
        records.write(marker, {**record, "item_id": actual, "state": "pending_review"}, record_sha)
    return "pending_review", actual
