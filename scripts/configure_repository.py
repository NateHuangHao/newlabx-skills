"""Apply the repository's release policy as its owner. Read-only unless --apply.

Prepare PR, tag and variable policy before merging. Activation is an explicit
second call after the reviewed release controls reach main and secrets exist.
Only GH_TOKEN and (for activation) a short-lived INDEX_APP_JWT are read.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO = "NateHuangHao/newlabx-skills"
REPO_ID = 1508031368
OWNER = "NateHuangHao"
PUBLISHERS = {OWNER: 14009229, "luoace": 16623313}
PROTECTION = "/branches/main/protection"
PREVIOUS = "newlabx-static-hosting-v*"
TAGS = "refs/tags/*-v*"
INDEX = "refs/heads/release-index"
TAG_IMMUTABLE, TAG_CREATE = 30295468, 30295472
INDEX_IMMUTABLE, INDEX_UPDATE = 30296078, 30295474
OVERLAY = "Skills - independent review except owner PR merges"
WORKFLOWS = {"ci.yml", "tag.yml", "distribute.yml", "release.yml", "reconcile.yml"}
ENVIRONMENTS = {
    "github-release": {"INDEX_APP_PRIVATE_KEY", "IMMUTABILITY_READ_TOKEN"},
    "skillhub-release": {"INDEX_APP_PRIVATE_KEY", "SKILLHUB_TOKEN"},
}


class PolicyError(RuntimeError):
    """Safe, fixed diagnostic. Never include API bodies or tokens."""


def require(ok, message):
    if not ok:
        raise PolicyError(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def rest(path, method="GET", body=None, optional=False):
    key = "INDEX_APP_JWT" if path == "/installation" else "GH_TOKEN"
    token = os.environ.get(key)
    require(token, f"Set {key} in the environment")
    request = urllib.request.Request(
        "https://api.github.com/repos/" + REPO + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "X-GitHub-Api-Version": "2026-03-10"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=20) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if optional and method == "GET" and exc.code == 404:
            return None
        raise PolicyError(f"GitHub rejected {method} {path} (HTTP {exc.code})") from None


def actor(number, kind="User", mode="always"):
    return {"actor_id": number, "actor_type": kind, "bypass_mode": mode}


def publishers(api):
    eligible = {}
    for name, number in PUBLISHERS.items():
        result = api(f"/collaborators/{name}/permission", optional=True)
        if result and result.get("permission") in ("admin", "write"):
            user = result["user"]
            require(user["login"] == name and user["id"] == number, "Publisher ID mismatch")
            eligible[name] = number
    require(eligible.get(OWNER) == PUBLISHERS[OWNER], "Owner lacks write permission")
    return eligible


def check_base(api):
    base = api(PROTECTION)
    checks = base["required_status_checks"]
    require(checks["strict"] and any(c["context"] == "verify" for c in checks["checks"])
            and base["enforce_admins"]["enabled"] and not base["allow_deletions"]["enabled"]
            and not base["allow_force_pushes"]["enabled"], "Do not relax main protection")
    review = base["required_pull_request_reviews"]
    require(not any(review.get("bypass_pull_request_allowances", {}).values())
            and review["required_approving_review_count"] in (0, 1)
            and not review.get("require_last_push_approval"), "Unrecognized main review policy")
    return review


def policy(name, target, ref, rules, bypass=()):
    return {"name": name, "target": target, "enforcement": "active",
            "conditions": {"ref_name": {"include": [ref], "exclude": []}},
            "rules": rules, "bypass_actors": list(bypass)}


def verify_ruleset(current, expected):
    require(all(current.get(k) == expected[k] for k in ("name", "target", "enforcement", "conditions")),
            "Unexpected ruleset scope or enforcement")
    require(sorted(current["bypass_actors"], key=lambda a: a["actor_id"]) ==
            sorted(expected["bypass_actors"], key=lambda a: a["actor_id"]), "Unexpected ruleset exceptions")
    rules = {r["type"]: r.get("parameters", {}) for r in current["rules"]}
    require(len(current["rules"]) == len(expected["rules"]) and
            all(r["type"] in rules and r.get("parameters", {}).items() <= rules[r["type"]].items()
                for r in expected["rules"]), "Incomplete ruleset readback")


class Changes:
    def __init__(self, api, apply):
        self.api = api
        self.apply = apply
        self.actions = []

    def change(self, path, method, body=None):
        self.actions.append(f"{method} {path}")
        if self.apply:
            return self.api(path, method=method, body=body)

    def main_reviews(self):
        review = check_base(self.api)
        rules = self.api("/rulesets?per_page=100")
        overlays = [r["id"] for r in rules if r["name"] == OVERLAY]
        require(len(rules) < 100 and len(overlays) <= 1, "Cannot resolve a unique owner ruleset")
        rule = {"type": "pull_request", "parameters": {"required_approving_review_count": 1,
                "dismiss_stale_reviews_on_push": True, "require_code_owner_review": True,
                "require_last_push_approval": False, "required_review_thread_resolution": False}}
        expected = policy(OVERLAY, "branch", "refs/heads/main", [rule],
                          [actor(PUBLISHERS[OWNER], mode="pull_request")])
        if not overlays:
            result = self.change("/rulesets", "POST", expected)
            if self.apply:
                overlays = [result["id"]]
        if overlays:
            verify_ruleset(self.api(f"/rulesets/{overlays[0]}"), expected)
        if review["required_approving_review_count"] or review["require_code_owner_reviews"]:
            # PATCH only this subresource. The base PR, strict check and admin
            # protections must apply to everybody, including the overlay's owner.
            self.change(PROTECTION + "/required_pull_request_reviews", "PATCH", {
                "require_code_owner_reviews": False, "required_approving_review_count": 0})
            if self.apply:
                read = check_base(self.api)
                require(read["required_approving_review_count"] == 0 and not read["require_code_owner_reviews"],
                        "Main review change did not take effect")
                verify_ruleset(self.api(f"/rulesets/{overlays[0]}"), expected)

    def rule(self, number, target, ref, types, bypass=None):
        path = f"/rulesets/{number}"
        current = self.api(path)
        old_ref = current["conditions"]["ref_name"]["include"]
        if target == "tag":
            require(old_ref in ([TAGS], ["refs/tags/" + PREVIOUS]), "Unknown release tag pattern")
        else:
            require(old_ref == [INDEX], "Unknown index branch")
        before = current["bypass_actors"]
        if number == TAG_CREATE:
            require(all(a in [actor(i) for i in PUBLISHERS.values()] for a in before),
                    "Unexpected release actor")
        elif number == INDEX_UPDATE:
            require(not before or (len(before) == 1 and before[0]["actor_type"] == "Integration"
                                   and before[0]["bypass_mode"] == "always"), "Unrecognized index writer")
        else:
            require(not before, "Release history must have no exceptions")
        rules = [{"type": name} for name in types]
        verify_ruleset(current, policy(current["name"], target, old_ref[0], rules, before))
        if bypass is None:
            bypass = before
        if number == INDEX_UPDATE and before:
            require(before == bypass, "Do not replace an existing index writer")
        name = current["name"].replace("Static hosting - ", "Skills - ")
        desired = policy(name, target, ref, rules, bypass)
        different_exceptions = {a["actor_id"] for a in before} != {a["actor_id"] for a in bypass}
        if name != current["name"] or old_ref != [ref] or different_exceptions:
            self.change(path, "PUT", desired)
            if self.apply:
                verify_ruleset(self.api(path), desired)

    def variable(self, name, value):
        path = f"/actions/variables/{name}"
        current = self.api(path, optional=True)
        if current is None or current["value"] != value:
            self.change(path if current else "/actions/variables", "PATCH" if current else "POST",
                        {"name": name, "value": value})
            if self.apply:
                require(self.api(path)["value"] == value, f"{name} was not saved")

    def deployment(self, name):
        base = f"/environments/{name}"
        rules = base + "/deployment-branch-policies"

        def policies():
            listing = self.api(rules)
            items = {(p["type"], p["name"]): p["id"] for p in listing["branch_policies"]}
            require(len(items) == listing["total_count"] and
                    set(items) <= {("tag", PREVIOUS), ("branch", "main")}, "Unexpected deployment policy")
            return items

        current = self.api(base)
        branches = {"protected_branches": False, "custom_branch_policies": True}
        require(current["deployment_branch_policy"] == branches and current["can_admins_bypass"] is False,
                "Environment must already use restricted deployment policies")
        items = policies()
        if ("branch", "main") not in items:
            self.change(rules, "POST", {"name": "main", "type": "branch"})
            if self.apply:
                require(("branch", "main") in policies(), "Unable to restrict deployments to main")
        if ("tag", PREVIOUS) in items:
            self.change(f'{rules}/{items["tag", PREVIOUS]}', "DELETE")
        if self.apply:
            require(set(policies()) == {("branch", "main")}, "Non-main source still admitted")
        if any(r["type"] == "required_reviewers" for r in current["protection_rules"]):
            self.change(base, "PUT", {"can_admins_bypass": False, "reviewers": [],
                        "prevent_self_review": False, "deployment_branch_policy": branches})
        if self.apply:
            read = self.api(base)
            require(read["can_admins_bypass"] is False and read["deployment_branch_policy"] == branches
                    and set(policies()) == {("branch", "main")}
                    and not any(r["type"] == "required_reviewers" for r in read["protection_rules"]),
                    "Failed to confirm trusted deployment source")


def reviewed_blobs(directory):
    """Match the reviewed local checkout to the exact files GitHub will run."""
    checkout = Path(__file__).resolve().parents[1] / directory
    blobs = {}
    for file in checkout.iterdir():
        if directory == "scripts" and file.name == "__pycache__":
            continue
        require(file.is_file() and not file.is_symlink(), "Unexpected local release control")
        contents = file.read_bytes().replace(b"\r\n", b"\n")
        # GitHub's SHA field is Git's object ID, not a digest of the raw file alone.
        header = f"blob {len(contents)}\0".encode()
        blobs[file.name] = hashlib.sha1(header + contents, usedforsecurity=False).hexdigest()
    return blobs


def activation_ready(api, sha, app_id):
    require(re.fullmatch("[0-9a-f]{40}", sha) and isinstance(app_id, int) and app_id > 0,
            "Provide the reviewed main SHA and dedicated index App ID")
    main = api("/branches/main")
    require(main["protected"] and main["commit"]["sha"] == sha, "Wrong main commit")
    for directory in (".github/workflows", "scripts"):
        listing = api("/contents/" + directory + "?ref=" + sha)
        expected = reviewed_blobs(directory)
        if directory == ".github/workflows":
            require(set(expected) == WORKFLOWS, "Missing or unexpected local workflow")
        require(expected and {x["name"]: x["sha"] for x in listing} == expected
                and all(x["type"] == "file" for x in listing),
                "Release controls on main differ from the reviewed checkout")
    checks = api("/commits/" + sha + "/check-runs?check_name=verify&filter=latest")["check_runs"]
    require(len(checks) == 1 and checks[0]["app"]["slug"] == "github-actions"
            and checks[0]["head_sha"] == sha and checks[0]["conclusion"] == "success",
            "The current main verify check must pass")
    installed = api("/installation")
    require(installed["app_id"] == app_id and installed["account"]["id"] == PUBLISHERS[OWNER]
            and installed["repository_selection"] == "selected" and installed.get("suspended_at") is None
            and installed["permissions"]["contents"] == "write"
            and all(value == "read" for k, value in installed["permissions"].items() if k != "contents")
            and installed["client_id"] == api("/actions/variables/INDEX_APP_CLIENT_ID")["value"],
            "Wrong, inactive or overprivileged index App")
    writers = api(f"/rulesets/{INDEX_UPDATE}")["bypass_actors"]
    require(not writers or writers == [actor(app_id, "Integration")], "Refusing to replace the current App")
    account = api("/environments/skillhub-release/variables/SKILLHUB_ACCOUNT_ID")["value"]
    require(account != "870785" and re.fullmatch("[1-9][0-9]*", account), "Invalid team SkillHub account")
    for env, names in ENVIRONMENTS.items():
        secrets = api(f"/environments/{env}/secrets")["secrets"]
        require(names <= {s["name"] for s in secrets}, "Missing protected environment secrets")


def configure(api, *, apply=False, trusted_sha=None, index_app_id=None):
    """Plan changes by default. Optional activation unlocks creation last."""
    repo = api("")
    require(repo["full_name"] == REPO and repo["id"] == REPO_ID and repo["owner"]["id"] == PUBLISHERS[OWNER]
            and repo["permissions"]["admin"] and repo["default_branch"] == "main"
            and not repo["private"] and not repo["fork"], "Only the approved public repository is supported")
    require(api("/immutable-releases")["enabled"], "Enable immutable releases first")
    defaults = api("/actions/permissions/workflow")
    require(defaults["default_workflow_permissions"] == "read"
            and not defaults["can_approve_pull_request_reviews"], "Set read-only workflow defaults")
    eligible = publishers(api)
    activate = trusted_sha is not None or index_app_id is not None
    if activate:
        require(trusted_sha and index_app_id, "Incomplete activation options")
        activation_ready(api, trusted_sha, index_app_id)
    changes = Changes(api, apply)
    changes.rule(INDEX_IMMUTABLE, "branch", INDEX, ["deletion", "non_fast_forward"])
    changes.rule(INDEX_UPDATE, "branch", INDEX, ["update"])
    changes.rule(TAG_IMMUTABLE, "tag", TAGS, ["deletion", "update"])
    changes.rule(TAG_CREATE, "tag", TAGS, ["creation"])
    changes.variable("TRUSTED_REPOSITORY_ID", str(REPO_ID))
    changes.variable("TRUSTED_SKILLHUB_PUBLISHER", "user_e80c6639")
    changes.variable("RELEASE_ACTORS", ",".join(eligible))
    changes.main_reviews()
    if activate:
        for env in ENVIRONMENTS:
            changes.deployment(env)
        if apply:
            require(api("/branches/main")["commit"]["sha"] == trusted_sha and publishers(api) == eligible,
                    "Main or publisher permissions changed during activation")
        changes.rule(INDEX_UPDATE, "branch", INDEX, ["update"], [actor(index_app_id, "Integration")])
        changes.rule(TAG_CREATE, "tag", TAGS, ["creation"], [actor(i) for i in eligible.values()])
    return changes.actions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write and verify every planned setting")
    parser.add_argument("--activate", action="store_true", help="Allow releases from trusted main")
    parser.add_argument("--trusted-sha", help="Full SHA of the reviewed and merged main commit")
    parser.add_argument("--index-app-id", type=int, help="Numeric App ID, not installation ID")
    args = parser.parse_args()
    if args.activate != (args.trusted_sha is not None) or args.activate != (args.index_app_id is not None):
        parser.error("--activate requires --trusted-sha and --index-app-id")
    try:
        actions = configure(rest, apply=args.apply, trusted_sha=args.trusted_sha, index_app_id=args.index_app_id)
    except PolicyError as exc:
        sys.exit(f"Stopped. Check GitHub state before retrying. {exc}")
    except (KeyError, ValueError, TypeError, OSError, IndexError):
        sys.exit("Unexpected GitHub response. Check current repository policy before retrying.")
    print("Applied" if args.apply else "Dry run", len(actions), "changes")
    for action in actions:
        print(action)


if __name__ == "__main__":
    main()
