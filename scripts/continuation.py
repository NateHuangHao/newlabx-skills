"""Durable continuation of a tagged release that met an earlier pending review."""
import json
import os

from scripts.artifacts import (
    BRANCH,
    Blocked,
    check,
    encoded,
    parse_tag,
    sha,
    version_number,
)

FILE = "deferred.json"


def record(records, manifest, prior, run_id):
    """Never reserve a second POST. Keep only the latest stable recommendation."""
    version = manifest["version"]
    check(version_number(prior) < version_number(version), "Not a newer version")
    check(type(run_id) is int and run_id > 0, "Invalid tag run")
    check(records.read("update.json")[0] == manifest and not manifest.get("withdrawn")
          and records.read(f"submissions/{version}.json")[0] is None, "Target is not a new stable version")
    request = {"tag": manifest["tag"], "commit": manifest["commit"], "source_run": run_id,
               "after": prior, "manifest_sha256": sha(encoded(manifest))}
    previous, stamp = records.read(FILE)
    if previous != request:
        if previous:
            check(version_number(parse_tag(previous["tag"])[1]) < version_number(version),
                  "Unexpected earlier continuation")
        records.write(FILE, request, stamp)


def eligible(request, current, binding, marker):
    if not request or not current or not binding or marker is not None:
        return False
    skill, version = parse_tag(request["tag"])
    return (current.get("skill") == skill and current.get("version") == version
            and current.get("tag") == request["tag"] and current.get("commit") == request["commit"]
            and current.get("channel") == "stable" and not current.get("withdrawn")
            and sha(encoded(current)) == request["manifest_sha256"]
            and binding.get("skill") == skill and binding.get("verified") is True
            and not binding.get("pending_version")
            and binding.get("last_verified_version") == request["after"]
            and version_number(request["after"]) < version_number(version)
            and type(request["source_run"]) is int and request["source_run"] > 0)


def validate(records, tag, source_run):
    """Re-read the live index under the per-skill lock before using any publishing key."""
    _, version = parse_tag(tag)
    request, _ = records.read(FILE)
    check(request and request["tag"] == tag and str(request["source_run"]) == source_run
          and eligible(request, records.read("update.json")[0], records.read("marketplace.json")[0],
                       records.read(f"submissions/{version}.json")[0]),
          "Continuation is stale or was already processed")


def discover(git, *, resume=False):
    """Select a rotating window of eligible tasks from a single index snapshot."""
    index = f"refs/remotes/origin/{BRANCH}"
    paths = set(git("git", "ls-tree", "-r", "--name-only", index).splitlines())
    targets = []
    for path in sorted(paths):
        skill, _, leaf = path.partition("/")
        if leaf != (FILE if resume else "marketplace.json"):
            continue
        try:
            parse_tag(skill + "-v0.0.0")
            entry = json.loads(git("git", "show", f"{index}:{path}"))
            if not resume:
                if entry.get("pending_version"):
                    version_number(entry["pending_version"])
                    targets.append(skill)
                continue
            key, version = parse_tag(entry["tag"])
            check(skill == key, "Continuation belongs to another skill")
            if f"{skill}/submissions/{version}.json" in paths:
                continue
            current = json.loads(git("git", "show", f"{index}:{skill}/update.json"))
            binding = json.loads(git("git", "show", f"{index}:{skill}/marketplace.json"))
            if eligible(entry, current, binding, None):
                targets.append({"skill": skill, "tag": entry["tag"], "source_run": str(entry["source_run"])})
        except (Blocked, ValueError, TypeError, KeyError, AttributeError):
            # A broken record must not stop independent skills or expose raw paths.
            print(f"::warning::Invalid index record {sha(path.encode())[:12]}. Check the protected index.")
    if len(targets) > 256:
        start = (int(os.environ["GITHUB_RUN_NUMBER"]) - 1) * 256 % len(targets)
        targets = (targets[start:] + targets[:start])[:256]
        print("::warning::Large backlog. The next run will examine another window.")
    return targets
