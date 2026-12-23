"""Stateful, offline tests for the one-time release policy migration."""

import copy
import unittest
import urllib.error
from unittest.mock import patch

from scripts import configure_repository as policy

SHA = "a" * 40
APP = 123456
ACTIVATE = {"trusted_sha": SHA, "index_app_id": APP}


class Repository:
    """Only the documented REST calls needed by the migration are implemented."""

    def __init__(self):
        self.writes = []
        self.next_role = "read"
        self.workflow_names = set(policy.WORKFLOWS)
        self.script_hash = "8" * 40
        self.main_sha = SHA
        self.owner = {"login": policy.OWNER, "id": 14009229}
        self.repo = {"full_name": policy.REPO, "id": 1508031368, "private": False,
                     "permissions": {"admin": True}, "owner": self.owner, "default_branch": "main",
                     "fork": False}
        self.base = {
            "required_status_checks": {"strict": True, "checks": [{"context": "verify"}]},
            "required_pull_request_reviews": {"required_approving_review_count": 1,
                                              "require_code_owner_reviews": True},
            "enforce_admins": {"enabled": True},
            "allow_deletions": {"enabled": False},
            "allow_force_pushes": {"enabled": False},
        }
        self.overlay_rewrite = False
        self.rules = {}
        for number, name, actions in (
            (30295468, "Static hosting - immutable release tags", ["deletion", "update"]),
            (30295472, "Static hosting - release tag creation gate", ["creation"]),
            (30296078, "Release index - immutable history", ["deletion", "non_fast_forward"]),
            (30295474, "Release index - approved writer only", ["update"]),
        ):
            tag = name.startswith("Static hosting")
            ref = "refs/tags/newlabx-static-hosting-v*" if tag else "refs/heads/release-index"
            self.rules[number] = {"name": name, "id": number, "target": "tag" if tag else "branch",
                                  "enforcement": "active", "bypass_actors": [],
                                  "conditions": {"ref_name": {"include": [ref], "exclude": []}},
                                  "rules": [{"type": a} for a in actions]}
        self.variables = {"INDEX_APP_CLIENT_ID": "client", "TRUSTED_REPOSITORY_ID": "1508031368"}
        self.app = {"app_id": APP, "account": self.owner, "repository_selection": "selected",
                    "permissions": {"contents": "write", "metadata": "read"}, "client_id": "client"}
        self.environments = {}
        self.policies = {}
        self.secrets = {}
        for name in policy.ENVIRONMENTS:
            self.environments[name] = {
                "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
                "can_admins_bypass": False,
                "protection_rules": [{"type": "required_reviewers", "prevent_self_review": True}]}
            self.policies[name] = [{"id": 1, "type": "tag", "name": "newlabx-static-hosting-v*"}]
            self.secrets[name] = [{"name": n} for n in policy.ENVIRONMENTS[name]]

    def __call__(self, path, method="GET", body=None, optional=False):
        if method != "GET":
            self.writes.append((method, path))
        return copy.deepcopy(self.request(path, method, body, optional))

    def request(self, path, method, body, optional):
        if path == "":
            return self.repo
        if path == "/branches/main":
            return {"protected": True, "commit": {"sha": self.main_sha}}
        if path.startswith("/contents/.github/workflows?ref="):
            return [{"name": n, "type": "file", "sha": "7" * 40} for n in self.workflow_names]
        if path.startswith("/contents/scripts?ref="):
            return [{"name": "release.py", "type": "file", "sha": self.script_hash}]
        if path.startswith("/commits/"):
            return {"check_runs": [{"app": {"slug": "github-actions"}, "head_sha": SHA,
                                    "conclusion": "success"}]}
        if path == "/installation":
            return self.app
        if path.startswith("/collaborators/"):
            name = path.split("/")[2]
            return {"permission": "admin" if name == policy.OWNER else self.next_role,
                    "user": {"login": name, "id": policy.PUBLISHERS[name]}}
        if path == "/immutable-releases":
            return {"enabled": True}
        if path == "/actions/permissions/workflow":
            return {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}
        if path == policy.PROTECTION:
            return self.base
        if path == policy.PROTECTION + "/required_pull_request_reviews" and method == "PATCH":
            self.base["required_pull_request_reviews"].update(body)
            return self.base["required_pull_request_reviews"]
        if path == "/rulesets?per_page=100":
            return list(self.rules.values())
        if path == "/rulesets" and method == "POST":
            self.rules[99] = {**copy.deepcopy(body), "id": 99}
            if self.overlay_rewrite:
                self.rules[99]["bypass_actors"][0]["actor_type"] = "RepositoryRole"
            return self.rules[99]
        if path.startswith("/rulesets/"):
            number = int(path.split("/")[-1])
            if method == "PUT":
                self.rules[number] = {**body, "id": number}
            return self.rules[number]
        if path.startswith("/actions/variables"):
            if method == "GET":
                name = path.split("/")[-1]
                if name not in self.variables and optional:
                    return None
                return {"name": name, "value": self.variables[name]}
            self.variables[body["name"]] = body["value"]
            return {}
        if path.startswith("/environments/"):
            _, _, env, *tail = path.split("/")
            if not tail:
                if method == "PUT":
                    self.environments[env] = {**body, "protection_rules": [{"type": "branch_policy"}]}
                return self.environments[env]
            if tail == ["variables", "SKILLHUB_ACCOUNT_ID"]:
                return {"value": "2222"}
            if tail == ["secrets"]:
                return {"secrets": self.secrets[env]}
            if tail[0] == "deployment-branch-policies":
                if method == "POST":
                    self.policies[env].append({"id": 2, **body})
                elif method == "DELETE":
                    self.policies[env] = [p for p in self.policies[env] if p["id"] != int(tail[-1])]
                return {"total_count": len(self.policies[env]), "branch_policies": self.policies[env]}
        raise AssertionError((method, path))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repository()
        blobs = {".github/workflows": {name: "7" * 40 for name in policy.WORKFLOWS},
                 "scripts": {"release.py": "8" * 40}}
        mock = patch.object(policy, "reviewed_blobs", side_effect=blobs.__getitem__)
        mock.start()
        self.addCleanup(mock.stop)

    def test_dry_run_is_default_for_both_modes(self):
        self.assertTrue(policy.configure(self.repo))
        self.assertTrue(policy.configure(self.repo, **ACTIVATE))
        self.assertEqual(self.repo.writes, [])

    def test_owner_can_merge_only_with_pr_and_strict_checks(self):
        pinned = copy.deepcopy(self.repo.base)
        policy.configure(self.repo, apply=True)
        before = pinned.pop("required_pull_request_reviews")
        after = self.repo.base.pop("required_pull_request_reviews")
        self.assertEqual(self.repo.base, pinned)
        self.assertEqual(after["required_approving_review_count"], 0)
        self.assertFalse(after["require_code_owner_reviews"])
        rule = self.repo.rules[99]
        self.assertEqual(rule["conditions"]["ref_name"]["include"], ["refs/heads/main"])
        self.assertEqual(rule["bypass_actors"], [
            {"actor_type": "User", "actor_id": 14009229, "bypass_mode": "pull_request"}])
        parameters = rule["rules"][0]["parameters"]
        self.assertEqual(parameters["required_approving_review_count"], before["required_approving_review_count"])
        self.assertTrue(parameters["require_code_owner_review"])
        self.assertTrue(parameters["dismiss_stale_reviews_on_push"])

    def test_prepare_is_repeatable_and_no_release_is_unlocked(self):
        policy.configure(self.repo, apply=True)
        self.assertEqual(policy.configure(self.repo, apply=True), [])
        self.assertEqual(self.repo.variables["RELEASE_ACTORS"], "NateHuangHao")
        self.assertEqual(self.repo.variables["TRUSTED_SKILLHUB_PUBLISHER"], "user_e80c6639")
        for number in (30295468, 30295472):
            rule = self.repo.rules[number]
            self.assertEqual(rule["conditions"]["ref_name"]["include"], ["refs/tags/*-v*"])
            self.assertEqual(rule["bypass_actors"], [])
        self.assertFalse(any("/environments" in path for _, path in self.repo.writes))
        self.assertEqual(self.repo.rules[30295474]["bypass_actors"], [])

    def test_missing_personal_exception_support_keeps_independent_approval(self):
        self.repo.overlay_rewrite = True
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True)
        self.assertEqual(self.repo.base["required_pull_request_reviews"]["required_approving_review_count"], 1)
        self.assertFalse(any("/branches/main" in path for _, path in self.repo.writes))

    def test_insecure_base_or_unexpected_exceptions_are_not_accepted(self):
        for key in ("allow_force_pushes", "allow_deletions", "enforce_admins"):
            repo = Repository()
            repo.base[key]["enabled"] = key != "enforce_admins"
            with self.subTest(key=key), self.assertRaises(policy.PolicyError):
                policy.configure(repo, apply=True)
            self.assertNotIn(99, repo.rules)
        self.repo.rules[30295468]["bypass_actors"] = [policy.actor(14009229)]
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True)
        self.assertEqual(self.repo.writes, [])

    def test_activation_rejects_modified_release_code_in_reviewed_main(self):
        self.repo.script_hash = "1" * 40
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertEqual(self.repo.writes, [])

    def test_rotation_cannot_silently_replace_the_index_writer(self):
        self.repo.rules[30295474]["bypass_actors"] = [policy.actor(APP + 1, "Integration")]
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertEqual(self.repo.writes, [])

    def test_wrong_repository_is_rejected_before_writes(self):
        self.repo.repo["id"] += 1
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True)
        self.assertEqual(self.repo.writes, [])

    def test_activation_requires_verified_main_app_and_secrets(self):
        for scenario in ("wrong-sha", "empty-base", "unknown-workflow", "wrong-app", "overprivileged",
                         "missing-secret"):
            repo = Repository()
            if scenario == "wrong-sha":
                repo.main_sha = "b" * 40
            if scenario == "empty-base":
                repo.workflow_names.clear()
            if scenario == "unknown-workflow":
                repo.workflow_names.add("unknown.yml")
            if scenario == "wrong-app":
                repo.app["app_id"] += 1
            if scenario == "overprivileged":
                repo.app["permissions"]["administration"] = "write"
            if scenario == "missing-secret":
                repo.secrets["skillhub-release"].clear()
            with self.subTest(scenario=scenario), self.assertRaises(policy.PolicyError):
                policy.configure(repo, apply=True, **ACTIVATE)
            self.assertEqual(repo.writes, [])

    def test_only_verified_publishers_can_create_tags_and_only_app_can_update_index(self):
        policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertEqual(self.repo.rules[30295472]["bypass_actors"], [policy.actor(14009229)])
        self.assertEqual(self.repo.rules[30295474]["bypass_actors"], [policy.actor(APP, "Integration")])
        self.assertEqual(self.repo.rules[30296078]["bypass_actors"], [])
        self.assertEqual(self.repo.writes[-1], ("PUT", "/rulesets/30295472"))
        for env in policy.ENVIRONMENTS:
            self.assertEqual(self.repo.policies[env], [{"name": "main", "type": "branch", "id": 2}])
            self.assertFalse(self.repo.environments[env]["can_admins_bypass"])
        self.assertEqual(policy.configure(self.repo, apply=True, **ACTIVATE), [])
        self.assertEqual(policy.configure(self.repo, apply=True), [])

    def test_invitation_acceptance_and_removal_are_checked_by_live_role(self):
        self.repo.next_role = "write"
        policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertEqual(self.repo.variables["RELEASE_ACTORS"], "NateHuangHao,luoace")
        self.assertEqual(self.repo.rules[30295472]["bypass_actors"],
                         [policy.actor(14009229), policy.actor(16623313)])
        self.repo.next_role = "none"
        policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertEqual(self.repo.variables["RELEASE_ACTORS"], "NateHuangHao")
        self.assertEqual(self.repo.rules[30295472]["bypass_actors"], [policy.actor(14009229)])

    def test_unexpected_environment_policy_does_not_remove_approvals(self):
        self.repo.policies["github-release"].append({"id": 3, "type": "branch", "name": "*"})
        with self.assertRaises(policy.PolicyError):
            policy.configure(self.repo, apply=True, **ACTIVATE)
        self.assertFalse(any("/environments" in path for _, path in self.repo.writes))
        self.assertEqual(self.repo.rules[30295472]["bypass_actors"], [])

    def test_granted_write_with_renamed_or_reassigned_login_is_not_trusted(self):
        self.repo.next_role = "write"

        def mismatched(path, **kwargs):
            result = self.repo(path, **kwargs)
            if path == "/collaborators/luoace/permission":
                result["user"]["id"] = 42
            return result

        with self.assertRaises(policy.PolicyError):
            policy.configure(mismatched, apply=True)
        self.assertEqual(self.repo.writes, [])

    def test_app_jwt_is_not_used_for_collaborator_or_environment_reads(self):
        credentials = {"GH_TOKEN": "repository-token", "INDEX_APP_JWT": "app-token"}
        with patch.dict("os.environ", credentials), patch("urllib.request.build_opener") as opener:
            open_url = opener.return_value.open
            stream = open_url.return_value.__enter__.return_value
            stream.read.return_value = b'{"permission":"write","user":{"login":"luoace","id":16623313}}'
            result = policy.rest("/collaborators/luoace/permission")
            self.assertEqual(result["user"]["id"], 16623313)
            policy.rest("/installation")
            policy.rest("/environments/github-release")
            self.assertEqual([call.args[0].get_header("Authorization") for call in open_url.call_args_list],
                             ["Bearer repository-token", "Bearer app-token", "Bearer repository-token"])

    def test_network_failures_never_echo_tokens_or_payloads(self):
        with patch.dict("os.environ", {"GH_TOKEN": "fixture"}), patch("urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = urllib.error.HTTPError("invalid", 422, "fixture", {}, None)
            with self.assertRaises(policy.PolicyError) as error:
                policy.rest("/rulesets", "POST", {"dummy": "fixture"})
            self.assertNotIn("fixture", str(error.exception))
            self.assertIn("422", str(error.exception))
