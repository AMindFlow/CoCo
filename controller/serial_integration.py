"""Coordinate protected serial merges across projects sharing a target ref."""

import json

from . import delivery
from .context import dependency_satisfied
from .errors import DeliveryError, require
from .github_flow import (GitHubFlow, _gate_error, _missing_protection, _require_branch, _required_text, _sha,
                          _write_transaction, classic_protection_enabled)
from .permissions import require_distinct_role_apps, require_github_identity_mode, require_supported_permission
from .planned_handoff import assert_authority
from .storage import canonical, digest
from .verification import VerificationFlow


COMMANDS = {"pr.integrate", "pr.integrate.reconcile", "promotion.apply", "promotion.apply.reconcile"}
_ROLE = "integrate"
_LEASE_KIND = "github_target_lease"


def validate_serial_protection(raw, checks):
    protection = raw["protection"]
    restrictions = protection.get("restrictions") or {}
    status = raw["required_status_checks"]
    applications = [app.get("id") for app in restrictions.get("apps", [])]
    require(applications == [raw["app_id"]] and restrictions.get("users") == [] and restrictions.get("teams") == []
            and protection.get("enforce_admins", {}).get("enabled") is True
            and all(protection.get(flag, {}).get("enabled") is False
                    for flag in ("allow_force_pushes", "allow_deletions", "required_linear_history"))
            and status.get("strict") is True, "GITHUB_SINGLE_WRITER_UNVERIFIED",
            "Target needs verified admin-enforced branch protection with one Integrate App writer and strict status checks")
    registered = {(entry.get("context"), entry.get("app_id")) for entry in status.get("checks", [])}
    require(all(type(check["app_id"]) is int and check["app_id"] > 0 and (check["name"], check["app_id"]) in registered
                for check in checks["checks"]), "GITHUB_SINGLE_WRITER_UNVERIFIED",
            "The protected target must require the tested checks from their pinned GitHub Apps")
    return {"app_id": raw["app_id"], "installation_id": raw["installation_id"], "digest": digest(raw),
            "required_checks": [{"name": item["name"], "app_id": item["app_id"]} for item in checks["checks"]]}


def validate_standard_pr_protection(raw, checks):
    protection = (raw or {}).get("protection") or {}
    status = (raw or {}).get("required_status_checks") or {}
    code = "GITHUB_BRANCH_PROTECTION_UNVERIFIED"
    require(classic_protection_enabled(protection)
            and (protection.get("required_linear_history") or {}).get("enabled") is False
            and status.get("strict") is True, code,
            "Tier 2 requires admin-enforced classic protection, strict checks, and merge commits")
    required = [(check["name"], check["app_id"]) for check in checks["checks"]]
    registered = {(entry.get("context"), entry.get("app_id")) for entry in status.get("checks") or []}
    require(all(type(app) is int and app > 0 and (name, app) in registered for name, app in required),
            code, "The target must require the tested checks from their pinned GitHub Apps")
    return {"app_id": raw["app_id"], "installation_id": raw["installation_id"], "digest": digest(raw),
            "required_checks": [{"name": name, "app_id": app} for name, app in required]}


def _protection(adapter, target, checks, standard_pr):
    if not standard_pr:
        return validate_serial_protection(adapter.serial_protection(target), checks)
    try:
        raw = adapter.serial_protection(target)
    except (DeliveryError, delivery.DeliveryError) as error:
        if not _missing_protection(error):
            raise
        raise DeliveryError("GITHUB_BRANCH_PROTECTION_UNVERIFIED",
                            "Tier 2 requires verified classic branch protection", details=error.details) from None
    return validate_standard_pr_protection(raw, checks)


