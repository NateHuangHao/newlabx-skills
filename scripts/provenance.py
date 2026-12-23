"""Derive a release from a protected tag run, never from a caller-supplied path."""
import json
import os
import re
import time
from pathlib import Path

from scripts import artifacts as art
from scripts.artifacts import BRANCH, ROOT, check

PEOPLE = {"NateHuangHao": 14009229, "luoace": 16623313}
TAG_WORKFLOW = ".github/workflows/tag.yml"
JOB_NAME = "validate-tag"


def _id(value):
    check(re.fullmatch(r"[1-9][0-9]{0,19}", str(value)), "Missing GitHub numeric ID")
    return int(value)


def trusted_main(api, git, env):
    cfg = {"repository": art.REPOSITORY}
    check(env["GITHUB_REPOSITORY"] == art.REPOSITORY
          and env["TRUSTED_REPOSITORY_ID"] == env["GITHUB_REPOSITORY_ID"] == str(art.REPOSITORY_ID)
          and env["TRUSTED_SKILLHUB_PUBLISHER"] == art.PUBLISHER,
          "Repository or SkillHub publisher mismatch")
    check(env["GITHUB_REF"] == "refs/heads/main" and env["GITHUB_REF_PROTECTED"] == "true"
          and env["GITHUB_SHA"] == git("git", "rev-parse", "HEAD"), "Run trusted code from protected main")
    repo = api(cfg, "")
    check(repo["full_name"] == art.REPOSITORY and str(repo["id"]) == str(art.REPOSITORY_ID)
          and repo["owner"]["id"] == PEOPLE["NateHuangHao"] and not repo["private"] and not repo["fork"]
          and repo["default_branch"] == "main"
          and api(cfg, "/branches/main")["protected"] and api(cfg, f"/branches/{BRANCH}")["protected"],
          "Release branches or repository ownership changed")
    git("git", "merge-base", "--is-ancestor", env["GITHUB_SHA"], "refs/remotes/origin/main")
    return cfg


def _actors(api, cfg, env, people):
    allowed = {name.strip() for name in env["RELEASE_ACTORS"].split(",") if name.strip()}
    check(allowed and allowed <= PEOPLE.keys(), "Unrecognized publisher in repository policy")
    seen = set()
    for person in people:
        name = person["login"]
        check(name in allowed and _id(person["id"]) == PEOPLE[name], "Unapproved actor or rerun")
        if name not in seen:
            role = api(cfg, f"/collaborators/{name}/permission")
            check(role["user"]["id"] == PEOPLE[name] and role["user"]["login"] == name
                  and role["permission"] in ("admin", "write"), "Publisher no longer has write access")
            seen.add(name)


def _check_merge(api, git, cfg, tag, commit, *, wait):
    check(re.fullmatch("[0-9a-f]{40}", commit), "Invalid commit")
    check(git("git", "rev-parse", f"refs/tags/{tag}^{{commit}}") == commit, "Fetched tag changed")
    git("git", "merge-base", "--is-ancestor", commit, "HEAD")
    # A branch with the same name is not an authoritative source for a tag.
    ref = api(cfg, f"/git/ref/tags/{tag}")
    check(ref["ref"] == f"refs/tags/{tag}", "Tag ref differs")
    obj = ref["object"]
    if obj["type"] == "tag":
        obj = api(cfg, f"/git/tags/{obj['sha']}")["object"]
    check(obj["type"] == "commit" and obj["sha"] == commit, "Tag was moved")
    pulls = api(cfg, f"/commits/{commit}/pulls?per_page=100")
    check(any(p.get("merged_at") and p["merge_commit_sha"] == commit
              and p["base"]["ref"] == "main" and str(p["base"]["repo"]["id"]) == str(art.REPOSITORY_ID)
              for p in pulls), "Release requires a merged pull request")
    # A verified, immutable release can outlive the retention of CI runs.
    if wait is None:
        return
    # A tag can be pushed while the post-merge verification job is still queued.
    # Wait only in the read-only resolver, never while holding a release credential.
    route = f"/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={commit}&per_page=1"
    for attempt in range(31):
        runs = api(cfg, route)["workflow_runs"]
        if runs and runs[0].get("conclusion") is not None:
            break
        check(wait and attempt < 30, "Main CI still pending. Rerun the distributor after verify")
        time.sleep(10)
    check(runs[0]["head_sha"] == commit and runs[0]["conclusion"] == "success",
          "Main CI did not pass")
    check(any(j["name"] == "verify" and j["conclusion"] == "success"
              for j in api(cfg, f"/actions/runs/{_id(runs[0]['id'])}/jobs")["jobs"]),
          "Missing successful verify job")


