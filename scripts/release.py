"""Multi-skill release and independent marketplace recovery. Run with python -B -m scripts.release <job>."""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from scripts import artifacts, continuation, marketplace, provenance
from scripts.artifacts import (
    BRANCH,
    ROOT,
    SKILL,
    Blocked,
    authorize,
    build_manifest,
    check,
    encoded,
    metadata,
    pack,
    sha,
    skill_files,
    sums,
    updated_index,
    verify_bundle,
)

WORK = Path("release-bundle")


def run(*cmd, env=None, cwd=None):
    child = os.environ.copy() if env is None else env.copy()
    child.pop("SKILLHUB_TOKEN", None)
    child.pop("INDEX_WRITE_TOKEN", None)
    p = subprocess.run(cmd, check=False, cwd=cwd, env=child, timeout=100, capture_output=True,
                       stdin=subprocess.DEVNULL)
    check(p.returncode == 0, "Command failed: " + " ".join(str(c) for c in cmd[:2]))
    return p.stdout.decode().strip()


class WriteConflict(Blocked):
    """Refresh a contended index entry before deciding whether it is safe to retry."""


def index_path(skill, name):
    artifacts.parse_tag(f"{skill}-v0.0.0")
    if name not in ("update.json", "marketplace.json", continuation.FILE):
        match = re.fullmatch(r"submissions/([0-9.]+)\.json", name)
        check(match, "Invalid receipt path")
        artifacts.version_number(match[1])
    return f"/contents/{skill}/{name}"


def github(cfg, endpoint, *, body=None, optional=False):
    # Only the protected index path may use the short-lived GitHub App token.
    token = os.environ.get("GH_TOKEN")
    if body is not None:
        token = os.environ.get("INDEX_WRITE_TOKEN")
        check(endpoint == index_path(cfg["skill"], endpoint.split("/", 3)[-1])
              and body.get("branch") == BRANCH and token, "Missing or invalid scoped index writer")
    req = urllib.request.Request(
        "https://api.github.com/repos/" + cfg["repository"] + endpoint,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json", "Content-Type": "application/json"},
        method="PUT" if body is not None else "GET", data=encoded(body) if body else None)
    try:
        with urllib.request.build_opener(marketplace.NoRedirect).open(req, timeout=25) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if optional and exc.code == 404:
            return None
        if body is not None and exc.code in (409, 422):
            raise WriteConflict("Concurrent index change") from None
        raise Blocked(f"GitHub operation failed (HTTP {exc.code}). Inspect protected run") from None


