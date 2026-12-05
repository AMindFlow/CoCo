"""Use GitHub's native queue to enforce checks on the actual tested combination."""

from datetime import datetime
import re

from . import delivery
from .ci_checkout import checkout_binding, checkout_selection, evaluate_checkout
from .context import dependency_satisfied
from .errors import DeliveryError, require
from .github_flow import GitHubFlow, _gate_error, _require_branch, _required_text, _sha, _write_transaction
from .observability import correlation
from .permissions import require_distinct_role_apps, require_supported_permission
from .planned_handoff import assert_authority
from .release_flow import ReleaseFlow
from .serial_integration import _lease, _LEASE_KIND
from .storage import canonical, digest
from .verification import VerificationFlow


COMMANDS = {"merge_queue.start", "merge_queue.advance", "merge_queue.reconcile"}
_ROLE = "integrate"
_PENDING = "OPERATION_UNKNOWN"
_TERMINAL = {"MERGED", "REMOVED"}
NATIVE_QUEUE_REQUIRED = {
    "merge_method": "MERGE", "grouping_strategy": "ALLGREEN", "max_entries_to_build": 1,
    "max_entries_to_merge": 1, "min_entries_to_merge": 1,
}


def validate_queue_payload(command, payload):
    require(command in COMMANDS and isinstance(payload, dict), "INPUT_INVALID", "Unsupported native queue command")
    fields = {"scope_id", "request_id"}
    if command == "merge_queue.start":
        targets = payload.keys() & {"task_id", "candidate_id"}
        require(len(targets) == 1, "INPUT_INVALID", "Select one task PR or one frozen Candidate")
        fields |= targets
    else:
        fields.add("operation_id")
    for field in fields:
        _required_text(payload, field)
    if command != "merge_queue.reconcile":
        fields.add("expected_revision")
        require(type(payload.get("expected_revision")) is int and payload["expected_revision"] > 0,
                "INPUT_INVALID", "Supply the current row revision")
    if command == "merge_queue.advance" and payload.keys() & {"workflow_run_id", "run_attempt", "artifact_id"}:
        fields |= {"workflow_run_id", "run_attempt", "artifact_id"}
        try:
            checkout_selection({key: payload.get(key) for key in ("workflow_run_id", "run_attempt", "artifact_id")})
        except delivery.DeliveryError as error:
            raise _gate_error(error) from None
    require(payload.keys() == fields, "INPUT_INVALID", "Use the exact native queue command fields")


def queue_response(op):
    fields = {"operation_id", "state", "revision", "mode", "task_id", "candidate_id", "number", "target",
              "head_sha", "entry_id", "head_gate", "group", "merge_commit", "enqueue_request", "last_error"}
    result = {key: op[key] for key in fields if key in op}
    result["gate_name"] = op["protection"]["gate"]
    if op.get("pending"):
        result["pending_step"] = op["pending"]["step"]
    return {"accepted": True, "result": result, "events_cursor": op["events_cursor"]}


def _queue_policy(project, mode):
    github = project.get("policy", {}).get("github", {})
    configured = github.get("merge_queue")
    settings = configured.get(mode) if isinstance(configured, dict) else None
    require(isinstance(settings, dict) and settings.keys() == {"gate", "workflow_id", "workflow_path", "workflow_blob", "producer_job", "untrusted_step"}
            and isinstance(settings["gate"], str) and settings["gate"].strip()
            and type(settings["workflow_id"]) is int and settings["workflow_id"] > 0
            and isinstance(settings["workflow_path"], str)
            and re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml", settings["workflow_path"])
            and _sha(settings["workflow_blob"])
            and isinstance(settings["producer_job"], str) and settings["producer_job"].strip()
            and isinstance(settings["untrusted_step"], str) and settings["untrusted_step"].strip(),
            "GITHUB_QUEUE_POLICY_REQUIRED", "Configure the protected gate and approved merge group workflow blob")
    return settings


def queue_gate_name(prefix, target):
    return f"{prefix} [refs/heads/{_require_branch(target)}]"


def matches_native_queue_rules(rules):
    queue = [rule.get("parameters") or {} for rule in rules if rule.get("type") == "merge_queue"]
    return len(queue) == 1 and all(queue[0].get(key) == value for key, value in NATIVE_QUEUE_REQUIRED.items())