def observe_combination(adapter, *, repository_id, number, target, source, head, required_checks, base=None,
                        expected_tree=None, standard_pr=False):
    """Capture CI for the real test merge, pinned to both current input commits."""
    remote = adapter.pull_request(_ROLE, number)
    tip = adapter.branch_sha(_ROLE, target)
    require(base is None or tip == base, "PROMOTION_MAIN_MOVED", "Main no longer matches the frozen base")
    require(remote["number"] == number and remote["repository_id"] == remote["head_repository_id"] == repository_id
            and remote["base_ref"] == target and remote["head_ref"] == source and remote["base_sha"] == tip
            and remote["head_sha"] == head and remote["state"] == "open" and not remote["draft"] and not remote["merged"],
            "INTEGRATION_PR_CHANGED", "Require an open independent PR at the exact current head and base")
    tested = remote["merge_commit_sha"]
    require(_sha(tested) and adapter.commit_parents(_ROLE, tested) == [tip, head],
            "INTEGRATION_COMBINATION_UNVERIFIED", "The GitHub test merge must have the exact base and PR head as parents")
    tree = adapter.commit_tree(_ROLE, tested)
    require(expected_tree is None or tree == expected_tree, "PROMOTION_SOURCE_MISMATCH",
            "The GitHub test merge does not preserve the frozen Candidate tree")
    relationship = {"kind": "serial_integration", "target_sha": head, "tested_sha": tested,
                    "base_sha": tip, "evidence_ref": remote["url"]}
    checked = delivery.check_ci(head, required_checks, adapter.check_runs(_ROLE, tested),
                                tested_sha=tested, sha_relationship=relationship)
    protection = _protection(adapter, target, checked, standard_pr)
    return {"base_sha": tip, "head_sha": head, "tested_sha": tested, "tree": tree, "checks": checked,
            "protection": protection, "pr": remote}


def _outbox(store, operation):
    row = store.db.execute("SELECT scope,kind,status,data FROM outbox WHERE id=?", (operation,)).fetchone()
    require(row is not None, "NOT_FOUND", "Serial integration operation was not found")
    return {**dict(row), "data": json.loads(row["data"])}


def _save_outbox(store, operation, status, data):
    store.db.execute("UPDATE outbox SET status=?,data=? WHERE id=?", (status, canonical(data), operation))


def _lease(store, target_key):
    data = store.db.execute("SELECT data,revision FROM records WHERE scope='authority' AND kind=? AND id=?",
                            (_LEASE_KIND, target_key)).fetchone()
    return {**json.loads(data["data"]), "revision": data["revision"]} if data else None


def target_held(store, scope, candidate_id):
    return store.db.execute("SELECT 1 FROM outbox WHERE scope=? AND kind IN ('promotion.apply','promotion.merge_queue')"
                            " AND json_extract(data,'$.candidate_id')=? AND status IN ('PREPARED','DISPATCHED','UNKNOWN')",
                            (scope, candidate_id)).fetchone() is not None


def validate_serial_payload(command, payload):
    require(command in COMMANDS and isinstance(payload, dict), "INPUT_INVALID", "Unsupported protected merge command")
    identity = "task_id" if command.startswith("pr.") else "candidate_id"
    fields = {"scope_id", "request_id", identity}
    if command.endswith(".reconcile"):
        fields.add("original_request_id")
        _required_text(payload, "original_request_id")
    else:
        fields.add("expected_revision")
        require(type(payload.get("expected_revision")) is int and payload["expected_revision"] > 0,
                "INPUT_INVALID", "A positive expected revision is required")
    require(payload.keys() == fields, "INPUT_INVALID", "Use the protected merge command's exact input fields")
    for key in ("scope_id", "request_id", identity):
        _required_text(payload, key)


