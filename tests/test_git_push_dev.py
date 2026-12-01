import base64
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from adapters.github import GitHubAdapter
from controller.core import Caller
from controller.delivery import DeliveryError as RuntimeDeliveryError
from controller.errors import DeliveryError
from controller.git_push import GitBranchPush
from controller.github_flow import GitHubFlow
from controller.outputs import resolve_git_output
from controller.recovery import export_project, import_project, plan_recovery
from controller.storage import Store, canonical
from controller.workspaces import prepare_workspace


def git(path, *args, check=True):
    return subprocess.run(["git", "-C", str(path), *args], check=check, capture_output=True, text=True)


class _Provider:
    token = "coco-synthetic-secret-A6uc"
    git_https_proxy = None

    def __init__(self):
        self.requests = []

    def identities(self, repository, *, permissions_by_role):
        self.requests.append((repository, permissions_by_role))
        return {role: {"app_id": 12, "installation_id": 34, "token_ref": "configured"}
                for role in permissions_by_role}


class _Remote:
    owner = "Canonical"
    repo = "Bound"

    def __init__(self, path, provider):
        self.path = path
        self.provider = provider
        self.observations = []
        self.role = "develop"

    def branch_head(self, role, short):
        self.observations.append((role, short))
        result = git(self.path, "rev-parse", "--verify", f"refs/heads/{short}", check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def lease_token(self, role):
        assert role == self.role
        return self.provider.token


class BranchPushTest(TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.repo, self.remote_path = root / "repo", root / "remote.git"
        self.repo.mkdir()
        self.remote_path.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.remote_path, "init", "--bare")
        git(self.repo, "config", "user.name", "Local Test")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "owned").mkdir()
        self.base = self.commit(self.repo, "owned/base.txt", "base")
        git(self.repo, "tag", "keep")
        git(self.repo, "push", str(self.remote_path), "main", "refs/tags/keep")
        self.store = Store(root / "controller")
        self.addCleanup(self.store.close)
        self.project = self.store.put("p", "project", "p", {"project_id": "p", "workspace": str(self.repo),
                                      "repository_id": "42", "epoch": "owner-epoch", "control_status": "ACTIVE"}, None)
        self.store.put("p", "task", "t", {"task_id": "t", "task_revision": 1, "state": "PLANNED", "kind": "change",
                                            "role": "develop", "brief_digest": "brief", "owned_paths": ["owned"]}, None)
        self.short = "feature/non-default/task"
        self.ref = "refs/heads/" + self.short
        self.task = prepare_workspace(self.store, "p", "t", expected_revision=1, branch=self.short, base_commit=self.base)
        self.worktree = Path(self.task["workspace"])
        self.store.put("p", "attempt", "attempt", {"attempt_id": "attempt", "task_id": "t", "state": "SUCCEEDED",
                                                    "terminal_confirmed": True, "task_revision": self.task["task_revision"]}, None)
        self.head = self.commit(self.worktree, "owned/worker.txt", "worker")
        self.verify(self.head)
        self.provider = _Provider()
        self.remote = _Remote(self.remote_path, self.provider)
        self.flow = GitBranchPush(self.store, provider=self.provider, adapter_factory=self.adapter)
        self.caller = Caller("leader-token", "leader", "p")
        self.calls = []
        self.real_run = subprocess.run
        self.before_push = lambda: None
        self.ambiguous = False
        self.fail_via_proxy = False
        interception = patch("controller.git_push.subprocess.run", side_effect=self.intercept)
        interception.start()
        self.addCleanup(interception.stop)

    def commit(self, path, name, data):
        (path / name).write_text(data)
        git(path, "add", "--", name)
        git(path, "commit", "-m", data)
        return git(path, "rev-parse", "HEAD").stdout.strip()

    def verify(self, sha):
        item = resolve_git_output(self.store, self.project, self.task, sha)
        manifest = self.store.object_put("p", canonical({"outputs": [item]}))
        self.task = self.store.put("p", "task", "t", {**self.task, "state": "OUTPUT_READY", "current_attempt_id": "attempt",
                                  "output_manifest_ref": manifest, "verified_git_commits": [sha]}, self.task["revision"])

    def adapter(self, repository, *, role, identities, token_provider):
        self.assertEqual((repository, role, set(identities)), (42, self.remote.role, {self.remote.role}))
        self.assertIs(token_provider, self.provider)
        return self.remote

    def intercept(self, argv, *args, **kwargs):
        url = "https://github.com/Canonical/Bound.git"
        if url not in argv:
            env = kwargs.get("env", {})
            self.assertNotIn("COCO_GIT_PUSH_AUTH_HEADER", env)
            return self.real_run(argv, *args, **kwargs)
        self.calls.append(argv)
        self.assertEqual(argv[-2], url)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        raw = self.provider.token
        basic = base64.b64encode(("x-access-token:" + raw).encode()).decode()
        self.assertNotIn(raw, " ".join(argv))
        self.assertNotIn(basic, " ".join(argv))
        env = kwargs["env"]
        self.assertEqual(env["COCO_GIT_PUSH_AUTH_HEADER"], "Authorization: Basic " + basic)
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(env["GIT_CONFIG_SYSTEM"], os.devnull)
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
        for forbidden in ("HOME", "GIT_TRACE", "GIT_TRACE_CURL", "GIT_CONFIG_COUNT", "HTTPS_PROXY", "GITHUB_TOKEN"):
            self.assertNotIn(forbidden, env)
        for required in ("protocol.https.allow=always", "http.followRedirects=false", "http.sslVerify=true",
                         f"http.proxy={self.provider.git_https_proxy or ''}",
                         "credential.helper=", "--no-tags", "--no-verify"):
            self.assertIn(required, argv)
        self.assertNotIn(str(self.worktree), argv)
        self.assertTrue(Path(argv[3]).is_relative_to(self.store.root.resolve()))
        self.assertTrue(Path(argv[3], "config").is_file())
        self.assertNotIn("insteadOf", Path(argv[3], "config").read_text())
        self.assertFalse(self.store.db.in_transaction)
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox ORDER BY rowid DESC").fetchone()[0], "DISPATCHED")
        self.before_push()
        if self.fail_via_proxy:
            return self.real_run(argv, *args, **kwargs)
        lease = next(option for option in argv if option.startswith("--force-with-lease="))
        result = self.real_run(["git", "-C", argv[3], "push", "--porcelain", "--no-tags", lease, "--",
                                str(self.remote_path), argv[-1]], *args,
                               **{**kwargs, "env": {**env, "GIT_ALLOW_PROTOCOL": "file"}})
        if self.ambiguous:
            raise subprocess.TimeoutExpired(argv, 1)
        return result

    def payload(self, request="push"):
        return {"scope_id": "p", "task_id": "t", "expected_revision": self.task["revision"], "request_id": request}

    def test_phase_sync_only_rebinds_the_same_test_pr_after_confirmed_fast_forward(self):
        self.remote.role = "test"
        phase_ref = "phase/delivery"
        base = self.base
        git(self.repo, "switch", "-c", "feature/develop")
        development = self.commit(self.repo, "implementation.py", "protected phase implementation")
        git(self.repo, "switch", "-c", phase_ref, base)
        git(self.repo, "merge", "--no-ff", "--no-edit", development)
        phase = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "push", str(self.remote_path), phase_ref)
        self.project = self.store.put("p", "project", "p", {**self.project, "target_branch": phase_ref,
                                     "policy": {"github": {"pr_pairs": [{"test_task_id": "t", "develop_task_id": "d"}]}}},
                                     self.project["revision"])
        self.task = self.store.put("p", "task", "t", {**self.task, "role": "test"}, self.task["revision"])
        self.flow.execute(self.payload(), self.caller)
        original_output = self.task["output_manifest_ref"]
        old_pr = self.store.put("p", "github_pr", "t", {
            "number": 2, "remote_id": 22, "role": "test", "task_id": "t", "head_ref": self.short, "base_ref": phase_ref,
            "task_revision": self.task["task_revision"], "task_brief_digest": self.task["brief_digest"], "attempt_id": "attempt",
            "head_sha": self.head, "base_sha": base, "ci": {"status": "FAIL"}, "review_requests": [],
        }, None)
        self.store.put("p", "task", "d", {"task_id": "d", "role": "develop", "state": "DONE", "task_revision": 1,
                       "brief_digest": "dev-brief", "current_attempt_id": "dev-attempt"}, None)
        self.store.put("p", "github_pr", "d", {"number": 1, "task_revision": 1, "task_brief_digest": "dev-brief",
                       "attempt_id": "dev-attempt", "head_ref": "feature/develop", "base_ref": phase_ref,
                       "actual_merged": True, "merge_commit": phase, "integration": {"write_mode": "native_merge_queue",
                           "repository_id": 42, "number": 1, "head_ref": "feature/develop", "base_ref": phase_ref,
                           "head_sha": development, "merge_commit": phase}}, None)

        def pull_request(role, number):
            test = number == 2
            return {"number": number, "head_ref": self.short if test else "feature/develop", "base_ref": phase_ref,
                    "head_sha": self.remote.branch_head(role, self.short) if test else development, "base_sha": base,
                    "repository_id": 42, "head_repository_id": 42, "merged": not test,
                    "state": "open" if test else "closed", "merge_commit_sha": None if test else phase}

        self.remote.pull_request = pull_request
        self.remote.branch_sha = self.remote.branch_head
        self.remote.is_ancestor = lambda role, before, after: git(
            self.remote_path, "merge-base", "--is-ancestor", before, after, check=False).returncode == 0
        sync = GitHubFlow(self.store, self.remote).execute("pr.sync.prepare", {
            **self.payload("sync"), "expected_pr_revision": old_pr["revision"], "phase_commit": phase,
        }, self.caller)["result"]
        self.assertEqual(sync["state"], "READY")
        self.assertEqual(sync["worktree_base_commit"], phase)
        self.assertEqual(sync["workspace"], str(self.worktree))
        self.assertEqual(self.store.get("p", "github_pr", "t"), old_pr)
        git(self.worktree, "merge", "--no-ff", "--no-edit", phase)
        head = git(self.worktree, "rev-parse", "HEAD").stdout.strip()
        selected = resolve_git_output(self.store, self.project, sync, head)
        self.assertEqual(selected["commit"], head)
        self.store.put("p", "attempt", "second", {"attempt_id": "second", "task_id": "t", "state": "SUCCEEDED",
                       "task_revision": sync["task_revision"], "terminal_confirmed": True}, None)
        self.task = self.store.put("p", "task", "t", {**sync, "state": "OUTPUT_READY", "current_attempt_id": "second",
                                   "verified_git_commits": [head],
                                   "output_manifest_ref": self.store.object_put("p", canonical({"outputs": [selected]}))}, sync["revision"])
        self.ambiguous = True
        with self.assertRaises(DeliveryError) as error:
            self.flow.execute(self.payload("branch-push:push-sync"), self.caller)
        self.assertEqual(error.exception.code, "OPERATION_UNKNOWN")
        self.assertEqual(self.store.get("p", "github_pr", "t"), old_pr)
        response = self.flow.reconcile({"scope_id": "p", "task_id": "t", "request_id": "observe-sync",
                                        "original_request_id": "push-sync"}, self.caller)["result"]
        current = self.store.get("p", "github_pr", "t")
        self.assertEqual((current["number"], current["head_ref"], current["head_sha"], current["attempt_id"]),
                         (old_pr["number"], self.short, head, "second"))
        self.assertEqual(response["pr_revision"], current["revision"])
        self.assertNotIn("ci", current)
        self.assertEqual(json.loads(self.store.object_get("p", current["previous_pr_ref"])), old_pr)
        self.assertEqual(json.loads(self.store.object_get("p", sync["previous_task_ref"]))["output_manifest_ref"], original_output)
        self.assertEqual(len(self.calls), 2)

    def test_app_push_only_updates_bound_ref_with_compare_and_swap(self):
        git(self.repo, "config", "url.file:///unexpected.insteadOf", "https://github.com/")
        git(self.repo, "branch", "unrelated", self.base)
        payload = self.payload()
        with patch.dict(os.environ, {"GIT_TRACE_CURL": "1", "GITHUB_TOKEN": "unrelated-token"}):
            first = self.flow.execute(payload, self.caller)
        self.assertEqual(first["result"]["head_sha"], self.head)
        self.assertEqual(first["result"]["evidence"], "git_update_and_remote_head")
        self.assertEqual(first, self.flow.execute(payload, self.caller))
        self.assertIn(f"--force-with-lease={self.ref}:", self.calls[0])
        previous = self.head
        new = self.commit(self.worktree, "owned/worker.txt", "worker next")
        self.verify(new)
        self.flow.execute(self.payload("next"), self.caller)
        self.assertIn(f"--force-with-lease={self.ref}:{previous}", self.calls[1])
        self.assertEqual(self.remote.branch_head("develop", self.short), new)
        refs = git(self.remote_path, "for-each-ref", "--format=%(refname)").stdout.splitlines()
        self.assertCountEqual(refs, [self.ref, "refs/heads/main", "refs/tags/keep"])
        records = "\n".join(self.store.db.iterdump())
        self.assertNotIn(self.provider.token, records)
        self.assertNotIn(base64.b64encode(("x-access-token:" + self.provider.token).encode()).decode(), records)
        self.assertTrue(all(entry == (42, {"develop": {"contents": "write"}}) for entry in self.provider.requests))

    def test_first_push_does_not_adopt_existing_branch_with_same_sha(self):
        git(self.repo, "push", str(self.remote_path), self.ref)
        with self.assertRaisesRegex(DeliveryError, "Remote branch does not match") as blocked:
            self.flow.execute(self.payload(), self.caller)
        self.assertEqual(blocked.exception.code, "BRANCH_REMOTE_CONFLICT")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.find("p", "branch_push"), [])

    def test_invalid_proxy_config_blocks_branch_push_before_app_identity_or_remote_git(self):
        config_path = self.store.root / "github-apps.json"
        config_path.write_text(json.dumps({
            "schema_version": 1,
            "git_https_proxy": "http://proxy.example:3128",
            "apps": {"develop": {
                "app_id": 8, "installation_id": 72, "private_key_path": "unused.pem",
                "repository_ids": [42], "permissions": {"contents": "write"},
            }},
        }), encoding="utf-8")
        config_path.chmod(0o600)
        self.flow.provider = None

        with patch("adapters.github_auth._http", side_effect=AssertionError("invalid config must precede token requests")):
            with self.assertRaises(RuntimeDeliveryError) as rejected:
                self.flow.execute(self.payload(), self.caller)

        self.assertEqual(rejected.exception.code, "GITHUB_APP_CONFIG_INVALID")
        self.assertEqual(self.calls, [])

    def test_confirmed_remote_fact_and_its_git_objects_are_portable(self):
        result = self.flow.execute(self.payload(), self.caller)["result"]
        package = self.store.root / "handoff.coco"
        target = Store(self.store.root / "target")
        self.addCleanup(target.close)
        key = bytes(range(32))
        export_project(self.store, "p", package, key=key)
        import_project(target, package, "received", key=key)
        owner = target.find("received", "branch_push")[0]
        self.assertEqual((owner["app_id"], owner["installation_id"], owner["head_sha"]), (12, 34, self.head))
        self.assertNotIn("authority_epoch", owner)
        self.assertEqual(target.get("received", "project", "received")["authority_status"], "RECOVERY_READ_ONLY")
        receipt_ref = result["git_output_receipt_ref"]
        receipt = json.loads(target.object_get("received", receipt_ref))
        patch_ref = receipt["objects"][0]["ref"]
        self.assertEqual(target.object_get("received", patch_ref), self.store.object_get("p", patch_ref))
        plan = plan_recovery(target, "received")
        self.assertTrue(any(fact.get("operation_id") == result["operation_id"] for fact in plan["remote_facts"]))
        self.assertEqual(plan["remote_operations_to_reconcile"], [])

    def test_git_lease_blocks_concurrent_creation_even_at_requested_sha(self):
        for competing in (self.base, self.head):
            with self.subTest(competing=competing):
                def competitor():
                    git(self.repo, "push", str(self.remote_path), f"{competing}:{self.ref}")
                self.before_push = competitor
                with self.assertRaises(DeliveryError) as rejected:
                    self.flow.execute(self.payload(competing), self.caller)
                self.assertEqual(rejected.exception.code, "BRANCH_REMOTE_CONFLICT")
                self.assertEqual(self.remote.branch_head("develop", self.short), competing)
                self.assertEqual(self.store.find("p", "branch_push"), [])
                git(self.remote_path, "update-ref", "-d", self.ref)

    def test_unknown_response_is_reconciled_without_repeating_push(self):
        self.ambiguous = True
        worker = Caller("worker-identity", "develop", "p", "t")
        original = {**self.payload(), "request_id": "branch-push:push"}
        with self.assertRaises(DeliveryError) as unknown:
            self.flow.execute(original, worker)
        self.assertEqual(unknown.exception.code, "OPERATION_UNKNOWN")
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox").fetchone()[0], "UNKNOWN")
        with self.assertRaises(DeliveryError) as second_request:
            self.flow.execute(self.payload("fresh"), self.caller)
        self.assertEqual(second_request.exception.code, "OPERATION_UNKNOWN")
        result = self.flow.reconcile({"scope_id": "p", "task_id": "t", "request_id": "reconcile",
                                      "original_request_id": "push"}, self.caller)
        self.assertEqual(result["result"]["evidence"], "reconciled_remote_head")
        self.assertEqual(result["result"]["original_caller_identity"], worker.identity)
        self.assertEqual(result["result"]["operation_id"], unknown.exception.details["operation_id"])
        self.assertEqual(self.flow.execute(original, worker)["result"]["operation_id"], result["result"]["operation_id"])
        self.assertEqual(len(self.calls), 1)

    def test_refused_loopback_connect_stays_unknown_without_repeating_business_push(self):
        requests = []
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(5)
            self.provider.git_https_proxy = f"http://127.0.0.1:{listener.getsockname()[1]}"

            def refuse_connect():
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(5)
                    data = bytearray()
                    while b"\r\n\r\n" not in data:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        data.extend(chunk)
                    requests.append(bytes(data))
                    connection.sendall(b"HTTP/1.1 502 Proxy refused CONNECT\r\nContent-Length: 0\r\n\r\n")

            server = Thread(target=refuse_connect, daemon=True)
            server.start()
            self.fail_via_proxy = True
            with self.assertRaises(DeliveryError) as unknown:
                self.flow.execute(self.payload(), self.caller)
            server.join(timeout=5)

        self.assertEqual(unknown.exception.code, "OPERATION_UNKNOWN")
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox").fetchone()[0], "UNKNOWN")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].lower().startswith(b"connect github.com:443 http/"))
        self.assertNotIn(b"authorization:", requests[0].lower())
        self.assertNotIn(self.provider.token.encode(), requests[0])
        self.assertIsNone(self.remote.branch_head("develop", self.short))

    def test_wrong_caller_changed_head_unowned_commit_and_fence_stop_before_git(self):
        with self.assertRaises(DeliveryError) as wrong_role:
            self.flow.execute(self.payload(), Caller("worker", "test", "p", "t"))
        self.assertEqual(wrong_role.exception.code, "PERMISSION_REQUIRED")
        extra = self.commit(self.worktree, "outside.txt", "outside task")
        with self.assertRaises(DeliveryError) as stale:
            self.flow.execute(self.payload(), self.caller)
        self.assertEqual(stale.exception.code, "EVIDENCE_STALE")
        with self.assertRaises(DeliveryError) as outside:
            self.verify(extra)
        self.assertEqual(outside.exception.code, "PR_PATH_SCOPE_VIOLATION")
        self.store.put("p", "project", "p", {**self.project, "authority_status": "RELINQUISHED"}, self.project["revision"])
        with self.assertRaises(DeliveryError) as fenced:
            self.flow.execute(self.payload(), self.caller)
        self.assertEqual(fenced.exception.code, "AUTHORITY_LOST")
        self.assertEqual(self.calls, [])