class Registry:
    """The contents API requires an exact blob SHA on update. No force pushes."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.skill = cfg["skill"]

    def read(self, name):
        data = github(self.cfg, index_path(self.skill, name) + f"?ref={BRANCH}", optional=True)
        if data is None:
            return None, None
        check(data["type"] == "file", "Invalid index entry")
        return json.loads(base64.b64decode(data["content"])), data["sha"]

    def write(self, name, value, expected_sha):
        body = {"branch": BRANCH, "message": f"{self.skill}: update {name}",
                "content": base64.b64encode(encoded(value)).decode()}
        if expected_sha:
            body["sha"] = expected_sha
        path = index_path(self.skill, name)
        for attempt in range(4):
            try:
                result = github(self.cfg, path, body=body)
                break
            except WriteConflict:
                # Another skill may have advanced the shared Git branch. Never
                # overwrite a concurrent reservation, even an identical one.
                _, current_sha = self.read(name)
                if current_sha != expected_sha or attempt == 3:
                    raise
                time.sleep(0.5 * (2 ** attempt))
        check(self.read(name) == (value, result["content"]["sha"]), "Registry read-back failed")
        return result["content"]["sha"]


def promote(records, manifest, *, withdraw=False):
    previous, blob = records.read("update.json")
    new = updated_index(previous, manifest, withdraw=withdraw)
    if previous != new:
        records.write("update.json", new, blob)


def guard():
    """Optional v2 local audit for legacy tag environments, with no write path."""
    files = skill_files()
    cfg = metadata(files)
    authorize(cfg, os.environ, (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8"))
    repo = github(cfg, "")
    check(repo["full_name"] == cfg["repository"] and str(repo["id"]) == str(cfg["repository_id"])
          and not repo["private"] and not repo["fork"], "Expected the approved public team repo")
    commit = os.environ["GITHUB_SHA"]
    tag = os.environ["GITHUB_REF_NAME"]
    check(f"refs/tags/{tag}" == os.environ["GITHUB_REF"]
          and run("git", "rev-parse", "HEAD") == commit
          and run("git", "rev-parse", f"refs/tags/{tag}^{{commit}}") == commit,
          "Checkout and tag commit mismatch")
    run("git", "merge-base", "--is-ancestor", commit, f"refs/remotes/origin/{repo['default_branch']}")
    check(repo["default_branch"] == "main" and github(cfg, "/branches/main")["protected"],
          "Require protected main as the default branch")
    check(github(cfg, f"/commits/{tag}")["sha"] == commit, "Remote tag changed")
    check(github(cfg, f"/branches/{BRANCH}")["protected"], "Require a protected release-index branch")
    return files, cfg, commit, tag


def package(files, cfg, commit):
    payload = pack(files)
    now = run("git", "show", "-s", "--format=%cI", commit)
    run_url = f"https://github.com/{cfg['repository']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    notes = f"{cfg['slug']} {cfg['version']} ({commit[:12]})"
    check(0 < len(notes) <= 2000, "Missing or oversized release notes")
    manifest = build_manifest(files, payload, commit, now, notes, run_url)
    name = manifest["zip_url"].split("/")[-1]
    WORK.mkdir()
    (WORK / name).write_bytes(payload)
    (WORK / "release.json").write_bytes(encoded(manifest))
    (WORK / "SHA256SUMS").write_bytes(sums(name, manifest))
    verify_bundle(WORK, files, commit)
    with tempfile.TemporaryDirectory() as temp:
        _, root = marketplace.preflight(payload, manifest, Path(temp))
        if cfg["skill"] != SKILL:
            return
        output = run(sys.executable, "-B", "-I", "-c",
                     "import runpy,sys;sys.path.insert(0,'scripts');"
                     "sys.argv=['hosting_cli.py','--version'];"
                     "runpy.run_path('scripts/hosting_cli.py',run_name='__main__')", cwd=root,
                     env={"HOME": temp, "PATH": os.environ["PATH"]})
        check(output == cfg["version"], "CLI smoke test failed")


def create(files, cfg, commit, tag):
    _, manifest = verify_bundle(WORK, files, commit)
    repo = cfg["repository"]
    existing = github(cfg, f"/releases/tags/{tag}", optional=True)
    if existing and not existing["draft"]:
        # The subsequent verified download compares every source file and the tag SHA.
        return
    if existing is None:
        # The by-tag REST endpoint only returns published releases. Include drafts on retries.
        candidates = run("gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100", "--jq",
                         f'.[] | select(.draft and .tag_name == "{tag}") | .id').splitlines()
        check(len(candidates) <= 1, "Multiple drafts for this tag")
        if candidates:
            existing = github(cfg, f"/releases/{int(candidates[0])}")
    if existing is None:
        run("gh", "release", "create", tag, "--repo", repo, "--verify-tag", "--target", commit,
            "--draft", "--title", tag, "--notes", manifest["release_notes"])
    else:
        check(existing["draft"] and existing["tag_name"] == tag and not existing["prerelease"]
              and existing["target_commitish"] == commit, "Unexpected draft target")
    asset_names = sorted([manifest["zip_url"].split("/")[-1], "release.json", "SHA256SUMS"])
    prior = {item["name"] for item in (existing or {}).get("assets", [])}
    check(prior <= set(asset_names), "Unexpected draft assets")
    for name in asset_names:
        if name not in prior:
            run("gh", "release", "upload", tag, WORK / name, "--repo", repo)
    with tempfile.TemporaryDirectory() as temp:
        run("gh", "release", "download", tag, "--repo", repo, "--dir", temp)
        check(sorted(p.name for p in Path(temp).iterdir()) == asset_names, "Draft is incomplete")
        for name in asset_names:
            check((Path(temp) / name).read_bytes() == (WORK / name).read_bytes(),
                  "Draft differs from this run; inspect the draft before retrying")
    run("gh", "release", "edit", tag, "--repo", repo, "--draft=false")


def verified_release(files, cfg, commit, tag):
    release = github(cfg, f"/releases/tags/{tag}")
    check(release["tag_name"] == tag and release.get("immutable") is True
          and not release["draft"] and not release["prerelease"], "Require immutable stable release")
    names = {f"{cfg['skill']}-{cfg['version']}.zip", "release.json", "SHA256SUMS"}
    assets = release["assets"]
    check(len(assets) == len(names) and {a["name"] for a in assets} == names, "Unexpected release asset list")
    with tempfile.TemporaryDirectory() as temp:
        run("gh", "release", "download", tag, "--repo", cfg["repository"], "--dir", temp)
        for asset in assets:
            path = Path(temp) / asset["name"]
            check(asset.get("state") == "uploaded" and asset.get("size") == path.stat().st_size
                  and asset.get("digest") == f"sha256:{sha(path.read_bytes())}", "GitHub asset metadata mismatch")
            run("gh", "release", "verify-asset", tag, path, "--repo", cfg["repository"])
        return verify_bundle(Path(temp), files, commit)


def pending():
    """Discover pending entries on the protected index without running any skill code."""
    provenance.trusted_main(github, run, os.environ)
    output("skills", json.dumps(continuation.discover(run), separators=(",", ":")))


def source_event():
    return json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())


def reconcile_pending(records, cfg):
    binding, _ = records.read("marketplace.json")
    version = (binding or {}).get("pending_version")
    if not version:
        return
    artifacts.version_number(version)
    skill = cfg["skill"]
    tag = f"{skill}-v{version}"
    marker, _ = records.read(f"submissions/{version}.json")
    check(marker and (marker.get("state") in ("pending_review", "available")
                      or (binding.get("verified") is True and marker.get("state") in ("unknown", "submitting"))),
          "Submission outcome unknown. Check the publisher console before retrying")
    commit = marker["commit"]
    check(re.fullmatch("[0-9a-f]{40}", commit)
          and run("git", "rev-parse", f"refs/tags/{tag}^{{commit}}") == commit, "Receipt commit mismatch")
    run("git", "merge-base", "--is-ancestor", commit, "HEAD")
    files = artifacts.files_at(commit, skill)
    pinned = metadata(files)
    check(pinned["skill"] == skill and pinned["version"] == version, "Pending release identity changed")
    raw, manifest = verified_release(files, pinned, commit, tag)
    state, _ = marketplace.submit(manifest, raw, records,
                                  {"SKILLHUB_ACCOUNT_ID": os.environ["SKILLHUB_ACCOUNT_ID"]},
                                  reconcile=True)
    print(f"{skill} {version}: {state}")
    return state


def output(name, value):
    check("\n" not in value and "\r" not in value, "Unexpected multiline output")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        print(f"{name}={value}", file=stream)


def main(job):
    if job == "guard":
        return guard()
    if job == "continuations":
        check(os.environ["GITHUB_EVENT_NAME"] == "workflow_run", "Wrong dispatcher")
        provenance.trusted_main(github, run, os.environ)
        provenance.check_sync_event(source_event())
        output("targets", json.dumps(continuation.discover(run, resume=True), separators=(",", ":")))
        return
    if job in ("pending", "sync"):
        check(os.environ["GITHUB_EVENT_NAME"] == "schedule" and not os.getenv("SKILLHUB_TOKEN"),
              "Only read-only reconciliation is allowed on schedule")
        if job == "pending":
            return pending()
        cfg = provenance.trusted_main(github, run, os.environ)
        skill = os.environ["SYNC_SKILL"]
        artifacts.parse_tag(skill + "-v0.0.0")
        cfg["skill"] = skill
        check(os.environ.get("SKILLHUB_ACCOUNT_ID", "").isdigit(), "Missing publisher account")
        try:
            return reconcile_pending(Registry(cfg), cfg)
        except Blocked:
            # Retain the reservation for inspection. One unresolved store entry
            # must not suppress the continuation event for independent skills.
            print(f"::warning::Check the reserved SkillHub submission for {skill}. No automatic resubmission.")
            return "blocked"

    files, cfg, commit, tag = provenance.source_for_run(github, run)
    op = os.environ["OPERATION"]
    if op == "resume":
        continuation.validate(Registry(cfg), tag, os.environ["DEFERRED_RUN"])
    if job == "resolve":
        output("skill", cfg["skill"])
        output("tag", tag)
        return
    if job == "package":
        check(op == "publish", "Recovery must reuse existing release assets")
        package(files, cfg, commit)
        return
    check(job == op or (op in ("publish", "resume") and job == "store"), "Wrong job for this source event")
    records = Registry(cfg)
    if job == "publish":
        _, proposed = verify_bundle(WORK, files, commit)
        current, _ = records.read("update.json")
        if current and current["version"] != proposed["version"]:
            updated_index(current, proposed)
        create(files, cfg, commit, tag)
    raw, manifest = verified_release(files, cfg, commit, tag)
    if job in ("publish", "index", "withdraw"):
        promote(records, manifest, withdraw=job == "withdraw")
        print("GitHub release verified:", tag, commit, manifest["sha256"])
        print("Recommendation withdrawn" if job == "withdraw" else "Stable index up to date")
    else:
        current, _ = records.read("update.json")
        check(manifest == current, "Only the current stable recommendation can be submitted")
        binding, _ = records.read("marketplace.json")
        if (binding or {}).get("pending_version") not in (None, cfg["version"]):
            state = reconcile_pending(records, cfg)
            if state == "pending_review" and op == "publish":
                continuation.record(records, manifest, binding["pending_version"], source_event()["workflow_run"]["id"])
                print(f"SkillHub submission deferred until previous approval: {tag}")
                return
            check(state == "available", "Previous version still under review")
        state, item_id = marketplace.submit(manifest, raw, records, os.environ, reconcile=job == "reconcile")
        print(f"SkillHub {state} | item={item_id} | tag={tag} | commit={commit}")


def _report_failure(error_type, _error, _traceback):
    # Avoid emitting raw HTTP errors, signed download URLs and CLI responses in action logs.
    print(f"Release stopped ({error_type.__name__}). Retain receipts and check status before retry.",
          file=sys.stderr)


if __name__ == "__main__":
    sys.excepthook = _report_failure
    cli = argparse.ArgumentParser()
    cli.add_argument("job", choices=("guard", "resolve", "continuations", "pending", "sync", "package", "publish",
                                     "index", "withdraw", "store", "reconcile"))
    args = cli.parse_args()
    try:
        main(args.job)
    except Blocked as error:
        sys.exit(str(error))
