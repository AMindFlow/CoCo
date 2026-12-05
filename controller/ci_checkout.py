"""Keep GitHub check attribution separate from a workflow's actual checkout."""

from datetime import datetime
import json
import re
from urllib.parse import urlsplit

from .delivery import DeliveryError, check_ci
from .storage import digest


_CODE = "CI_CHECKOUT_UNVERIFIED"
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_PATH = re.compile(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml")


def _need(condition, message):
    if not condition:
        raise DeliveryError(_CODE, message)


def checkout_selection(value):
    fields = {"workflow_run_id", "run_attempt", "artifact_id"}
    if not (isinstance(value, dict) and value.keys() == fields
            and all(type(value[field]) is int and value[field] > 0 for field in fields)):
        raise DeliveryError("INPUT_INVALID", "Supply the exact workflow run, attempt, and checkout artifact IDs")
    return value


def checkout_binding(policy, *, repository_id, head_sha, base_sha, tested_sha, workflow_commits,
                     pr_number=None, group_ref=None, verification_ref=None, phase_ref=None):
    _need(isinstance(policy, dict) and type(policy.get("workflow_id")) is int and policy["workflow_id"] > 0
          and isinstance(policy.get("workflow_path"), str) and _PATH.fullmatch(policy["workflow_path"])
          and isinstance(policy.get("workflow_blob"), str) and _SHA.fullmatch(policy["workflow_blob"])
          and isinstance(policy.get("producer_job"), str) and policy["producer_job"].strip()
          and isinstance(policy.get("untrusted_step"), str) and policy["untrusted_step"].strip(),
          "Configure the approved checkout workflow, producer job, and first step that executes project code")
    binding = {"repository_id": repository_id, "head_sha": head_sha, "base_sha": base_sha, "tested_sha": tested_sha,
            "workflow_commits": list(dict.fromkeys(workflow_commits)), "pr_number": pr_number, "group_ref": group_ref,
            "workflow_id": policy["workflow_id"], "workflow_path": policy["workflow_path"], "workflow_blob": policy["workflow_blob"],
            "producer_job": policy["producer_job"], "untrusted_step": policy["untrusted_step"]}
    if verification_ref is not None:
        binding["verification_ref"] = verification_ref
    if phase_ref is not None:
        binding["phase_ref"] = phase_ref
    return binding


def _instant(value):
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is not None:
            return timestamp
    except (ValueError, TypeError):
        pass
    raise DeliveryError(_CODE, "GitHub did not report a verifiable checkout evidence timestamp")


def _check_id(job, adapter):
    target = urlsplit(job.get("check_run_url") or "")
    expected = f"/repos/{adapter.owner}/{adapter.repo}/check-runs/"
    candidate = target.path.removeprefix(expected)
    _need(target.scheme == "https" and target.netloc == "api.github.com" and target.path.startswith(expected)
          and candidate.isascii() and candidate.isdecimal() and int(candidate) > 0,
          "GitHub job does not identify a check run in this repository")
    return int(candidate)


def _artifact_attribution(item, artifact_id, *, run_id, repository, reported, name):
    from_run = item.get("workflow_run") or {}
    return (item.get("id") == artifact_id and item.get("name") == name and item.get("expired") is False
            and _DIGEST.fullmatch(item.get("digest") or "") and from_run.get("id") == run_id
            and from_run.get("repository_id") == repository == from_run.get("head_repository_id")
            and from_run.get("head_sha") == reported)


def _artifact_receipt(adapter, role, artifact_id, run_id, reported, filename):
    files = adapter.artifact_files(role, artifact_id, source_commit=reported, workflow_run_id=run_id)
    _need(files.keys() == {filename}, "Checkout evidence archive must contain its single expected JSON file")
    try:
        return json.loads(files[filename])
    except (ValueError, UnicodeError):
        raise DeliveryError(_CODE, "Checkout receipt must be readable JSON") from None


def observe_checkout(adapter, role, binding, identity, *, run=None):
    """Bind the approved workflow, attempt, immutable artifact and executed jobs."""
    run_id, attempt, artifact_id = (identity[key] for key in ("workflow_run_id", "run_attempt", "artifact_id"))
    if run is None:
        run = adapter.workflow_attempt(role, run_id, attempt)
    reported = run.get("head_sha")
    path = run.get("path")
    repository = binding["repository_id"]
    _need(run.get("id") == run_id and run.get("run_attempt") == attempt and run.get("status") == "completed"
          and run.get("workflow_id") == binding["workflow_id"] and isinstance(path, str)
          and path.split("@", 1)[0] == binding["workflow_path"]
          and (run.get("repository") or {}).get("id") == repository == (run.get("head_repository") or {}).get("id"),
          "Checkout evidence needs the configured completed workflow attempt in this repository")
    if binding["group_ref"]:
        _need(run.get("event") == "merge_group" and run.get("head_branch") == binding["group_ref"]
              and reported == binding["tested_sha"], "Checkout evidence belongs to another native merge group")
    elif branch := binding.get("verification_ref") or binding.get("phase_ref"):
        _need(run.get("event") in {"push", "workflow_dispatch"} and run.get("head_branch") == branch
              and reported == binding["tested_sha"], "Checkout evidence belongs to another protected workflow ref or commit")
    else:
        requests = run.get("pull_requests") or []
        _need(run.get("event") == "pull_request" and reported in {binding["head_sha"], binding["tested_sha"]}
              and any(pr.get("number") == binding["pr_number"] for pr in requests),
              "Checkout evidence belongs to another pull request or version")
    _need(all(adapter.workflow_blob(role, binding["workflow_path"], commit) == binding["workflow_blob"]
              for commit in binding["workflow_commits"]),
          "The actual workflow inputs must use the operator-approved workflow definition")
    jobs = adapter.workflow_attempt_jobs(role, run_id, attempt)
    producers = [job for job in jobs if job.get("name") == binding["producer_job"]]
    _need(len(producers) == 1, "Configured checkout evidence producer is missing or ambiguous")
    producer = producers[0]
    producer_check = _check_id(producer, adapter)
    _need(producer.get("run_id") == run_id and producer.get("head_sha") == reported
          and producer.get("status") == "completed" and producer.get("conclusion") == "success",
          "The checkout evidence producer must complete successfully in this workflow attempt")
    item = adapter.artifact_metadata(role, artifact_id)
    created = _instant(item.get("created_at"))
    _need(_artifact_attribution(item, artifact_id, run_id=run_id, repository=repository, reported=reported,
                                name=f"coco-checkout-{attempt}-{producer_check}")
          and _instant(run.get("run_started_at")) <= created <= _instant(run.get("updated_at"))
          and _instant(producer.get("started_at")) <= created <= _instant(producer.get("completed_at")),
          "Checkout artifact must be created by the current workflow attempt producer")
    receipt = _artifact_receipt(adapter, role, artifact_id, run_id, reported, "coco-checkout.json")
    _need(isinstance(receipt, dict) and type(receipt.get("schema_version")) is int and receipt["schema_version"] == 2
          and receipt.get("workflow_run_id") == run_id and receipt.get("run_attempt") == attempt
          and receipt.get("producer_check_run_id") == producer_check
          and isinstance(receipt.get("jobs"), dict) and receipt["jobs"],
          "Checkout receipt does not identify the exact completed workflow attempt and producer")
    actual = {str(_check_id(job, adapter)): job for job in jobs if job is not producer and job.get("check_run_url")}
    observed = {}
    for check_run_id, entry in receipt["jobs"].items():
        job = actual.get(check_run_id)
        _need(job and job.get("run_id") == run_id and job.get("head_sha") == reported and job.get("status") == "completed"
              and _instant(job.get("completed_at")) < created and isinstance(entry, dict),
              "Checkout receipt contains an unverifiable job")
        checkout, fragment_id = entry.get("checked_out_sha"), entry.get("artifact_id")
        _need(isinstance(checkout, str) and _SHA.fullmatch(checkout) and type(fragment_id) is int and fragment_id > 0,
              "Checkout receipt must identify the exact checkout and original artifact ID")
        boundary = [step for step in job.get("steps", []) if step.get("name") == binding["untrusted_step"]]
        _need(len(boundary) == 1 and boundary[0].get("conclusion") in {"success", "failure"},
              "Checkout receipt requires the configured execution boundary in this job")
        fragment = adapter.artifact_metadata(role, fragment_id)
        _need(_artifact_attribution(fragment, fragment_id, run_id=run_id, repository=repository, reported=reported,
                                    name=f"coco-job-checkout-{attempt}-{check_run_id}")
              and _instant(job.get("started_at")) <= _instant(fragment.get("created_at")) < _instant(boundary[0].get("started_at")),
              "Checkout fragment must be created before this job executes project code")
        _need(entry.get("artifact_digest") == fragment["digest"], "Checkout fragment digest differs from the producer receipt")
        body = _artifact_receipt(adapter, role, fragment_id, run_id, reported, "checkout.json")
        _need(body == {"check_run_id": int(check_run_id), "checked_out_sha": checkout},
              "Checkout fragment contents differ from the producer's receipt")
        observed[check_run_id] = {"job_id": job["id"], "name": job["name"], "checked_out_sha": checkout,
                                  "artifact_id": fragment_id, "artifact_digest": fragment["digest"]}
    return {"binding": binding, **identity, "reported_sha": reported, "checks": observed,
            "producer_check_run_id": producer_check, "receipt_digest": digest(receipt)}


def evaluate_checkout(required, runs, proof, binding):
    """Select the latest registered checks, then require their actual checkout evidence."""
    _need(proof and proof.get("binding") == binding, "Collect checkout evidence for the current PR or merge group")
    reported = proof["reported_sha"]
    actual = binding["tested_sha"]

    def registered(ids):
        return all((job := proof["checks"].get(str(check["id"]))) and job["checked_out_sha"] == actual
                   and job["name"] == check["name"] for check in ids)

    try:
        verified = check_ci(reported, required, runs)
    except DeliveryError as error:
        _need(registered(error.details.get("blocked", [])), "Required check result lacks real checkout evidence for this version")
        raise
    _need(registered(verified["checks"]), "Every required check needs evidence of its own actual checkout")
    relationship = {}
    if binding["group_ref"] or binding["head_sha"] != actual:
        relationship = {"kind": "merge_group" if binding["group_ref"] else "test_merge", "target_sha": binding["head_sha"],
                        "tested_sha": actual, "base_sha": binding["base_sha"], "evidence_ref": proof["receipt_digest"]}
    return {**verified, "target_sha": binding["head_sha"], "tested_sha": actual, "reported_sha": reported,
            "sha_relationship": relationship, "checkout_evidence": proof}