class SerialIntegration:
    """Persist target ownership and the tested combination before the GitHub write."""

    def __init__(self, store, adapter):
        self.store = store
        self.adapter = adapter
        self.github = GitHubFlow(store, adapter)

    def _project(self, scope):
        project = self.store.get(scope, "project", scope)
        assert_authority(project)
        repository = project["repository_id"]
        require(repository.isascii() and repository.isdecimal() and int(repository) > 0,
                "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
        require_supported_permission(project)
        return project, int(repository)

    def _read_inputs(self, command, scope, ident, expected):
        project, repository = self._project(scope)
        if command == "pr.integrate":
            policy = self.github._policy(project)
            standard_pr = policy.get("delivery_tier", "tier3") == "tier2_standard_pr"
            if standard_pr:
                require(policy.get("merge_policy", "L1_merge_queue") == "L2_pr_merge", "MERGE_POLICY_MISMATCH",
                        "Tier 2 protected PR integration requires L2_pr_merge")
        code = "GITHUB_TARGET_CAS_UNVERIFIED" if command == "pr.integrate" else "PROMOTION_EXCLUSIVE_WRITER_UNVERIFIED"
        require(callable(getattr(self.adapter, "merge_pull_request_at_base", None)), code,
                "The protected target needs a merge operation that checks the expected base atomically")
        if command == "pr.integrate":
            if standard_pr:
                task, pr = self.github._task_pr(scope, ident)
                require(task["task_revision"] == expected, "STATE_CONFLICT", "Task input revision changed")
                lookup = self.github._pr_observation_inputs(scope, task, pr)
            else:
                lookup = self.github._prepare_read(scope, "pr.refresh", {"task_id": ident}, project, expected)
            task, pr, attempt = (lookup[key] for key in ("task", "pr", "attempt"))
            require(task["state"] in {"OUTPUT_READY", "VERIFYING"} and task.get("output_manifest_ref")
                    and attempt.get("terminal_confirmed") and attempt["state"] == "SUCCEEDED"
                    and all(dependency_satisfied(self.store.get(scope, "task", dep), task) for dep in task["dependencies"]),
                    "DEPENDENCY_UNSATISFIED", "The current attempt and all integration prerequisites must be complete")
            target = _require_branch(project["target_branch"])
            require((standard_pr or target.startswith("phase/")) and pr["base_ref"] == target,
                    "INTEGRATION_TARGET_INVALID", "Task PRs may merge only into their protected project target")
            return {"project": project, "repository_id": repository, "target": target, "lookup": lookup,
                    "checks": policy.get("integration_checks"), "identity": {"task_id": ident}, "number": pr["number"],
                    "source": pr["head_ref"], "base": None, "expected_tree": None, "standard_pr": standard_pr}
        from .release_flow import ReleaseFlow
        release = ReleaseFlow(self.store, self.adapter)
        context = release._context(scope, ident)
        require(context["candidate_revision"] == expected, "STATE_CONFLICT", "Candidate revision changed")
        pull = release._find(scope, "promotion_pull", ident)
        reviewed = release.require_frozen_candidate_review(scope, context, pull=pull)
        prepared = context["promotion"]
        require(prepared and prepared["state"] == "PREPARED" and prepared.get("serial_pr_number"),
                "PROMOTION_PREFLIGHT_REQUIRED", "Persist preflight for the protected promotion PR before merging")
        require(not reviewed or pull is not None and prepared["serial_pr_number"] == reviewed["number"]
                and prepared["serial_head_ref"] == reviewed["head_ref"] and prepared["main_ref"] == reviewed["base_ref"],
                "CANDIDATE_REVIEW_UNCONFIRMED", "Promotion preflight must bind the reviewed pull request")
        candidate = context["candidate"]
        arguments, approval = release._authorizations(scope, context)
        policy = release._promotion_policy(project)
        require(prepared["policy_digest"] == digest(policy) and prepared["authority_epoch"] == project["epoch"]
                and prepared["acceptance_ref"] == approval["acceptance_ref"]
                and prepared["release_authority_ref"] == approval["release_authority_ref"],
                "PROMOTION_PREFLIGHT_STALE", "Candidate approval or target policy changed after preflight")
        return {"project": project, "repository_id": repository, "target": prepared["main_ref"], "release": context,
                "checks": policy["checks"], "identity": {"candidate_id": ident}, "number": prepared["serial_pr_number"],
                "source": prepared["serial_head_ref"], "base": candidate["main_base_sha"],
                "expected_tree": candidate["source_tree"], "expected_head": candidate["source_commit"],
                "arguments": arguments}

    def _reserve(self, scope, command, request, fingerprint, caller, inputs):
        key = digest([inputs["repository_id"], f"refs/heads/{inputs['target']}"])
        lease = _lease(self.store, key)
        require(lease is None or lease["status"] == "RELEASED", "GITHUB_TARGET_BUSY",
                "Another operation holds the repository-wide target lock")
        operation = delivery.operation_marker(command, scope=scope, caller=caller.identity, request=request, fingerprint=fingerprint)
        data = {**inputs["identity"], "scope_id": scope, "repository_id": inputs["repository_id"],
                "target": inputs["target"], "number": inputs["number"], "source": inputs["source"], "target_key": key,
                "authority_epoch": inputs["project"]["epoch"], "expected_revision": inputs["expected_revision"],
                "write_mode": "atomic_base"}
        if command == "pr.integrate":
            data["task_revision"] = inputs["lookup"]["task"]["task_revision"]
        self.store.put("authority", _LEASE_KIND, key, {"status": "HELD", "operation_id": operation, "scope_id": scope},
                       lease["revision"] if lease else None)
        self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (operation, scope, command, "PREPARED", canonical(data)))
        self.store.db.execute("INSERT INTO commands VALUES(?,?,?,?)",
                              (caller.identity, request, fingerprint, canonical({"operation_id": operation})))
        return operation, data

    def _check_hold(self, operation, data):
        project, repository = self._project(data["scope_id"])
        lease = _lease(self.store, data["target_key"])
        require(lease and lease["status"] == "HELD" and lease["operation_id"] == operation
                and project["epoch"] == data["authority_epoch"] and repository == data["repository_id"],
                "AUTHORITY_LOST", "Target lease, repository, or authority changed")
        return lease

    def _observe(self, command, inputs):
        standard_pr = inputs.get("standard_pr", False)
        if command == "pr.integrate":
            task = inputs["lookup"]["task"]
            scope = inputs["project"]["project_id"]
            for ref in [task["output_manifest_ref"], *task.get("required_object_refs", [])]:
                self.store.object_get(scope, ref)
            facts = self.github._observe_pr(inputs["project"], inputs["lookup"])
            require(facts["ci"]["status"] == "PASS" and (standard_pr or facts["review"]["status"] == "PASS") and facts["paths_valid"]
                    and facts["head_sha"] in task.get("verified_git_commits", []),
                    "INTEGRATION_PR_GATE_BLOCKED", "The current independent PR needs valid paths, verified output, CI, and Review")
            head = facts["head_sha"]
            if standard_pr:
                policy = self.github._policy(inputs["project"])
                facts["review_source"] = self.github._pr_review_source(scope, policy, facts)
        else:
            facts = None
            head = inputs["expected_head"]
        combination = observe_combination(self.adapter, repository_id=inputs["repository_id"], number=inputs["number"],
                                          target=inputs["target"], source=inputs["source"], head=head,
                                          required_checks=inputs["checks"], base=inputs["base"],
                                          expected_tree=inputs["expected_tree"], standard_pr=standard_pr)
        if facts:
            require(facts["raw"]["pull_request"] == combination["pr"], "EVIDENCE_STALE",
                    "The PR changed between source and integration checks")
            combination["verification_evidence_ref"] = VerificationFlow(self.store, self.adapter).required_record(
                scope, inputs["project"], task["task_id"], base_sha=combination["base_sha"], head_sha=head)
            if standard_pr:
                combination.update(delivery_tier="tier2_standard_pr", review_source=facts["review_source"])
        else:
            candidate = inputs["release"]["candidate"]
            require(self.adapter.commit_tree(_ROLE, head) == candidate["source_tree"], "PROMOTION_SOURCE_MISMATCH",
                    "Frozen Candidate tree does not match its source commit")
            live = delivery.check_promotion(candidate, current_main_sha=combination["base_sha"],
                                            source_is_descendant=self.adapter.is_ancestor(_ROLE, combination["base_sha"], head),
                                            prospective_tree=combination["tree"], protection_verified=True,
                                            promotion_ci=combination["checks"], **inputs["arguments"])
            require(live == inputs["release"]["promotion"]["preflight"], "PROMOTION_PREFLIGHT_STALE",
                    "Current promotion checks differ from the persisted Candidate preflight")
        return {"combination": combination, "pr_facts": facts}

    def _check_current(self, data, combination):
        standard_pr = combination.get("delivery_tier") == "tier2_standard_pr"
        require(_protection(self.adapter, data["target"], combination["checks"], standard_pr) == combination["protection"],
                "GITHUB_BRANCH_PROTECTION_UNVERIFIED" if standard_pr else "GITHUB_SINGLE_WRITER_UNVERIFIED",
                "Protected target rules changed during preflight")
        require(self.adapter.branch_sha(_ROLE, data["target"]) == combination["base_sha"]
                and self.adapter.pull_request(_ROLE, data["number"]) == combination["pr"],
                "INTEGRATION_PR_CHANGED", "Target or tested pull request changed before the merge")

    def _merged(self, data):
        context = data["preflight"]["combination"]
        remote = self.adapter.pull_request(_ROLE, data["number"])
        if not remote["merged"]:
            return None
        require(remote["number"] == data["number"] and remote["repository_id"] == data["repository_id"]
                and remote["head_repository_id"] == data["repository_id"] and remote["head_ref"] == data["source"]
                and remote["base_ref"] == data["target"] and remote["head_sha"] == context["head_sha"],
                "INTEGRATION_RESULT_MISMATCH", "Merged PR is outside the protected operation's exact scope")
        merge = remote["merge_commit_sha"]
        tip = self.adapter.branch_sha(_ROLE, data["target"])
        if not (_sha(merge) and self.adapter.commit_parents(_ROLE, merge) == [context["base_sha"], context["head_sha"]]
                and self.adapter.commit_tree(_ROLE, merge) == context["tree"] and self.adapter.is_ancestor(_ROLE, merge, tip)):
            raise DeliveryError("INTEGRATION_RESULT_MISMATCH", "Actual protected merge differs from tested inputs or tree",
                                details={"observed_merge_commit": merge, "observed_target_sha": tip})
        return {"remote": remote, "merge_commit": merge, "observed_target_sha": tip}

    def _response(self, command, operation, data, *, verified=None, error=None, unknown=False):
        scope = data["scope_id"]
        with _write_transaction(self.store):
            current = _outbox(self.store, operation)
            if current["status"] == "CONFIRMED":
                return current["data"]["response"]
            if error and error.code == "MERGE_NOT_DISPATCHED":
                require(current["status"] == "PREPARED", "OPERATION_UNKNOWN", "Merge dispatch is already in progress")
            lease = self._check_hold(operation, data)
            if unknown:
                _save_outbox(self.store, operation, "UNKNOWN", {**data, "error": error.as_dict()})
            elif error:
                _save_outbox(self.store, operation, "REJECTED", {**data, "error": error.as_dict()})
            else:
                result = self._record_completion(command, scope, data, verified)
                result["operation_id"] = operation
                cursor = self.store.event(scope, command, {"operation_id": operation, "merge_commit": verified["merge_commit"]})
                response = {"accepted": True, "result": result, "events_cursor": cursor}
                _save_outbox(self.store, operation, "CONFIRMED", {**data, "response": response})
            if not unknown:
                self.store.put("authority", _LEASE_KIND, data["target_key"], {**lease, "status": "RELEASED"}, lease["revision"])
        if error:
            status = "UNKNOWN" if unknown else "REJECTED"
            raise DeliveryError(error.code, str(error), details={**error.details, "operation_id": operation,
                                                                 "operation_status": status}) from None
        return response

    def _record_completion(self, command, scope, data, verified):
        combine = data["preflight"]["combination"]
        merge = verified["merge_commit"]
        if command == "promotion.apply":
            from .release_flow import ReleaseFlow
            release = ReleaseFlow(self.store, self.adapter)
            context = release._context(scope, data["candidate_id"])
            prepared = context["promotion"]
            result = delivery.verify_promotion(context["candidate"], main_commit=merge, main_tree=combine["tree"],
                                               source_reachable=True, preflight=prepared["preflight"])
            return release._save_promotion(scope, context, {**result, "write_mode": data["write_mode"]})
        facts = {**data["preflight"]["pr_facts"], "remote_state": "closed", "actual_merged": True,
                 "merge_commit": merge, "included_in_phase": True, "integration": {
                     **combine, "number": data["number"], "base_ref": data["target"], "head_ref": data["source"],
                     "repository_id": data["repository_id"], "merge_commit": merge,
                     "checks_policy_digest": data.get("checks_policy_digest"), "write_mode": data["write_mode"],
                 }}
        facts["raw"] = {**facts["raw"], "actual_merge": verified}
        task = self.store.get(scope, "task", data["task_id"])
        pr = self.store.get(scope, "github_pr", data["task_id"])
        if task["task_revision"] == data["task_revision"] and pr["number"] == data["number"]:
            lookup = self.github._prepare_read(scope, "pr.refresh", {"task_id": data["task_id"]},
                                              self._project(scope)[0], pr["revision"])
            return self.github._save_observation(scope, "pr.refresh", facts, lookup)
        ref = self.store.object_put(scope, canonical(facts))
        result = {"task_id": data["task_id"], "merge_commit": merge, "evidence_ref": ref, "current_task_updated": False}
        if "review_source" in facts:
            result["review_source"] = facts["review_source"]
        return result

    def _original(self, scope, command, caller, payload):
        ident = "task_id" if command == "pr.integrate" else "candidate_id"
        matches = self.store.db.execute(
            "SELECT c.caller,o.id FROM commands AS c JOIN outbox AS o ON o.id=json_extract(c.response,'$.operation_id')"
            " WHERE c.request_id=? AND o.scope=? AND o.kind=? AND json_extract(o.data,?)=?",
            ("github-flow:" + payload["original_request_id"], scope, command, "$." + ident, payload[ident]),
        ).fetchall()
        own = [row for row in matches if row["caller"] == caller.identity]
        eligible = own or matches
        require(eligible, "MERGE_NOT_DISPATCHED", "Original protected merge has no dispatch intent")
        require(len(eligible) == 1, "STATE_CONFLICT", "Original request matches multiple protected merges")
        return eligible[0]["id"], eligible[0]["caller"]

    def _resume(self, operation, row):
        data = row["data"]
        if row["status"] in {"DISPATCHED", "UNKNOWN", "CONFIRMED"}:
            require(data.get("write_mode") == "atomic_base", "GITHUB_TARGET_CAS_UNVERIFIED",
                    "The recorded merge intent cannot prove atomic enforcement of the target base")
        if row["status"] == "CONFIRMED":
            return data["response"]
        if row["status"] == "REJECTED":
            error = data["error"]
            raise DeliveryError(error["code"], error["message"], details={**error["details"], "operation_id": operation,
                                                                         "operation_status": "REJECTED"})
        if row["status"] == "PREPARED":
            error = DeliveryError("MERGE_NOT_DISPATCHED", "Original operation ended before the protected merge dispatch")
            return self._response(row["kind"], operation, data, error=error)
        try:
            verified = self._merged(data)
            require(verified, "OPERATION_UNKNOWN", "The protected merge has not yet been confirmed by GitHub")
        except (DeliveryError, delivery.DeliveryError) as exc:
            error = exc if isinstance(exc, DeliveryError) else _gate_error(exc)
            if error.code != "INTEGRATION_RESULT_MISMATCH":
                error = DeliveryError("OPERATION_UNKNOWN", "The protected merge has not yet been confirmed by GitHub")
            return self._response(row["kind"], operation, data, error=error, unknown=True)
        return self._response(row["kind"], operation, data, verified=verified)

    def execute(self, command, payload, caller):
        validate_serial_payload(command, payload)
        scope, request = payload["scope_id"], payload["request_id"]
        require(caller.role in {"operator", "leader", "integrate"} and not caller.delegated
                and (caller.role == "operator" or caller.project_id == scope)
                and (not command.startswith("promotion.") or caller.role in {"operator", "leader"}),
                "PERMISSION_REQUIRED", "An authenticated coordinator for this protected target is required")
        project, _ = self._project(scope)
        identity_mode = getattr(self.adapter, "identity_mode", "distinct_role_apps")
        if command.startswith("promotion."):
            require_distinct_role_apps(project, identity_mode)
        else:
            require_github_identity_mode(project, identity_mode)
        if command.endswith(".reconcile"):
            original = command.removesuffix(".reconcile")
            operation, identity = self._original(scope, original, caller, payload)
            origin = {"original_caller_identity": identity, "original_request_id": payload["original_request_id"]}
            try:
                response = self._resume(operation, _outbox(self.store, operation))
            except DeliveryError as exc:
                raise DeliveryError(exc.code, str(exc), details={**exc.details, **origin}) from None
            return {**response, "result": {**response["result"], **origin}}
        fingerprint = digest([command, payload])
        expected = payload["expected_revision"]
        ident = payload["task_id"] if command == "pr.integrate" else payload["candidate_id"]
        try:
            with _write_transaction(self.store):
                prior = self.github._command(caller, request, fingerprint)
                if not prior:
                    inputs = self._read_inputs(command, scope, ident, expected)
                    operation, data = self._reserve(scope, command, request, fingerprint, caller,
                                                    {**inputs, "expected_revision": expected})
        except (DeliveryError, delivery.DeliveryError) as exc:
            raise DeliveryError(exc.code, str(exc), details={**exc.details, "operation_status": "REJECTED"}) from None
        if prior:
            operation = prior["operation_id"]
            row = _outbox(self.store, operation)
            require(row["status"] in {"CONFIRMED", "REJECTED"}, "OPERATION_UNKNOWN",
                    "Reconcile this operation explicitly before attempting another merge")
            return self._resume(operation, row)
        dispatched = False
        try:
            data["preflight"] = self._observe(command, inputs)
            data["checks_policy_digest"] = digest(inputs["checks"])
            self._check_current(data, data["preflight"]["combination"])
            with _write_transaction(self.store):
                self._check_hold(operation, data)
                require(self._read_inputs(command, scope, ident, expected) == inputs
                        and _outbox(self.store, operation)["status"] == "PREPARED", "EVIDENCE_STALE",
                        "Local task, approval, or lease changed before merge dispatch")
                if inputs.get("standard_pr"):
                    facts = data["preflight"]["pr_facts"]
                    require(self.github._pr_review_source(scope, self.github._policy(inputs["project"]), facts)
                            == facts["review_source"], "EVIDENCE_STALE", "The review gate changed before merge dispatch")
                _save_outbox(self.store, operation, "DISPATCHED", data)
            dispatched = True
            combination = data["preflight"]["combination"]
            sha = self.adapter.merge_pull_request_at_base(data["number"], base_sha=combination["base_sha"],
                head_sha=combination["head_sha"], tested_sha=combination["tested_sha"], operation=operation)
            actual = self._merged(data)
            require(actual and actual["merge_commit"] == sha, "OPERATION_UNKNOWN",
                    "GitHub has yet to confirm the protected merge commit")
        except (DeliveryError, delivery.DeliveryError) as exc:
            error = exc if isinstance(exc, DeliveryError) else _gate_error(exc)
            rejected = (error.code == "GITHUB_HTTP_ERROR" and error.details.get("operation_marker") == operation
                        and error.details.get("status") in {403, 404, 405, 409, 422})
            if dispatched and not rejected and error.code != "INTEGRATION_RESULT_MISMATCH":
                error = DeliveryError("OPERATION_UNKNOWN", "Remote protected merge requires read-only reconciliation")
            return self._response(command, operation, data, error=error, unknown=dispatched and not rejected)
        return self._response(command, operation, data, verified=actual)
