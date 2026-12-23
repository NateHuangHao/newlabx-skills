"""SkillHub CLI adapter. Keep the release credentials out of argv, logs and GitHub CLI."""

import io
import json
import os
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


def account(token, cfg, account_id):
    info = json.loads(fetch(f"{HOST}/api/v1/auth/me", token=token))
    user = info.get("user", info)
    check(user.get("handle") == cfg["publisher"] and str(account_id).isdigit()
          and str(user.get("id") or user.get("userId")) == str(account_id),
          "SkillHub publisher mismatch")


def listing(cfg, item_id, account_id):
    """Return a published version only after validating the live identity and, if current, bytes."""
    slug, owner = cfg["slug"], cfg["publisher"]
    data = fetch(f"{HOST}/api/v1/skills/{slug}?namespace={owner}", optional=True)
    if data is None:
        return None
    detail = json.loads(data)
    skill = detail["skill"]
    check(detail["namespace"]["canonicalName"] == f"@{owner}/{slug}"
          and detail["owner"]["handle"] == owner and skill["slug"] == slug,
          "SkillHub entry identity mismatch")
    public_id = skill.get("skillId") or skill.get("id") or detail.get("skillId")
    if public_id is not None:
        check(str(public_id) == item_id, "SkillHub entry ID mismatch")
    latest = detail["latestVersion"]["version"]
    check(version_number(latest) <= version_number(cfg["version"]), "Newer marketplace release exists")
    if latest == cfg["version"]:
        args = urllib.parse.urlencode({"slug": f"@{owner}/{slug}", "version": latest})
        raw = fetch(f"{HOST}/api/v1/download?{args}")
        unpack(raw, cfg["files"], marketplace=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            check(z.namelist().count("_meta.json") == 1, "Missing unique marketplace record")
            meta = json.loads(z.read("_meta.json"))
            check(meta["slug"] == slug and meta["version"] == latest
                  and str(meta["ownerId"]) == account_id, "Downloaded publisher metadata mismatch")
    return latest


def submit(manifest, raw, records, env, *, reconcile=False):
    """Reserve a single submission before the network call. Never replay an ambiguous write."""
    m = manifest
    owner, slug, version = m["publisher"], m["slug"], m["version"]
    account_id, configured_id = env["SKILLHUB_ACCOUNT_ID"], env["SKILLHUB_ITEM_ID"]
    check(account_id.isdigit() and (configured_id == "NEW" or configured_id.isdigit()),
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

    latest = listing(m, item_id, account_id)
    if latest == version:
        check(binding and previous and item_id.isdigit(), "Live untracked version requires manual reconciliation")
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
            binding = dict(identity, first_version=version, item_id="NEW")
            binding_sha = records.write("marketplace.json", binding, None)
        record_sha = records.write(marker, {**record, "state": "submitting"}, record_sha)
        try:
            result = publish(cli, payload, m, token)
            actual = str(result.get("skillId") or "")
            check(actual.isdigit() and (configured_id == "NEW" or actual == configured_id),
                  "Unexpected SkillHub receipt ID")
            if configured_id == "NEW":
                records.write("marketplace.json", {**binding, "item_id": actual}, binding_sha)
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
