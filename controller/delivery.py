"""Deterministic gates for trusted GitHub, build, and human approval evidence."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import PurePosixPath


class DeliveryError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def _digest(value):
    return sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("ascii")).hexdigest()


def operation_marker(kind, **scope):
    return f"coco:{kind}:{_digest(scope)}"


def _need(condition, code, message, **details):
    if not condition:
        raise DeliveryError(code, message, **details)


def check_ci(target_sha, required_checks, check_runs, *, tested_sha=None, sha_relationship=None):
    """Evaluate required checks on a fixed head or its independently proven test merge."""
    tested_sha = tested_sha or target_sha
    relationship = sha_relationship or {}
    _need(bool(target_sha) and bool(required_checks), "CI_POLICY_MISSING",
          "Set the target and required checks in the CI policy")
    if tested_sha != target_sha or relationship:
        _need(
            relationship.get("target_sha") == target_sha
            and relationship.get("tested_sha") == tested_sha
            and relationship.get("kind") in {"test_merge", "merge_group", "serial_integration"}
            and relationship.get("base_sha") and relationship.get("evidence_ref"),
            "CI_SHA_RELATIONSHIP_UNVERIFIED", "The tested commit must be bound to the target and base",
        )
    checks = []
    missing = []
    failed = []
    for item in required_checks:
        entry = {"name": item} if isinstance(item, str) else item
        name, app_id = entry["name"], entry.get("app_id")
        matching = [
            run for run in check_runs if run["name"] == name and run["head_sha"] == tested_sha
            and (app_id is None or run.get("app_id") == app_id)
        ]
        if not matching:
            missing.append(name)
            continue
        if app_id is None and len({run.get("app_id") for run in matching}) > 1:
            raise DeliveryError("CI_CHECK_SOURCE_AMBIGUOUS", "Pin the required check's GitHub App",
                                check=name)
        current = max(matching, key=lambda run: run["id"])
        if current["status"] != "completed" or current["conclusion"] != "success":
            failed.append({
                "name": name, "id": current["id"], "status": current["status"],
                "conclusion": current["conclusion"],
            })
        checks.append({"id": current["id"], "name": name, "app_id": current.get("app_id")})
    _need(not missing and not failed, "CI_CHECKS_NOT_PASSED",
          "Required checks must pass for the current tested commit", missing=missing, blocked=failed)
    return {
        "status": "PASS", "target_sha": target_sha, "tested_sha": tested_sha,
        "checks": checks, "sha_relationship": deepcopy(relationship),
    }


def check_review(head_sha, evidence, *, actor, policy_revision):
    """Require a trusted, complete, parseable review of the exact requested SHA."""
    evidence = evidence or {}
    _need(
        bool(actor) and bool(policy_revision) and evidence.get("actor") == actor
        and evidence.get("head_sha") == head_sha and evidence.get("policy_revision") == policy_revision
        and evidence.get("completed") is True and evidence.get("parsed") is True
        and evidence.get("request_id") and evidence.get("review_id")
        and isinstance(evidence.get("findings"), list),
        "REVIEW_UNCONFIRMED", "Require completed review evidence for the current commit and policy",
    )
    blockers, followups = [], []
    for finding in evidence["findings"]:
        priority = finding.get("priority")
        _need(
            type(priority) is int and priority >= 0 and finding.get("finding_ref"),
            "REVIEW_UNCONFIRMED", "Review contains an unparseable finding",
        )
        if finding.get("dismissed") is True:
            _need(finding.get("disposition_ref"), "REVIEW_DISPOSITION_MISSING",
                  "A dismissed finding requires an adjudication record", finding_ref=finding["finding_ref"])
        elif priority <= 1 or finding.get("violates_ac") is True or finding.get("violation_refs"):
            blockers.append(finding["finding_ref"])
        else:
            followups.append(finding["finding_ref"])
    _need(not blockers, "REVIEW_BLOCKED", "An applicable finding blocks review", findings=blockers)
    return {
        "status": "PASS", "head_sha": head_sha, "actor": actor, "policy_revision": policy_revision,
        "review_id": evidence["review_id"], "request_id": evidence["request_id"],
        "followups": followups,
    }


def _independent(test_pr, develop_pr):
    return (
        test_pr.get("role") == "test" and develop_pr.get("role") == "develop"
        and test_pr.get("number") and develop_pr.get("number")
        and test_pr.get("number") != develop_pr.get("number")
        and test_pr.get("head_sha") and develop_pr.get("head_sha")
        and test_pr["head_sha"] != develop_pr["head_sha"]
    )


def check_verification_set(test_pr, develop_pr, base_sha, evidence):
    _need(_independent(test_pr, develop_pr), "PR_INDEPENDENCE_REQUIRED",
          "Test and Develop must retain separate PRs and heads")
    expected = {
        "test_pr": test_pr["number"], "test_head_sha": test_pr["head_sha"],
        "develop_pr": develop_pr["number"], "develop_head_sha": develop_pr["head_sha"],
        "base_sha": base_sha,
    }
    _need(
        bool(base_sha) and all(evidence.get(key) == value for key, value in expected.items())
        and evidence.get("tested_sha") and evidence.get("evidence_ref")
        and evidence.get("status") == "PASS",
        "VERIFICATION_SET_UNCONFIRMED", "Require passing combination evidence for both PR heads and the base",
    )
    return {**expected, **{key: evidence[key] for key in ("tested_sha", "evidence_ref", "status")}}


def _artifact_name(name):
    return (
        isinstance(name, str) and name and name not in {".", ".."}
        and PurePosixPath(name).name == name and "/" not in name and "\\" not in name
        and not any(ord(character) < 32 for character in name)
    )


def _artifact_facts(artifacts):
    return {
        filename: {"sha256": sha256(data).hexdigest(), "size_bytes": len(data)}
        for filename, data in artifacts.items()
    }


def _validate_asset_bytes(candidate, artifacts):
    expected = {
        item["file_name"]: {"sha256": item["sha256"], "size_bytes": item["size_bytes"]}
        for item in candidate["artifacts"]
    }
    actual = _artifact_facts(artifacts)
    _need(
        actual == expected, "ARTIFACT_BYTES_MISMATCH",
        "Every provided installation file must match the frozen digest and size",
        missing=sorted(expected.keys() - actual.keys()), extra=sorted(actual.keys() - expected.keys()),
        changed=sorted(name for name in expected.keys() & actual.keys() if expected[name] != actual[name]),
    )
    return actual


def freeze_candidate(manifest, *, phase, integration_ci, review, artifact_bytes, required_platforms):
    """Freeze the version, installed file digests, and evidence for a complete phase."""
    required_fields = (
        "candidate_id", "version", "project_id", "phase_id", "source_commit", "source_tree",
        "main_base_sha", "baseline_refs", "build", "artifacts", "evidence_refs", "candidate_report_ref",
    )
    missing = [field for field in required_fields if not manifest.get(field)]
    _need(not missing, "CANDIDATE_MANIFEST_INCOMPLETE", "Candidate manifest is incomplete", missing=missing)
    _need(type(manifest.get("schema_version")) is int and manifest["schema_version"] == 1,
          "CANDIDATE_SCHEMA_UNSUPPORTED",
          "Candidate manifest schema must be version 1")
    _need(
        all(manifest["baseline_refs"].get(key) for key in ("requirements", "specs", "contracts"))
        and all(manifest["build"].get(key) for key in ("workflow_run_id", "run_attempt", "workflow_revision",
                                                       "input_manifest"))
        and manifest["build"].get("head_sha") == manifest["source_commit"],
        "CANDIDATE_INPUTS_UNBOUND", "Bind the build and its inputs to the final candidate source",
    )
    _need(
        phase.get("phase_id") == manifest["phase_id"] and phase.get("source_commit") == manifest["source_commit"]
        and phase.get("main_base_sha") == manifest["main_base_sha"] and phase.get("base_is_ancestor") is True
        and phase.get("report_ref") == manifest["candidate_report_ref"] and phase.get("report_verified") is True
        and phase.get("acceptance_refs") and not phase.get("blockers")
        and set(phase.get("required_tasks", ())) <= set(phase.get("completed_tasks", ()))
        and phase.get("required_tasks"),
        "CANDIDATE_PHASE_INCOMPLETE", "Require the complete phase, incorporated main, and validated report",
    )
    pr_pairs = phase.get("required_pr_pairs", [])
    _need(pr_pairs, "CANDIDATE_PRS_MISSING", "Require the phase's Test and Develop PRs")
    for pair in pr_pairs:
        test_pr, develop_pr = pair["test"], pair["develop"]
        _need(
            _independent(test_pr, develop_pr)
            and all(pr.get("integrated") is True and pr.get("merge_commit") and pr.get("included_in_source") is True
                    for pr in (test_pr, develop_pr)),
            "CANDIDATE_PRS_INCOMPLETE", "Test and Develop must be integrated independently in candidate source",
            test_pr=test_pr.get("number"), develop_pr=develop_pr.get("number"),
        )
        if pair.get("verification_required") is True:
            check_verification_set(test_pr, develop_pr, pair["verification_base_sha"],
                                   pair.get("verification", {}))
    _need(
        integration_ci.get("status") == "PASS"
        and integration_ci.get("target_sha") == manifest["source_commit"]
        and integration_ci.get("tested_sha") == manifest["source_commit"] and integration_ci.get("checks"),
        "CANDIDATE_CI_UNCONFIRMED", "Final integration CI must pass on the actual build commit",
    )
    empty_comparison = (review.get("status") == "NOT_REQUIRED" and review.get("base_sha") == manifest["main_base_sha"]
                        and review.get("base_tree") == review.get("head_tree") == manifest["source_tree"])
    _need(
        (review.get("status") == "PASS" or empty_comparison) and review.get("head_sha") == manifest["source_commit"]
        and review.get("evidence_refs"), "CANDIDATE_REVIEW_UNCONFIRMED",
        "Review must cover all new changes incorporated into candidate source",
    )
    files = manifest["artifacts"]
    names = [item.get("file_name") for item in files]
    _need(
        all(_artifact_name(name) for name in names) and len(set(names)) == len(names)
        and bool(required_platforms) and set(required_platforms) <= {item.get("platform") for item in files}
        and all(item.get("artifact_id") and item.get("installation_evidence_ref") and item.get("sha256")
                and type(item.get("size_bytes")) is int and item["size_bytes"] > 0 for item in files),
        "CANDIDATE_ARTIFACTS_INCOMPLETE", "Every target requires a verified and retrievable installation file",
    )
    _validate_asset_bytes(manifest, artifact_bytes)
    if phase.get("sdd_enabled") is True:
        _need(
            phase.get("sdd_verified") is True and manifest.get("spec_policy_ref")
            and manifest.get("effective_specs_snapshot") and manifest.get("candidate_specs_ref"),
            "CANDIDATE_SDD_UNCONFIRMED", "Freeze the validated specification snapshots before acceptance",
        )
    candidate = deepcopy(manifest)
    candidate.pop("candidate_digest", None)
    return {**candidate, "candidate_digest": _digest(candidate)}


def _candidate_digest(candidate):
    value = candidate.get("candidate_digest")
    _need(value and value == _digest({key: val for key, val in candidate.items() if key != "candidate_digest"}),
          "CANDIDATE_CONTENT_CHANGED", "Candidate must match its frozen manifest")
    return value


def candidate_approval(candidate, approval, *, separate_release_approval=False, release_approval=None):
    """Match Controller-authenticated decisions to the manifest, asset set, and spec version."""
    frozen = _candidate_digest(candidate)
    expected = {
        "project_id": candidate["project_id"], "candidate_id": candidate["candidate_id"],
        "candidate_digest": frozen,
        "artifact_digests": {file["file_name"]: file["sha256"] for file in candidate["artifacts"]},
        "spec_revision": candidate.get("effective_specs_snapshot") or candidate["baseline_refs"]["specs"],
    }

    def verify(binding, decisions):
        _need(
            binding and all(binding.get(key) == value for key, value in expected.items())
            and binding.get("decision") in decisions and binding.get("authority_ref")
            and binding.get("actor") and binding.get("original_text"),
            "CANDIDATE_APPROVAL_MISMATCH", "Require a matching authoritative Candidate decision",
        )

    verify(approval, {"accepted", "accepted_hold"})
    held = approval["decision"] == "accepted_hold"
    if release_approval is not None:
        verify(release_approval, {"release"})
    return {
        **expected, "acceptance_ref": approval["authority_ref"], "hold": held and release_approval is None,
        "release_authorized": release_approval is not None or (not held and not separate_release_approval),
        "release_authority_ref": release_approval["authority_ref"] if release_approval else approval["authority_ref"],
    }


def check_promotion(candidate, *, current_main_sha, source_is_descendant, prospective_tree,
                    protection_verified, promotion_ci, approval, separate_release_approval=False,
                    release_approval=None):
    frozen = _candidate_digest(candidate)
    base, source = candidate["main_base_sha"], candidate["source_commit"]
    _need(current_main_sha == base, "PROMOTION_MAIN_MOVED",
          "Main changed since the candidate was frozen; synchronize and obtain a new acceptance",
          expected=base, actual=current_main_sha)
    authorization = candidate_approval(candidate, approval, separate_release_approval=separate_release_approval,
                                       release_approval=release_approval)
    _need(authorization["release_authorized"], "PROMOTION_NOT_AUTHORIZED",
          "Resolve the release hold or separate release approval before promoting")
    _need(source_is_descendant is True and prospective_tree == candidate["source_tree"],
          "PROMOTION_SOURCE_MISMATCH", "Proposed main must preserve the candidate tree and history")
    _need(protection_verified is True, "PROMOTION_PROTECTION_UNVERIFIED",
          "Verify the real merge queue or protected single-writer integration")
    binding = promotion_ci.get("sha_relationship", {})
    _need(
        promotion_ci.get("status") == "PASS" and promotion_ci.get("target_sha") == source
        and promotion_ci.get("tested_sha") == binding.get("tested_sha") and binding.get("base_sha") == base
        and binding.get("kind") in {"merge_group", "serial_integration"} and promotion_ci.get("checks"),
        "PROMOTION_CI_UNCONFIRMED", "Verify promotion checks for the actual base and merge result",
    )
    return {
        "status": "PASS", "candidate_digest": frozen, "main_base_sha": base, "source_commit": source,
        "source_tree": prospective_tree, "tested_sha": promotion_ci["tested_sha"],
    }


def verify_promotion(candidate, *, main_commit, main_tree, source_reachable, preflight):
    frozen = _candidate_digest(candidate)
    _need(
        preflight.get("status") == "PASS" and preflight.get("candidate_digest") == frozen
        and preflight.get("source_commit") == candidate["source_commit"]
        and preflight.get("main_base_sha") == candidate["main_base_sha"]
        and preflight.get("source_tree") == candidate["source_tree"] and main_commit
        and main_tree == candidate["source_tree"] and source_reachable is True,
        "PROMOTION_RESULT_MISMATCH", "Verify actual main tree, ancestry and candidate preflight",
    )
    return {**preflight, "main_commit": main_commit, "main_tree": main_tree, "source_reachable": True}


def check_release(candidate, *, approval, promotion, tag_commit, assets,
                  separate_release_approval=False, release_approval=None):
    authorization = candidate_approval(candidate, approval, separate_release_approval=separate_release_approval,
                                       release_approval=release_approval)
    _need(authorization["release_authorized"], "RELEASE_NOT_AUTHORIZED",
          "Candidate is held or has no separate release approval")
    _need(
        promotion.get("status") == "PASS" and promotion.get("candidate_digest") == candidate["candidate_digest"]
        and promotion.get("source_commit") == candidate["source_commit"]
        and promotion.get("main_base_sha") == candidate["main_base_sha"]
        and promotion.get("main_commit") and promotion.get("main_tree") == candidate["source_tree"]
        and promotion.get("source_reachable") is True and tag_commit == candidate["source_commit"],
        "RELEASE_SOURCE_UNCONFIRMED", "Verify promotion and a tag pointing to the exact build commit",
    )
    return {
        "status": "PASS", "candidate_id": candidate["candidate_id"],
        "candidate_digest": candidate["candidate_digest"], "tag_commit": tag_commit,
        "version": candidate["version"], "release_tag": candidate.get("release_tag"),
        "main_commit": promotion["main_commit"], "assets": _validate_asset_bytes(candidate, assets),
        "authorization_ref": authorization["release_authority_ref"],
    }