def _current_operators(env):
    return [{"login": env["GITHUB_ACTOR"], "id": env["GITHUB_ACTOR_ID"]},
            {"login": env["GITHUB_TRIGGERING_ACTOR"], "id": PEOPLE.get(env["GITHUB_TRIGGERING_ACTOR"])}]


def check_sync_event(event):
    source = event["workflow_run"]
    check(event["action"] == "completed" and source["event"] == "schedule"
          and source["conclusion"] == "success" and source["head_branch"] == "main"
          and source["path"] == ".github/workflows/reconcile.yml"
          and str(source["head_repository"]["id"]) == str(art.REPOSITORY_ID),
          "Not a trusted reconciliation run")


def _release_source(commit, tag, env):
    skill, version = art.parse_tag(tag)
    if env.get("EXPECTED_TAG"):
        check(env["EXPECTED_TAG"] == tag, "Resolved tag changed across jobs")
    files = art.files_at(commit, skill)
    identity = art.metadata(files)
    check(identity["skill"] == skill and identity["version"] == version
          and identity["repository"] == art.REPOSITORY
          and str(identity["repository_id"]) == str(art.REPOSITORY_ID)
          and identity["publisher"] == art.PUBLISHER, "Skill does not match protected tag")
    return files, identity, commit, tag


def resolve(api, git, env, event):
    """Trust GitHub run metadata, a tag-only workflow and the tag's merged commit together."""
    cfg = trusted_main(api, git, env)
    operation = env["OPERATION"]
    if operation == "resume":
        check(env["GITHUB_EVENT_NAME"] == "workflow_run", "Invalid continuation event")
        check_sync_event(event)
        source_id = _id(env["DEFERRED_RUN"])
    elif env["GITHUB_EVENT_NAME"] == "workflow_run":
        source = event["workflow_run"]
        check(event["action"] == "completed" and source["conclusion"] == "success"
              and operation == "publish", "Invalid triggering workflow")
        source_id = _id(source["id"])
    else:
        check(env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
              and operation in ("index", "withdraw", "store", "reconcile"),
              "Unsupported manual operation")
        check(event["inputs"]["operation"] == operation, "Operation mismatch")
        request = event["inputs"]["source_run"]
        if operation == "withdraw" and not str(request).isdigit():
            # A departed tagger or an expired CI run cannot prevent emergency
            # withdrawal. Only the current approved operator and stable tag qualify.
            art.parse_tag(request)
            _actors(api, cfg, env, _current_operators(env))
            commit = git("git", "rev-parse", f"refs/tags/{request}^{{commit}}")
            _check_merge(api, git, cfg, request, commit, wait=None)
            return _release_source(commit, request, env)
        source_id = _id(request)
    original = api(cfg, f"/actions/runs/{source_id}")
    check(original["id"] == source_id and original["path"] == TAG_WORKFLOW
          and original["workflow_id"] == api(cfg, "/actions/workflows/tag.yml")["id"]
          and original["event"] == "push" and original["status"] == "completed"
          and original["conclusion"] == "success"
          and str(original["head_repository"]["id"]) == str(art.REPOSITORY_ID),
          "Not a successful tag run from this repository")
    check(any(j["name"] == JOB_NAME and j["conclusion"] == "success"
              for j in api(cfg, f"/actions/runs/{source_id}/jobs")["jobs"]),
          "Tag protection did not pass")
    # The workflow renders the server-supplied *full* ref, including refs/tags/.
    prefix = "Skill tag refs/tags/"
    check(original["display_title"].startswith(prefix), "Tag ref is missing")
    tag = original["display_title"][len(prefix):]
    art.parse_tag(tag)
    commit = original["head_sha"]
    if operation == "publish":
        check(source["head_sha"] == commit and source["run_attempt"] == original["run_attempt"],
              "Source was retried or changed")
    actors = _current_operators(env)
    if operation in ("publish", "resume"):
        actors.extend([original["actor"], original["triggering_actor"]])
    _actors(api, cfg, env, actors)
    wait = not env.get("EXPECTED_TAG") if operation == "publish" else None
    _check_merge(api, git, cfg, tag, commit, wait=wait)
    if operation == "publish":
        check(git("git", "show", f"{commit}:{TAG_WORKFLOW}") ==
              (ROOT / TAG_WORKFLOW).read_text(encoding="utf-8").strip(), "Unexpected tag workflow definition")
    # Recovery always re-verifies immutable GitHub assets against the merged
    # source. It never runs a historical workflow or publishes a new Release.
    return _release_source(commit, tag, env)


def source_for_run(api, git):
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    return resolve(api, git, os.environ, event)