class RepositoryBindingTest(TestCase):
    def test_numeric_resolution_and_exact_ref_use_the_same_role_app(self):
        calls = []
        head = "a" * 40

        def http(method, url, headers, body):
            calls.append((method, url, headers["Authorization"]))
            if url.endswith("/repositories/42"):
                payload = {"id": 42, "owner": {"login": "Canonical"}, "name": "Renamed"}
            elif url.endswith("feature%2Ftask"):
                payload = {"ref": "refs/heads/feature/task", "object": {"type": "commit", "sha": head}}
            else:
                return 404, {}, b""
            return 200, {}, json.dumps(payload).encode()

        adapter = GitHubAdapter.for_repository_id(42, role="develop", transport=http,
                    identities={"develop": {"app_id": 12, "installation_id": 34, "token_ref": "config"}},
                    token_provider=lambda reference: "synthetic-role-token")
        self.assertEqual((adapter.owner, adapter.repo), ("Canonical", "Renamed"))
        self.assertEqual(adapter.branch_head("develop", "feature/task"), head)
        self.assertIsNone(adapter.branch_head("develop", "feature/missing"))
        self.assertEqual(calls[0][1], "https://api.github.com/repositories/42")
        self.assertTrue(all(entry[0] == "GET" and entry[2] == "Bearer synthetic-role-token" for entry in calls))
