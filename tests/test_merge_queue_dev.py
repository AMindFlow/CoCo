from copy import deepcopy
import json
from unittest import TestCase
from urllib.parse import parse_qs, urlsplit

from adapters.github import GitHubAdapter, role_app_permissions
from controller import delivery
from controller.errors import DeliveryError
from controller.merge_queue import MergeQueueFlow, queue_gate_name
from controller.release_flow import ReleaseFlow
from test_release_flow_dev import bind_open_promotion_fixture, with_frozen_candidate_review
import test_serial_integration_dev as serial_fixture
from test_serial_integration_dev import check, run


WORKFLOW = ".github/workflows/native-queue.yml"
APP = "integrate[bot]"
BOT = {"__typename": "Bot", "id": "BOT_integrate", "databaseId": 1234}
PINNED_APP = "amindflow-integrate[bot]"
PINNED_BOT = {"__typename": "Bot", "id": "BOT_kgDOFaT6eQ", "databaseId": 363133561}
REQUEST_UUID = "6095c370-7400-414a-b3dd-056b89d7193b"


class NativeRemote(serial_fixture.Remote):
    def __init__(self, fixture):
        super().__init__(fixture.store, fixture.repo, fixture.base, fixture.head, fixture.tested, fixture.merge)
        self.entries = {}
        self.group_sha = fixture.tested
        self.group_base = fixture.base
        self.check_receipts = []
        self.lost_step = None
        self.async_result = None
        self.delayed_entry = None
        self.native_rules = [{"type": "merge_queue", "parameters": {
            "merge_method": "MERGE", "grouping_strategy": "ALLGREEN", "max_entries_to_build": 1,
            "max_entries_to_merge": 1, "min_entries_to_merge": 1}}]
        self.required["checks"].extend([
            {"context": queue_gate_name(prefix, target), "app_id": 42}
            for prefix, target in (("CoCo phase gate", "phase/current"), ("CoCo promotion gate", "main"))])
        self.before_check = lambda sha: None

    def native_queue_protection(self, target):
        return {**self.serial_protection(target), "active_rules": deepcopy(self.native_rules), "actor_login": APP}

    def native_queue_actor_matches(self, protection, actor):
        self.outside()
        return protection["actor_login"] == APP and actor == BOT

    def native_queue_entry(self, number):
        pr = self.pull_request("integrate", number)
        entry = self.entries.get(number)
        return {"repository_id": 34, "pull_request_id": f"pr{number}", "number": number, "head_sha": pr["head_sha"],
                "head_ref": pr["head_ref"], "target": pr["base_ref"], "merged": pr["merged"],
                "closed": pr["state"] == "closed", "in_queue": bool(entry), "enabled": True,
                "queue_id": "queue/" + pr["base_ref"], "first_entry_id": entry["id"] if entry else None,
                "entry": deepcopy(entry)}

    def make_entry(self, number, head_sha):
        pr = self.pulls[number]
        return {"id": f"entry{number}", "enqueuer": dict(BOT), "enqueuedAt": "2026-11-30T08:00:00Z",
                "baseCommit": {"oid": self.group_base}, "headCommit": {"oid": self.group_sha},
                "jump": False, "mergeQueue": {"id": "queue/" + pr["base_ref"], "repository": {"fullDatabaseId": "34"}},
                "pullRequest": {"id": f"pr{number}", "number": number,
                                "headRefOid": head_sha, "baseRefName": pr["base_ref"]}}

    def enqueue_native_pull(self, pull_request_id, head_sha, operation):
        self.outside()
        number = int(pull_request_id.removeprefix("pr"))
        assert self.pulls[number]["head_sha"] == head_sha
        self.writes.append(("enqueue", head_sha))
        entry = self.make_entry(number, head_sha)
        self.entries[number] = entry
        if self.lost_step == "enqueue":
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Controlled lost queue response")
        return entry

    def native_enqueue_status(self, number, request_uuid, head_sha):
        self.outside()
        assert request_uuid == REQUEST_UUID and head_sha == self.pulls[number]["head_sha"]
        if self.async_result == "enqueued":
            self.entries[number] = self.delayed_entry
        return {"status": self.async_result, "request_uuid": request_uuid}

    def workflow_attempt(self, role, run_id, run_attempt):
        number = next(iter(self.entries))
        branch = f"gh-readonly-queue/{self.pulls[number]['base_ref']}/pr-{number}"
        return {"id": run_id, "run_attempt": run_attempt, "workflow_id": 51, "path": WORKFLOW + "@" + branch,
                "head_sha": self.group_sha, "head_branch": branch, "status": "completed", "conclusion": "success",
                "event": "merge_group", "repository": {"id": 34}, "head_repository": {"id": 34},
                "run_started_at": "2026-11-30T08:01:00Z",
                "html_url": "https://example.com/merge-group/51"}

    def branch_head(self, role, branch):
        assert branch.startswith("gh-readonly-queue/")
        return self.group_sha

    def find_queue_check(self, *, name, head_sha, operation):
        self.outside()
        return next((item for item in self.check_receipts if item["external_id"] == operation), None)

    def post_queue_check(self, *, name, head_sha, operation):
        self.outside()
        self.before_check(head_sha)
        self.writes.append(("check", head_sha))
        result = {"id": len(self.writes), "name": name, "head_sha": head_sha, "external_id": operation, "app_id": 42}
        self.check_receipts.append(result)
        if head_sha == self.group_sha and self.entries:
            for number in tuple(self.entries):
                self._simulate_native_merge(number)
        if self.lost_step == "check":
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Controlled lost Check response")
        return result

    def _simulate_native_merge(self, number):
        pr = self.pulls[number]
        self.branches[pr["base_ref"]] = self.merge
        pr.update(state="closed", merged=True, merge_commit_sha=self.merge)
        del self.entries[number]


