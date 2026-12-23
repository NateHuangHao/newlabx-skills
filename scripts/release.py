"""Protected tag jobs for this skill only. Run with python -B -m scripts.release <job>."""

import argparse
import base64
import datetime
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from scripts import marketplace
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


def github(cfg, endpoint, *, body=None, optional=False):
    # Only the protected index path may use the short-lived GitHub App token.
    token = os.environ.get("GH_TOKEN")
    if body is not None:
        token = os.environ.get("INDEX_WRITE_TOKEN")
        check(endpoint.startswith(f"/contents/{SKILL}/") and ".." not in endpoint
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
        raise Blocked(f"GitHub operation failed (HTTP {exc.code}). Inspect protected run") from None


class Registry:
    """The contents API requires an exact blob SHA on update. No force pushes."""
    def __init__(self, cfg):
        self.cfg = cfg

    def read(self, name):
        data = github(self.cfg, f"/contents/{SKILL}/{name}?ref={BRANCH}", optional=True)
        if data is None:
            return None, None
        check(data["type"] == "file", "Invalid index entry")
        return json.loads(base64.b64decode(data["content"])), data["sha"]

    def write(self, name, value, expected_sha):
        body = {"branch": BRANCH, "message": f"{SKILL}: update {name}",
                "content": base64.b64encode(encoded(value)).decode()}
        if expected_sha:
            body["sha"] = expected_sha
        result = github(self.cfg, f"/contents/{SKILL}/{name}", body=body)
        check(self.read(name) == (value, result["content"]["sha"]), "Registry read-back failed")
        return result["content"]["sha"]


def promote(records, manifest, *, withdraw=False):
    previous, blob = records.read("update.json")
    new = updated_index(previous, manifest, withdraw=withdraw)
    if previous != new:
        records.write("update.json", new, blob)


def guard():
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
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    run_url = f"https://github.com/{cfg['repository']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    notes = os.environ.get("RELEASE_NOTES", "").strip() or run("git", "show", "-s", "--format=%s", commit)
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
    names = {f"{SKILL}-{cfg['version']}.zip", "release.json", "SHA256SUMS"}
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


def main(job):
    files, cfg, commit, tag = guard()
    if job == "guard":
        return
    if job == "package":
        package(files, cfg, commit)
        return
    if job == "publish":
        create(files, cfg, commit, tag)
    raw, manifest = verified_release(files, cfg, commit, tag)
    records = Registry(cfg)
    if job in ("publish", "index", "withdraw"):
        promote(records, manifest, withdraw=job == "withdraw")
        print("GitHub release verified:", tag, commit, manifest["sha256"])
        print("Recommendation withdrawn" if job == "withdraw" else "Stable index up to date")
    else:
        current, _ = records.read("update.json")
        check(manifest == current, "Only the current stable recommendation can be submitted")
        state, item_id = marketplace.submit(manifest, raw, records, os.environ,
                                            reconcile=job == "reconcile")
        print(f"SkillHub {state} | item={item_id} | tag={tag} | commit={commit}")


def _report_failure(error_type, _error, _traceback):
    # Avoid emitting raw HTTP errors, signed download URLs and CLI responses in action logs.
    print(f"Release stopped ({error_type.__name__}). Retain receipts and check status before retry.",
          file=sys.stderr)


if __name__ == "__main__":
    sys.excepthook = _report_failure
    cli = argparse.ArgumentParser()
    cli.add_argument("job", choices=("guard", "package", "publish", "index", "withdraw", "store", "reconcile"))
    args = cli.parse_args()
    try:
        main(args.job)
    except Blocked as error:
        sys.exit(str(error))