def _queue_protection(adapter, target, prefix):
    gate = queue_gate_name(prefix, target)
    details = {"target_ref": f"refs/heads/{target}", "required_check": gate,
               "available_degraded_modes": ["L2_pr_merge", "L2_ready_pr"]}
    try:
        actual = adapter.native_queue_protection(target)
    except (DeliveryError, delivery.DeliveryError) as error:
        if error.code == "GITHUB_QUEUE_PROTECTION_UNVERIFIED" or (
                error.code in {"GITHUB_HTTP_ERROR", "GITHUB_PROTECTION_UNAVAILABLE"}
                and error.details.get("status") in {403, 404}):
            raise DeliveryError("GITHUB_QUEUE_PROTECTION_UNVERIFIED", str(error),
                                details={**error.details, **details}) from None
        raise
    branch = actual["protection"]
    checks = actual["required_status_checks"]
    required = {(entry.get("context"), entry.get("app_id")) for entry in checks.get("checks", [])}
    if not (matches_native_queue_rules(actual["active_rules"])
            and branch.get("enforce_admins", {}).get("enabled") is True
            and all(branch.get(flag, {}).get("enabled") is False
                    for flag in ("allow_force_pushes", "allow_deletions", "required_linear_history"))
            and (gate, actual["app_id"]) in required):
        raise DeliveryError("GITHUB_QUEUE_PROTECTION_UNVERIFIED",
                            "Require an active single-entry MERGE queue and its exact required Integrate App gate",
                            details=details)
    projection = {"gate": gate, "app_id": actual["app_id"], "installation_id": actual["installation_id"],
                  "actor_login": actual["actor_login"], "required_checks": sorted(
                      [[name, app] for name, app in required if isinstance(name, str) and type(app) is int]),
                  "rules_digest": digest(actual)}
    return projection


def _instant(value):
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is not None:
            return instant
    except (TypeError, ValueError):
        pass
    raise DeliveryError("GITHUB_QUEUE_GROUP_UNVERIFIED", "GitHub did not provide an authoritative queue or workflow timestamp")