class MergeQueueTests(TestCase):
    def setUp(self):
        self.fixture = serial_fixture.SerialTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        self.caller = self.fixture.operator
        self.remote = NativeRemote(self.fixture)
        self.flow = MergeQueueFlow(self.store, self.remote)
        current = self.store.get("p", "project", "p")
        current["policy"]["github"]["merge_queue"] = {
            purpose: {"gate": f"CoCo {purpose} gate", "workflow_id": 51, "workflow_path": WORKFLOW, "workflow_blob": "d" * 40, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies"}
            for purpose in ("phase", "promotion")}
        self.store.put("p", "project", "p", current, current["revision"])

    def start(self, request="start", **selection):
        return self.flow.execute("merge_queue.start", {"scope_id": "p", "expected_revision": 1, "request_id": request,
                                  **(selection or {"task_id": "dev"})}, self.caller)["result"]

    def advance(self, operation, request, **fields):
        return self.flow.execute("merge_queue.advance", {"scope_id": "p", "request_id": request,
                                  "operation_id": operation["operation_id"], "expected_revision": operation["revision"],
                                  **fields}, self.caller)["result"]

    def reconcile(self, operation):
        return self.flow.execute("merge_queue.reconcile", {"scope_id": "p", "request_id": "facts",
                                 "operation_id": operation["operation_id"]}, self.caller)["result"]

    def denied(self, code, action, *args, **kwargs):
        with self.assertRaises(DeliveryError) as failed:
            action(*args, **kwargs)
        self.assertEqual(failed.exception.code, code)
        return failed.exception

    def test_native_queue_runs_checks_at_distinct_head_and_group_then_completes_task(self):
        self.remote.native_rules[0]["parameters"]["max_entries_to_merge"] = 2
        self.denied("GITHUB_QUEUE_PROTECTION_UNVERIFIED", self.start, "wrong-protection")
        self.assertEqual(self.remote.writes, [])
        self.remote.native_rules[0]["parameters"]["max_entries_to_merge"] = 1
        operation = self.start()
        self.assertEqual(operation["state"], "HEAD_VERIFIED")
        self.assertEqual(self.start(), operation)
        operation = self.advance(operation, "enqueue")
        self.assertEqual(operation["state"], "QUEUED")
        entry = self.remote.entries[1]
        self.assertEqual(entry["enqueuer"], BOT)
        self.assertEqual(entry["pullRequest"], {"id": "pr1", "number": 1,
                                                 "headRefOid": self.fixture.head, "baseRefName": "phase/current"})
        self.assertEqual(entry["headCommit"]["oid"], self.fixture.tested)
        self.assertNotEqual(entry["headCommit"]["oid"], self.fixture.head)
        self.assertIs(entry["jump"], False)
        self.assertEqual(entry["mergeQueue"], {"id": "queue/phase/current",
                                                "repository": {"fullDatabaseId": "34"}})
        self.assertEqual(operation["entry_id"], entry["id"])
        self.assertEqual(self.remote.branches["phase/current"], self.fixture.base)
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "OUTPUT_READY")
        operation = self.advance(operation, "check-group", workflow_run_id=101, run_attempt=1, artifact_id=77)
        self.assertEqual(operation["state"], "GROUP_VERIFIED")
        result = self.reconcile(operation)
        self.assertEqual(result["merge_commit"], self.fixture.merge)
        self.assertEqual(self.remote.writes, [("check", self.fixture.head), ("enqueue", self.fixture.head), ("check", self.fixture.tested)])
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "DONE")
        pr = self.store.get("p", "github_pr", "dev")
        self.assertEqual(pr["integration"]["write_mode"], "native_merge_queue")
        self.assertEqual(pr["integration"]["gate_receipt"]["head_sha"], self.fixture.tested)

    def test_enqueue_response_loss_only_reads_same_native_entry_during_reconcile(self):
        operation = self.start()
        self.remote.lost_step = "enqueue"
        unknown = self.denied("OPERATION_UNKNOWN", self.advance, operation, "lost-enqueue")
        self.assertEqual(unknown.details["cause_code"], "GITHUB_WRITE_UNKNOWN")
        self.flow = MergeQueueFlow(self.store, self.remote)
        result = self.reconcile(operation)
        self.assertEqual(result["state"], "QUEUED")
        self.assertEqual(result["entry_id"], "entry1")
        self.assertEqual(self.remote.writes, [("check", self.fixture.head), ("enqueue", self.fixture.head)])

    def test_wrong_graphql_entry_actor_or_head_never_confirms_the_enqueue(self):
        operation = self.start()
        make_entry = self.remote.make_entry
        self.remote.make_entry = lambda number, head: {
            **make_entry(number, head), "enqueuer": {**BOT, "id": "BOT_untrusted"},
        }
        unknown = self.denied("OPERATION_UNKNOWN", self.advance, operation, "wrong-actor")
        self.assertEqual(unknown.details["cause_code"], "GITHUB_QUEUE_ENTRY_UNCONFIRMED")
        saved = self.store.get("p", "merge_queue", operation["operation_id"])
        self.assertEqual(saved["state"], "HEAD_VERIFIED")
        self.assertIsNone(saved.get("entry_id"))
        self.assertEqual(saved["pending"]["transport"], "graphql")

        entry = self.remote.entries[1]
        entry["enqueuer"] = dict(BOT)
        entry["pullRequest"]["headRefOid"] = "f" * 40
        self.remote.make_entry = make_entry
        unknown = self.denied("OPERATION_UNKNOWN", self.reconcile, saved)
        self.assertEqual(unknown.details["cause_code"], "GITHUB_QUEUE_ENTRY_UNCONFIRMED")
        saved = self.store.get("p", "merge_queue", operation["operation_id"])
        self.assertIsNone(saved.get("entry_id"))
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "OUTPUT_READY")
        self.assertEqual(self.remote.writes, [("check", self.fixture.head), ("enqueue", self.fixture.head)])

    def legacy_enqueue_pending(self):
        operation = self.start()
        key = operation["operation_id"]
        op = self.store.get("p", "merge_queue", key)
        self.remote.delayed_entry = self.remote.make_entry(1, self.fixture.head)
        return self.store.put("p", "merge_queue", key, {
            **op, "pending": {"step": "enqueue", "marker": "legacy-enqueue", "proof": None},
            "enqueue_request": {"status": "pending", "request_uuid": REQUEST_UUID},
        }, op["revision"])

    def test_async_enqueue_uuid_survives_until_its_native_result_is_observed(self):
        self.remote.async_result = "enqueued"
        waiting = self.legacy_enqueue_pending()
        self.assertEqual(self.reconcile(waiting)["state"], "QUEUED")
        self.assertEqual(self.remote.writes, [("check", self.fixture.head)])

    def test_async_backend_rejection_records_terminal_no_enqueue(self):
        self.remote.async_result = "failed"
        waiting = self.legacy_enqueue_pending()
        rejected = self.reconcile(waiting)
        self.assertEqual((rejected["state"], rejected["enqueue_request"]["status"]), ("REMOVED", "failed"))
        self.assertEqual(self.remote.entries, {})
        self.assertEqual(self.store.all("github_target_lease")[0][1]["status"], "RELEASED")

    def test_same_head_and_base_with_another_targets_gate_cannot_open_queue(self):
        check = self.remote.required["checks"][-2]
        check["context"] = queue_gate_name("CoCo phase gate", "phase/another")
        error = self.denied("GITHUB_QUEUE_PROTECTION_UNVERIFIED", self.start)
        self.assertEqual(error.details["required_check"], queue_gate_name("CoCo phase gate", "phase/current"))
        self.assertEqual(self.remote.writes, [])

    def test_group_check_lost_response_is_reconciled_before_adopting_merge(self):
        operation = self.advance(self.start(), "enqueue")
        self.remote.lost_step = "check"
        self.denied("OPERATION_UNKNOWN", self.advance, operation, "lost-group", workflow_run_id=101, run_attempt=1, artifact_id=77)
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "OUTPUT_READY")
        receipt = self.reconcile(operation)
        self.assertEqual(receipt["state"], "GROUP_VERIFIED")
        self.assertEqual(self.reconcile(receipt)["state"], "MERGED")
        self.assertEqual(self.remote.writes.count(("check", self.fixture.tested)), 1)

    def test_old_group_success_cannot_release_a_rebuilt_group_or_complete_the_task(self):
        operation = self.advance(self.start(), "enqueue")
        unexpected = run(self.fixture.repo, "commit-tree", self.fixture.tree, "-p", self.fixture.base, "-p", self.fixture.head,
                         "-m", "queue generated a different group")

        def rebuild(sha):
            self.remote.group_sha = unexpected
            self.remote.entries[1]["headCommit"]["oid"] = unexpected

        self.remote.before_check = rebuild
        old_group = self.advance(operation, "old-group", workflow_run_id=101, run_attempt=1, artifact_id=77)
        self.assertEqual(old_group["state"], "GROUP_VERIFIED")
        result = self.reconcile(old_group)
        self.assertEqual(result["state"], "QUEUED")
        self.assertEqual(self.remote.branches["phase/current"], self.fixture.base)
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "OUTPUT_READY")
        self.assertNotIn(("check", unexpected), self.remote.writes)

    def test_main_group_wrong_base_or_tree_cannot_apply_then_matching_group_activates(self):
        scope, name = "p", "rc"
        asset = self.store.object_put(scope, b"approved installer")
        candidate = {"phase_id": "phase/current", "project_id": scope, "candidate_id": name,
                     "source_commit": self.fixture.head, "main_base_sha": self.fixture.base, "source_tree": self.fixture.tree,
                     "baseline_refs": {"specs": "v1"}, "effective_specs_snapshot": "v1",
                     "artifacts": [{"file_name": "app.dmg", "object_ref": asset, "sha256": asset, "size_bytes": 18}]}
        candidate = with_frozen_candidate_review(self.store, candidate, pr_number=2,
                                                 base_tree=run(self.fixture.repo, "rev-parse", self.fixture.base + "^{tree}"))
        frozen = delivery._digest(candidate)
        self.store.put(scope, "candidate", name, {**candidate, "candidate_digest": frozen}, None)
        release = ReleaseFlow(self.store, self.remote)
        common = {"scope_id": scope, "candidate_id": name, "expected_revision": 1}
        release.execute("candidate.accept", {**common, "request_id": "approve", "expected_candidate_digest": frozen,
            "spec_revision": "v1", "artifact_digests": {"app.dmg": asset}, "hold": False,
            "raw_message": "Approve the exact installer and its publication."}, self.caller)
        self.remote.branches["phase/current"] = self.fixture.head
        revision = self.store.get(scope, "candidate", name)["revision"]
        self.remote.open_promotion_pull(head="phase/current", base="main", head_sha=self.fixture.head,
                                        base_sha=self.fixture.base, candidate_id=name, marker="fixture", reconcile_only=False)
        bind_open_promotion_fixture(self.store, candidate, pr_number=2)
        self.remote.checks[self.fixture.head].append(check("promotion", self.fixture.head))
        op = self.flow.execute("merge_queue.start", {**common, "expected_revision": revision, "request_id": "prepare"}, self.caller)["result"]
        op = self.advance(op, "enqueue")
        self.remote.branches["main"] = self.fixture.head
        self.denied("PROMOTION_MAIN_MOVED", self.advance, op, "moved", workflow_run_id=101, run_attempt=1, artifact_id=77)
        self.assertNotIn(("check", self.fixture.tested), self.remote.writes)
        self.remote.branches["main"] = self.fixture.base
        old = self.remote.group_sha
        bare_tree = run(self.fixture.repo, "rev-parse", self.fixture.base + "^{tree}")
        wrong = run(self.fixture.repo, "commit-tree", bare_tree, "-p", self.fixture.base, "-p", self.fixture.head, "-m", "wrong tree")
        self.remote.group_sha = wrong
        self.remote.entries[2]["headCommit"]["oid"] = wrong
        self.remote.checks[wrong] = [check("promotion", wrong)]
        self.denied("PROMOTION_SOURCE_MISMATCH", self.advance, op, "wrong-tree", workflow_run_id=101, run_attempt=1, artifact_id=77)
        self.assertNotIn(("check", wrong), self.remote.writes)
        self.remote.group_sha = old
        self.remote.entries[2]["headCommit"]["oid"] = old
        result = self.reconcile(self.advance(op, "actual", workflow_run_id=101, run_attempt=1, artifact_id=77))
        self.assertEqual(result["state"], "MERGED")
        self.assertEqual(self.store.get(scope, "spec_activation", name)["activation_commit"], self.fixture.merge)

    def test_authorities_mark_check_permissions_and_queue_reads_separately(self):
        self.assertEqual(role_app_permissions("integrate")["checks"], "write")
        self.assertEqual(role_app_permissions("leader")["checks"], "read")
        calls = []
        def transport(method, url, headers, body):
            request = json.loads(body) if body else None
            calls.append((method, url, request))
            if method == "GET":
                return 200, {}, b'[{"type":"merge_queue"}]'
            if request["query"].startswith("query QueueProtection"):
                return 200, {}, b'{"data":{"repository":{"ref":{"name":"main","prefix":"refs/heads/","branchProtectionRule":{"isAdminEnforced":true,"allowsDeletions":false,"allowsForcePushes":false,"requiresLinearHistory":false,"requiresStatusChecks":true,"requiredStatusChecks":[{"context":"gate","app":{"databaseId":42}}]}}}}}'
            return 200, {}, b'{"data":{"repository":{"fullDatabaseId":"9876543210","pullRequest":{"id":"id","number":5,"isMergeQueueEnabled":true}}}}'
        adapter = GitHubAdapter("owner", "repo", transport=transport,
                               identities={"integrate": {"app_id": 42, "installation_id": 122, "token_ref": "testing", "actor_login": APP}},
                               token_provider=lambda ref: "synthetic-token")
        self.assertEqual(adapter.native_queue_entry(5)["repository_id"], 9876543210)
        self.assertEqual(calls[0][:2], ("POST", "https://api.github.com/graphql"))
        self.assertEqual(calls[0][2]["variables"], {"owner": "owner", "repo": "repo", "number": 5})
        protection = adapter.native_queue_protection("main")
        self.assertEqual(protection["required_status_checks"]["checks"], [{"context": "gate", "app_id": 42}])
        self.assertTrue(protection["protection"]["enforce_admins"]["enabled"])
        self.assertEqual(calls[-1][2]["variables"]["ref"], "refs/heads/main")

    def test_native_queue_start_accepts_the_unique_active_queue_on_a_later_page(self):
        target = "phase/current"
        gate = queue_gate_name("CoCo phase gate", target)
        rules = [{"type": kind, "ruleset_id": number, "ruleset_source_type": "Repository"}
                 for number in range(200, 250) for kind in ("deletion", "non_fast_forward")]
        rules.append({**self.remote.native_rules[0], "ruleset_id": 250, "ruleset_source_type": "Repository"})

        def transport(method, url, headers, body):
            if method == "GET":
                route = urlsplit(url)
                self.assertEqual((route.netloc, route.path),
                                 ("api.github.com", "/repos/owner/repo/rules/branches/phase%2Fcurrent"))
                query = parse_qs(route.query)
                size, = query.get("per_page", ["30"])
                page, = query.get("page", ["1"])
                size, page = int(size), int(page)
                start, end = (page - 1) * size, page * size
                response_headers = {}
                if end < len(rules):
                    next_url = f"{route.scheme}://{route.netloc}{route.path}?per_page={size}&page={page + 1}"
                    response_headers["Link"] = f'<{next_url}>; rel="next"'
                return 200, response_headers, json.dumps(rules[start:end]).encode()

            self.assertEqual((method, url), ("POST", "https://api.github.com/graphql"))
            request = json.loads(body)
            self.assertTrue(request["query"].startswith("query QueueProtection"))
            self.assertEqual(request["variables"], {"owner": "owner", "repo": "repo", "ref": f"refs/heads/{target}"})
            branch = {"isAdminEnforced": True, "allowsDeletions": False, "allowsForcePushes": False,
                      "requiresLinearHistory": False, "requiresStatusChecks": True,
                      "requiredStatusChecks": [{"context": check["context"], "app": {"databaseId": check["app_id"]}}
                                               for check in self.remote.required["checks"]]}
            ref = {"name": target, "prefix": "refs/heads/", "branchProtectionRule": branch}
            return 200, {}, json.dumps({"data": {"repository": {"ref": ref}}}).encode()

        adapter = GitHubAdapter("owner", "repo", transport=transport,
                               identities={"integrate": {"app_id": 42, "installation_id": 122, "token_ref": "testing", "actor_login": APP}},
                               token_provider=lambda ref: "synthetic-token")
        self.remote.native_queue_protection = adapter.native_queue_protection

        operation = self.start()
        self.assertEqual((operation["state"], operation["target"], operation["gate_name"]),
                         ("HEAD_VERIFIED", target, gate))
        self.assertEqual(self.remote.writes, [("check", self.fixture.head)])

    def test_graphql_enqueue_and_legacy_receipt_never_request_direct_merge(self):
        head = "a" * 40
        calls = []
        mutation_id = "stable-intent"
        entry = {"id": "entry", "position": 1, "state": "QUEUED", "enqueuedAt": "2026-12-01T00:00:00Z",
                 "enqueuer": BOT, "baseCommit": {"oid": "b" * 40}, "headCommit": {"oid": "c" * 40},
                 "pullRequest": {"id": "PR_node", "number": 5, "headRefOid": head, "baseRefName": "main"},
                 "jump": False, "mergeQueue": {"id": "queue-main", "repository": {"fullDatabaseId": "9876543210"}}}

        def transport(method, url, headers, body):
            calls.append((method, url, json.loads(body) if body else None))
            if method == "POST":
                return 200, {}, json.dumps({"data": {"enqueuePullRequest": {
                    "clientMutationId": mutation_id, "mergeQueueEntry": entry}}}).encode()
            return 200, {}, b'{"status":"enqueued"}'

        adapter = GitHubAdapter("owner", "repo", transport=transport,
                               identities={"integrate": {"app_id": 42, "installation_id": 122, "token_ref": "testing"}},
                               token_provider=lambda ref: "synthetic-token")
        self.assertEqual(adapter.enqueue_native_pull("PR_node", head, "stable-intent"), entry)
        self.assertEqual(adapter.native_enqueue_status(5, REQUEST_UUID, head),
                         {"status": "enqueued", "request_uuid": REQUEST_UUID})
        self.assertEqual(calls[0][:2], ("POST", "https://api.github.com/graphql"))
        self.assertIn("enqueuePullRequest(input:", calls[0][2]["query"])
        self.assertIn("enqueuer { __typename ... on Bot { id databaseId } }", calls[0][2]["query"])
        self.assertEqual(calls[0][2]["variables"], {"input": {"pullRequestId": "PR_node", "expectedHeadOid": head,
                                                             "clientMutationId": "stable-intent", "jump": False}})
        self.assertEqual(calls[1:], [("GET", f"https://api.github.com/repos/owner/repo/pulls/5/merge-async/{REQUEST_UUID}", None)])
        mutation_id = "different-marker"
        with self.assertRaises(delivery.DeliveryError) as wrong:
            adapter.enqueue_native_pull("PR_node", head, "stable-intent")
        self.assertEqual(wrong.exception.code, "GITHUB_WRITE_UNKNOWN")

    def test_graphql_errors_cannot_confirm_an_enqueue(self):
        def transport(method, url, headers, body):
            return 200, {}, b'{"errors":[{"message":"not authorized"}],"data":{"enqueuePullRequest":{"clientMutationId":"intent","mergeQueueEntry":{"id":"entry"}}}}'

        adapter = GitHubAdapter("owner", "repo", transport=transport,
                               identities={"integrate": {"app_id": 42, "installation_id": 122, "token_ref": "testing"}},
                               token_provider=lambda ref: "synthetic-token")
        with self.assertRaises(delivery.DeliveryError) as rejected:
            adapter.enqueue_native_pull("PR_node", "a" * 40, "intent")
        self.assertEqual(rejected.exception.code, "GITHUB_WRITE_UNKNOWN")

    def test_native_queue_actor_matches_the_exact_pinned_rest_bot_identity(self):
        protection = {"app_id": 42, "installation_id": 122, "actor_login": PINNED_APP}

        def make_adapter(rest_user):
            calls = []

            def transport(method, url, headers, body):
                calls.append((method, url))
                assert method == "GET"
                return 200, {}, json.dumps(rest_user).encode()

            adapter = GitHubAdapter("owner", "repo", transport=transport,
                identities={"integrate": {**protection, "token_ref": "testing"}},
                token_provider=lambda ref: "synthetic-token")
            return adapter, calls

        rest_bot = {"type": "Bot", "login": PINNED_APP, "node_id": PINNED_BOT["id"], "id": 363133561}
        adapter, calls = make_adapter(rest_bot)
        self.assertTrue(adapter.native_queue_actor_matches(protection, PINNED_BOT))
        self.assertEqual(calls, [("GET", "https://api.github.com/users/amindflow-integrate%5Bbot%5D")])
        self.assertEqual(rest_bot["login"], protection["actor_login"])

        wrong_type = {**PINNED_BOT, "__typename": "User"}
        adapter, calls = make_adapter(rest_bot)
        self.assertFalse(adapter.native_queue_actor_matches(protection, wrong_type))
        self.assertEqual(calls, [])

        wrong_node = {**PINNED_BOT, "id": "BOT_other"}
        adapter, calls = make_adapter(rest_bot)
        self.assertFalse(adapter.native_queue_actor_matches(protection, wrong_node))
        self.assertEqual(calls, [("GET", "https://api.github.com/users/amindflow-integrate%5Bbot%5D")])