class MergeQueueFlow:
    """The native queue owns target ref atomicity; the Store owns intents and facts."""

    def __init__(self, store, adapter):
        self.store = store
        self.adapter = adapter
        self.github = GitHubFlow(store, adapter)
        self.release = ReleaseFlow(store, adapter)

    def _project(self, scope):
        project = self.store.get(scope, "project", scope)
        assert_authority(project)
        require_distinct_role_apps(project, getattr(self.adapter, "identity_mode", "distinct_role_apps"))
        configured = project["repository_id"]
        require(configured.isascii() and configured.isdecimal() and int(configured) > 0,
                "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
        require_supported_permission(project)
        return project

    def _inputs(self, scope, selection, *, for_write=False):
        project = self._project(scope)
        if "task_id" in selection:
            ident = selection["task_id"]
            task, pr = self.github._task_pr(scope, ident)
            lookup = self.github._prepare_read(scope, "pr.refresh", {"task_id": ident}, project, pr["revision"])
            attempt = lookup["attempt"]
            require(task["state"] in {"OUTPUT_READY", "VERIFYING"} and task.get("output_manifest_ref")
                    and attempt.get("terminal_confirmed") and attempt["state"] == "SUCCEEDED"
                    and all(dependency_satisfied(self.store.get(scope, "task", dep), task) for dep in task["dependencies"]),
                    "DEPENDENCY_UNSATISFIED", "Require a verified task attempt and completed integration dependencies")
            github = self.github._policy(project)
            require(github.get("pre_review_context", "head") == "head",
                    "GITHUB_QUEUE_HEAD_POLICY_REQUIRED", "This queue route requires independent PR head CI and Review")
            target = _require_branch(project["target_branch"])
            require(target.startswith("phase/") and target == pr["base_ref"], "INTEGRATION_TARGET_INVALID",
                    "Task PR must target its phase queue")
            return {"project": project, "target": target, "mode": "phase", "number": pr["number"], "source": pr["head_ref"],
                    "selection": {"task_id": ident}, "revision": pr["revision"], "lookup": lookup,
                    "checks": github.get("integration_checks"), "policy": _queue_policy(project, "phase")}
        ident = selection["candidate_id"]
        context = self.release._context(scope, ident)
        args, approval = self.release._authorizations(scope, context)
        candidate = context["candidate"]
        pull = self.release._find(scope, "promotion_pull", ident)
        if for_write:
            self.release.require_frozen_candidate_review(scope, context, pull=pull)
        policy = self.release._promotion_policy(project)
        require(pull is not None and pull["base"] == policy["main_ref"] and pull["head_sha"] == candidate["source_commit"]
                and pull["base_sha"] == candidate["main_base_sha"], "PROMOTION_PREFLIGHT_REQUIRED",
                "Open the exact frozen Candidate pull request before using the native queue")
        require((context["promotion"] or {}).get("state") != "PROMOTED", "STATE_CONFLICT", "Candidate already promoted")
        return {"project": project, "target": pull["base"], "mode": "promotion", "number": pull["number"],
                "source": pull["head"], "selection": {"candidate_id": ident}, "revision": context["candidate_revision"],
                "checks": policy["checks"], "context": context, "approval": approval, "arguments": args,
                "policy": _queue_policy(project, "promotion")}

    def _check_inputs(self, op, inputs):
        project = inputs["project"]
        require(project["epoch"] == op["authority_epoch"] and int(project["repository_id"]) == op["repository_id"]
                and inputs["target"] == op["target"] and inputs["number"] == op["number"] and inputs["source"] == op["source"]
                and digest(inputs["checks"]) == op["checks_policy_digest"] and inputs["policy"] == op["policy"],
                "EVIDENCE_STALE", "Project authority, queue policy, or pull request binding changed")
        if "task_id" in op:
            task = inputs["lookup"]["task"]
            require(task["task_revision"] == op["task_revision"] and task["current_attempt_id"] == op["attempt_id"],
                    "EVIDENCE_STALE", "Task revision or worker attempt changed")
        else:
            require(inputs["approval"]["release_authority_ref"] == op["approval_ref"]
                    and inputs["context"]["candidate"]["candidate_digest"] == op["candidate_digest"],
                    "EVIDENCE_STALE", "Candidate digest or approval changed")

    def _remote(self, inputs):
        remote = self.adapter.pull_request(_ROLE, inputs["number"])
        project = inputs["project"]
        require(remote["repository_id"] == remote["head_repository_id"] == int(project["repository_id"])
                and remote["number"] == inputs["number"] and remote["base_ref"] == inputs["target"]
                and remote["head_ref"] == inputs["source"] and not remote["draft"]
                and remote["state"] == "open" and remote["merged"] is False,
                "GITHUB_QUEUE_PR_CHANGED", "Require the exact open repository pull request and refs")
        if inputs["mode"] == "promotion":
            candidate = inputs["context"]["candidate"]
            require(remote["head_sha"] == candidate["source_commit"] and remote["base_sha"] == candidate["main_base_sha"]
                    and self.adapter.branch_sha(_ROLE, inputs["target"]) == candidate["main_base_sha"],
                    "PROMOTION_MAIN_MOVED", "Promotion refs differ from the frozen Candidate and main base")
        return remote

    def _head(self, scope, inputs, remote):
        head = remote["head_sha"]
        if inputs["mode"] == "phase":
            task = inputs["lookup"]["task"]
            for ref in [task["output_manifest_ref"], *task.get("required_object_refs", [])]:
                self.store.object_get(scope, ref)
            facts = self.github._observe_pr(inputs["project"], inputs["lookup"])
            require(facts["raw"]["pull_request"] == remote and facts["paths_valid"] and facts["ci"]["status"] == "PASS"
                    and facts["review"]["status"] == "PASS" and head in task.get("verified_git_commits", []),
                    "INTEGRATION_PR_GATE_BLOCKED", "Require trusted current PR head CI, Review and task Git output")
            verification = VerificationFlow(self.store, self.adapter).required_record(
                scope, inputs["project"], task["task_id"], base_sha=remote["base_sha"], head_sha=head)
            return {**facts, "verification_evidence_ref": verification}
        candidate = inputs["context"]["candidate"]
        require(self.adapter.commit_tree(_ROLE, head) == candidate["source_tree"]
                and self.adapter.is_ancestor(_ROLE, candidate["main_base_sha"], head),
                "PROMOTION_SOURCE_MISMATCH", "Frozen Candidate tree and ancestry differ from its GitHub source")
        return delivery.check_ci(head, inputs["checks"], self.adapter.check_runs(_ROLE, head))

    def _entry(self, op):
        snapshot = self.adapter.native_queue_entry(op["number"])
        require(all(snapshot.get(key) == op[field] for key, field in (
            ("repository_id", "repository_id"), ("number", "number"), ("head_sha", "head_sha"),
            ("head_ref", "source"), ("target", "target"), ("pull_request_id", "pull_request_id"), ("queue_id", "queue_id"),
        )), "GITHUB_QUEUE_PR_CHANGED", "Native queue no longer represents the bound pull request and head")
        return snapshot

    def _verify_entry(self, op, entry):
        require(isinstance(entry, dict), "GITHUB_QUEUE_ENTRY_UNCONFIRMED", "Require the exact native queue entry")
        pr = entry.get("pullRequest")
        require(isinstance(entry.get("id"), str) and bool(entry["id"]) and isinstance(pr, dict)
                and pr.get("id") == op["pull_request_id"] and type(pr.get("number")) is int and pr["number"] == op["number"]
                and pr.get("headRefOid") == op["head_sha"] and pr.get("baseRefName") == op["target"],
                "GITHUB_QUEUE_ENTRY_UNCONFIRMED", "Require the native queue entry for the bound pull request and head")
        if (op.get("pending") or {}).get("transport") == "graphql":
            queue = entry.get("mergeQueue")
            repository = queue.get("repository") if isinstance(queue, dict) else None
            require(entry.get("jump") is False and isinstance(repository, dict) and queue.get("id") == op["queue_id"]
                    and str(repository.get("fullDatabaseId")) == str(op["repository_id"]),
                    "GITHUB_QUEUE_ENTRY_UNCONFIRMED", "Require the bound native queue without jumping")
        require(self.adapter.native_queue_actor_matches(op["protection"], entry.get("enqueuer")),
                "GITHUB_QUEUE_ENTRY_UNCONFIRMED", "Require the exact entry enqueued by the Integrate App")
        return entry["id"]

    def _group(self, scope, op, inputs, payload):
        identity = checkout_selection({key: payload.get(key) for key in ("workflow_run_id", "run_attempt", "artifact_id")})
        run_id, attempt = identity["workflow_run_id"], identity["run_attempt"]
        remote = self._remote(inputs)
        require(remote["head_sha"] == op["head_sha"], "GITHUB_QUEUE_PR_CHANGED", "Pull request head changed")
        head_facts = self._head(scope, inputs, remote)
        snapshot = self._entry(op)
        entry = snapshot["entry"]
        require(entry and self._verify_entry(op, entry) == op["entry_id"] == snapshot["first_entry_id"],
                "GITHUB_QUEUE_GROUP_UNVERIFIED", "The bound entry must be first in the native queue")
        base = (entry.get("baseCommit") or {}).get("oid")
        group = (entry.get("headCommit") or {}).get("oid")
        run = self.adapter.workflow_attempt(_ROLE, run_id, attempt)
        path, branch = run.get("path"), run.get("head_branch")
        require(_sha(base) and _sha(group) and group != op["head_sha"]
                and run.get("id") == run_id and run.get("run_attempt") == attempt
                and run.get("workflow_id") == op["policy"]["workflow_id"] and isinstance(path, str)
                and path.split("@", 1)[0] == op["policy"]["workflow_path"] and run.get("event") == "merge_group"
                and run.get("head_sha") == group and run.get("status") == "completed" and run.get("conclusion") == "success"
                and _instant(entry.get("enqueuedAt")) <= _instant(run.get("run_started_at"))
                and (run.get("repository") or {}).get("id") == op["repository_id"] == (run.get("head_repository") or {}).get("id")
                and isinstance(branch, str) and branch.startswith(f"gh-readonly-queue/{op['target']}/")
                and self.adapter.branch_head(_ROLE, branch) == group,
                "GITHUB_QUEUE_GROUP_UNVERIFIED", "Require the live group ref and completed configured merge-group workflow")
        require(remote["base_sha"] == base == self.adapter.branch_sha(_ROLE, op["target"])
                and self.adapter.commit_parents(_ROLE, group) == [base, op["head_sha"]],
                "GITHUB_QUEUE_GROUP_UNVERIFIED", "Merge group must consist solely of the current base and reviewed pull request")
        tree = self.adapter.commit_tree(_ROLE, group)
        binding = checkout_binding(op["policy"], repository_id=op["repository_id"], head_sha=op["head_sha"],
                                   base_sha=base, tested_sha=group, workflow_commits=[base, op["head_sha"], group], group_ref=branch)
        receipt = self.adapter.checkout_evidence(_ROLE, binding, identity, run=run)
        checks = evaluate_checkout(inputs["checks"], self.adapter.check_runs(_ROLE, receipt["reported_sha"]), receipt, binding)
        require(all([item["name"], item["app_id"]] in op["protection"]["required_checks"] for item in checks["checks"]),
                "GITHUB_QUEUE_PROTECTION_UNVERIFIED", "The tested combination checks must be required from their exact Apps")
        proof = {"base_sha": base, "head_sha": op["head_sha"], "tested_sha": group, "tree": tree,
                 "checks": checks, "workflow_run_id": run_id, "run_attempt": attempt, "group_ref": branch,
                 "entry_id": op["entry_id"], "head_facts": head_facts}
        if inputs["mode"] == "promotion":
            candidate = inputs["context"]["candidate"]
            proof["promotion_preflight"] = delivery.check_promotion(candidate, current_main_sha=base,
                source_is_descendant=self.adapter.is_ancestor(_ROLE, base, op["head_sha"]), prospective_tree=tree,
                protection_verified=True, promotion_ci=checks, **inputs["arguments"])
        require(self._entry(op) == snapshot and self.adapter.branch_sha(_ROLE, op["target"]) == base
                and self.adapter.branch_head(_ROLE, branch) == group, "GITHUB_QUEUE_GROUP_UNVERIFIED",
                "The merge group or target changed during verification")
        if ref := head_facts.get("verification_evidence_ref"):
            current = VerificationFlow(self.store, self.adapter).required_record(
                scope, inputs["project"], inputs["selection"]["task_id"], base_sha=base, head_sha=op["head_sha"])
            require(current == ref, "EVIDENCE_STALE", "Combined verification changed before signing the native group")
        return proof

    def _register(self, scope, caller, request, fingerprint, inputs, remote, snapshot, protection):
        project = inputs["project"]
        repository = int(project["repository_id"])
        key = digest([repository, f"refs/heads/{inputs['target']}"])
        lease = _lease(self.store, key)
        require(not lease or lease["status"] == "RELEASED", "GITHUB_TARGET_BUSY", "Another operation holds this local target lease")
        operation = delivery.operation_marker("merge_queue", scope=scope, caller=caller.identity, request=request, fingerprint=fingerprint)
        data = {**inputs["selection"], "operation_id": operation, "scope_id": scope, "mode": inputs["mode"],
                "number": inputs["number"], "source": inputs["source"], "target": inputs["target"], "target_key": key,
                "repository_id": repository, "authority_epoch": project["epoch"], "state": "PREPARED", "policy": inputs["policy"],
                "head_sha": remote["head_sha"], "pull_request_id": snapshot["pull_request_id"], "queue_id": snapshot["queue_id"],
                "protection": protection, "checks_policy_digest": digest(inputs["checks"])}
        if inputs["mode"] == "phase":
            task = inputs["lookup"]["task"]
            data.update(task_revision=task["task_revision"], attempt_id=task["current_attempt_id"])
        else:
            data.update(candidate_digest=inputs["context"]["candidate"]["candidate_digest"],
                        approval_ref=inputs["approval"]["release_authority_ref"])
        self.store.put("authority", _LEASE_KIND, key, {"status": "HELD", "operation_id": operation, "scope_id": scope},
                       lease["revision"] if lease else None)
        kind = "pull_request.merge_queue" if inputs["mode"] == "phase" else "promotion.merge_queue"
        self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (operation, scope, kind, "PREPARED", canonical(data)))
        return self.store.put(scope, "merge_queue", operation, data, None)

    def _remember(self, caller, request, fingerprint, operation):
        self.github._save_response(caller, request, fingerprint, {"operation_id": operation})

    def _save(self, scope, op, **updates):
        project = self._project(scope)
        lease = _lease(self.store, op["target_key"])
        require(project["epoch"] == op["authority_epoch"] and lease and lease["status"] == "HELD"
                and lease["operation_id"] == op["operation_id"], "AUTHORITY_LOST", "The local target lease or authority changed")
        merged = {**op, **updates}
        operation = op["operation_id"]
        state = merged["state"]
        pending = merged.get("pending")
        fields = correlation(scope, {}, record=merged, store=self.store)
        merged["events_cursor"] = self.store.event(scope, "merge_queue.transition", {
            **fields, "state": state, "pending_step": pending["step"] if pending else None,
        })
        row = self.store.put(scope, "merge_queue", operation, merged, op["revision"])
        status = ("CONFIRMED" if state == "MERGED" else "REJECTED" if state == "REMOVED"
                  else "DISPATCHED" if pending else "PREPARED")
        self.store.db.execute("UPDATE outbox SET status=?,data=? WHERE id=?", (status, canonical(merged), operation))
        if state in _TERMINAL:
            self.store.put("authority", _LEASE_KIND, op["target_key"], {**lease, "status": "RELEASED"}, lease["revision"])
        return row

    def _pending(self, scope, op, step, *, proof=None):
        marker = delivery.operation_marker("native-queue-" + step, operation_id=op["operation_id"], proof=proof)
        pending = {"step": step, "marker": marker, "proof": proof}
        if step == "enqueue":
            pending["transport"] = "graphql"
        return self._save(scope, op, pending=pending)

    def _record(self, scope, op, result):
        with _write_transaction(self.store):
            self._project(scope)
            current = self.store.get(scope, "merge_queue", op["operation_id"])
            if not current.get("pending"):
                return current
            require(current["pending"] == op["pending"], "STATE_CONFLICT", "Queue intent changed before recording its result")
            step = op["pending"]["step"]
            if step == "head":
                return self._save(scope, current, state="HEAD_VERIFIED", pending=None, last_error=None, head_gate=result)
            if step == "enqueue":
                return self._save(scope, current, state="QUEUED", pending=None, last_error=None, entry_id=result)
            proof = op["pending"]["proof"]
            return self._save(scope, current, state="GROUP_VERIFIED", pending=None, last_error=None, head_facts=proof["head_facts"],
                              group={**{key: value for key, value in proof.items() if key != "head_facts"}, "gate_receipt": result})

    def _record_enqueue_request(self, scope, op, receipt):
        with _write_transaction(self.store):
            current = self.store.get(scope, "merge_queue", op["operation_id"])
            if not current.get("pending") or current.get("enqueue_request") == receipt:
                return current
            require(current["pending"] == op["pending"], "STATE_CONFLICT", "Native enqueue intent changed")
            if receipt["status"] == "failed":
                return self._save(scope, current, state="REMOVED", pending=None, enqueue_request=receipt)
            return self._save(scope, current, enqueue_request=receipt)

    def _apply_pending(self, scope, op, *, reconcile):
        pending = op["pending"]
        step = pending["step"]
        try:
            if step == "enqueue":
                if not reconcile:
                    entry = self.adapter.enqueue_native_pull(op["pull_request_id"], op["head_sha"], pending["marker"])
                else:
                    receipt = op.get("enqueue_request") or {}
                    if pending.get("transport") != "graphql" and receipt.get("request_uuid") and receipt["status"] == "pending":
                        observed = self.adapter.native_enqueue_status(op["number"], receipt["request_uuid"], op["head_sha"])
                        if observed:
                            op = self._record_enqueue_request(scope, op, observed)
                    if not op.get("pending"):
                        return op
                    entry = self._entry(op)["entry"]
                require(entry, _PENDING, "Native enqueue is not observed yet")
                result = self._verify_entry(op, entry)
            else:
                head = op["head_sha"] if step == "head" else pending["proof"]["tested_sha"]
                args = {"name": op["protection"]["gate"], "head_sha": head, "operation": pending["marker"]}
                result = self.adapter.find_queue_check(**args) if reconcile else self.adapter.post_queue_check(**args)
                require(result and type(result.get("id")) is int and result["id"] > 0,
                        _PENDING, "The exact native queue check is not observed yet")
        except (delivery.DeliveryError, DeliveryError, OSError) as exc:
            cause = {"cause_code": getattr(exc, "code", "GITHUB_IO_UNAVAILABLE")}
            status = getattr(exc, "details", {}).get("status")
            if type(status) is int and 100 <= status <= 599:
                cause["http_status"] = status
            with _write_transaction(self.store):
                current = self.store.get(scope, "merge_queue", op["operation_id"])
                if not current.get("pending"):
                    return current
                require(current["pending"] == pending, "STATE_CONFLICT", "Native queue intent changed")
                self._save(scope, current, last_error=cause)
                self.store.db.execute("UPDATE outbox SET status='UNKNOWN' WHERE id=?", (op["operation_id"],))
            raise DeliveryError(_PENDING, "Observe the prepared queue operation before attempting the next step",
                                details={"operation_id": op["operation_id"], "step": step, **cause}) from None
        return self._record(scope, op, result)

    def _observe_end(self, scope, op):
        remote = self.adapter.pull_request(_ROLE, op["number"])
        require(remote["repository_id"] == remote["head_repository_id"] == op["repository_id"]
                and remote["number"] == op["number"] and remote["head_sha"] == op["head_sha"]
                and remote["head_ref"] == op["source"] and remote["base_ref"] == op["target"],
                "GITHUB_QUEUE_PR_CHANGED", "Remote merge result does not match the queued pull request")
        if not remote["merged"]:
            snapshot = self._entry(op)
            if not snapshot["entry"]:
                require(snapshot["in_queue"] is False and snapshot["merged"] is False,
                        _PENDING, "Native queue membership and merge status are still being reconciled")
                if op["state"] == "QUEUED" or snapshot["closed"] is True:
                    return {"state": "REMOVED"}
                raise DeliveryError(_PENDING, "Check the final merge result after the verified entry leaves the queue")
            entry = snapshot["entry"]
            require(self._verify_entry(op, entry) == op["entry_id"], "GITHUB_QUEUE_ENTRY_UNCONFIRMED",
                    "A different native queue entry now occupies the pull request")
            group = op.get("group")
            if group and group["tested_sha"] != (entry.get("headCommit") or {}).get("oid"):
                return {"state": "QUEUED", "group": None}
            return {}
        require(op["state"] == "GROUP_VERIFIED", "INTEGRATION_RESULT_MISMATCH",
                "GitHub reports an external merge without a confirmed queue-group gate")
        group = op["group"]
        merge = remote["merge_commit_sha"]
        require(_sha(merge) and self.adapter.commit_parents(_ROLE, merge) == [group["base_sha"], op["head_sha"]]
                and self.adapter.commit_tree(_ROLE, merge) == group["tree"]
                and self.adapter.is_ancestor(_ROLE, merge, self.adapter.branch_sha(_ROLE, op["target"])),
                "INTEGRATION_RESULT_MISMATCH", "Actual merge does not match the verified native merge group")
        return {"state": "MERGED", "merge_commit": merge, "remote": remote}

    def _complete(self, scope, op, facts, inputs):
        saved = self._save(scope, op, **facts)
        if facts["state"] != "MERGED":
            return saved
        remote, merge, group = facts["remote"], facts["merge_commit"], op["group"]
        if op["mode"] == "phase":
            queue_proof = {**group, "write_mode": "native_merge_queue", "number": op["number"], "base_ref": op["target"],
                           "head_ref": op["source"], "repository_id": op["repository_id"], "merge_commit": merge,
                           "checks_policy_digest": op["checks_policy_digest"], "queue_policy_digest": digest(op["policy"]),
                           "verification_evidence_ref": op["head_facts"].get("verification_evidence_ref")}
            pr = {**op["head_facts"], "actual_merged": True, "remote_state": "closed", "included_in_phase": True,
                  "merge_commit": merge, "integration": queue_proof}
            pr["raw"] = {**pr["raw"], "actual_merge": remote}
            self.github._save_observation(scope, "pr.refresh", pr, inputs["lookup"])
        else:
            context = inputs["context"]
            candidate, approval = context["candidate"], inputs["approval"]
            proof = delivery.verify_promotion(candidate, main_commit=merge, main_tree=group["tree"], source_reachable=True,
                                             preflight=group["promotion_preflight"])
            prepared = self.release._save_preflight(scope, context, {"preflight": group["promotion_preflight"],
                "main_ref": op["target"], "policy_digest": digest(self.release._promotion_policy(inputs["project"])),
                "authority_epoch": op["authority_epoch"], "acceptance_ref": approval["acceptance_ref"],
                "release_authority_ref": op["approval_ref"], "native_queue_operation_id": op["operation_id"]})
            self.release._save_promotion(scope, {**context, "promotion": prepared}, {**proof, "write_mode": "native_merge_queue",
                                         "entry_id": op["entry_id"], "gate_receipt": group["gate_receipt"],
                                         "checkout_receipt_digest": group["checks"]["checkout_evidence"]["receipt_digest"]})
        return saved

    def execute(self, command, payload, caller):
        validate_queue_payload(command, payload)
        scope, request = payload["scope_id"], payload["request_id"]
        require(caller.role in {"operator", "leader"} and not caller.delegated
                and (caller.role == "operator" or caller.project_id == scope), "PERMISSION_REQUIRED",
                "Native queue requires an authenticated coordinator for this project")
        fingerprint = digest([command, payload])
        self._project(scope)
        prior = self.github._command(caller, request, fingerprint)
        if prior:
            return queue_response(self.store.get(scope, "merge_queue", prior["operation_id"]))
        try:
            return self._execute(scope, command, payload, caller, request, fingerprint)
        except delivery.DeliveryError as exc:
            raise _gate_error(exc) from None

    def _execute(self, scope, command, payload, caller, request, fingerprint):
        if command == "merge_queue.start":
            inputs = self._inputs(scope, payload, for_write=True)
            require(inputs["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Task PR or Candidate revision changed")
            protection = _queue_protection(self.adapter, inputs["target"], inputs["policy"]["gate"])
            remote = self._remote(inputs)
            head_facts = self._head(scope, inputs, remote)
            snapshot = self.adapter.native_queue_entry(inputs["number"])
            require(snapshot["repository_id"] == remote["repository_id"] and snapshot["number"] == remote["number"]
                    and snapshot["head_sha"] == remote["head_sha"] and snapshot["head_ref"] == remote["head_ref"]
                    and snapshot["target"] == remote["base_ref"] and snapshot["merged"] is False
                    and snapshot["enabled"] is True and snapshot["in_queue"] is False and snapshot["queue_id"]
                    and snapshot["pull_request_id"] and not snapshot["entry"], "GITHUB_QUEUE_PR_CHANGED",
                    "Require a live native merge queue and an unchanged pull request outside the queue")
            with _write_transaction(self.store):
                require(self._inputs(scope, payload, for_write=True) == inputs
                        and not self.github._command(caller, request, fingerprint),
                        "STATE_CONFLICT", "Queue inputs changed while collecting evidence")
                op = self._register(scope, caller, request, fingerprint, inputs, remote, snapshot, protection)
                self._remember(caller, request, fingerprint, op["operation_id"])
                op = self._pending(scope, {**op, "head_facts": head_facts}, "head")
            return queue_response(self._apply_pending(scope, op, reconcile=False))
        op = self.store.get(scope, "merge_queue", payload["operation_id"])
        reconcile = command == "merge_queue.reconcile"
        if not reconcile:
            require(op["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Native queue operation changed")
        if op.get("pending"):
            require(reconcile, _PENDING, "Reconcile the existing native queue action before advancing")
            return queue_response(self._apply_pending(scope, op, reconcile=True))
        if op["state"] in _TERMINAL or reconcile and op["state"] == "HEAD_VERIFIED":
            return queue_response(op)
        inputs = self._inputs(scope, op, for_write=not reconcile and op["state"] != "GROUP_VERIFIED")
        self._check_inputs(op, inputs)
        if op["state"] == "GROUP_VERIFIED" or reconcile:
            facts = self._observe_end(scope, op)
            if not facts:
                return queue_response(op)
            with _write_transaction(self.store):
                require(self._inputs(scope, op) == inputs, "STATE_CONFLICT", "Queue inputs changed before recording the result")
                return queue_response(self._complete(scope, op, facts, inputs))
        require(_queue_protection(self.adapter, op["target"], op["policy"]["gate"]) == op["protection"],
                "GITHUB_QUEUE_PROTECTION_UNVERIFIED", "Protected native queue configuration changed")
        if op["state"] == "HEAD_VERIFIED":
            require("workflow_run_id" not in payload, "INPUT_INVALID", "A group workflow can be bound only after enqueue")
            remote = self._remote(inputs)
            require(remote["head_sha"] == op["head_sha"] and not self._entry(op)["entry"], "GITHUB_QUEUE_PR_CHANGED",
                    "Recheck current pull request head and absent queue entry before enqueueing")
            self._head(scope, inputs, remote)
            step, proof = "enqueue", None
        else:
            step, proof = "group", self._group(scope, op, inputs, payload)
        with _write_transaction(self.store):
            require(self._inputs(scope, op, for_write=True) == inputs and not self.github._command(caller, request, fingerprint),
                    "STATE_CONFLICT", "Queue inputs changed before its remote action")
            self._remember(caller, request, fingerprint, op["operation_id"])
            op = self._pending(scope, op, step, proof=proof)
        return queue_response(self._apply_pending(scope, op, reconcile=False))
