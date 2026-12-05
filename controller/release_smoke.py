"""Verify project-authored installation evidence against published release bytes."""

from datetime import datetime
import json
import re

from .errors import DeliveryError, require
from .storage import digest


_ROLE = "integrate"
_FILENAME = "release-smoke.json"
_FAILURE = {"failure", "timed_out"}


def smoke_policy(project):
    policy = project.get("policy", {}).get("github", {}).get("release_smoke_workflow")
    require(isinstance(policy, dict) and policy.keys() == {"id", "path", "jobs"}
            and type(policy["id"]) is int and policy["id"] > 0 and isinstance(policy["path"], str)
            and re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml", policy["path"])
            and isinstance(policy["jobs"], dict) and policy["jobs"]
            and all(isinstance(name, str) and name.strip() for name in policy["jobs"].values())
            and len(set(policy["jobs"].values())) == len(policy["jobs"]),
            "RELEASE_SMOKE_POLICY_REQUIRED", "Configure the project's release installation workflow and per-platform jobs")
    return policy


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp
    except (TypeError, ValueError):
        pass
    raise DeliveryError("RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "A GitHub evidence timestamp is missing or invalid")


def _binding(context, policy):
    release, candidate = context["release"], context["candidate"]
    return {"repository_id": int(context["project"]["repository_id"]), "candidate_digest": candidate["candidate_digest"],
            "release_id": release["remote_id"], "tag": release["tag"], "source_commit": candidate["source_commit"],
            "assets": release["assets"], "download_evidence_ref": release["download_evidence_ref"],
            "policy_digest": digest(policy)}


def _publication(adapter, binding):
    release = adapter.published_release(_ROLE, binding["release_id"])
    require(release["id"] == binding["release_id"] and release["tag_name"] == binding["tag"]
            and release["draft"] is False and adapter.tag_commit(_ROLE, binding["tag"]) == binding["source_commit"],
            "RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "Smoke evidence must target the exact published release and tag")
    _time(release["published_at"])
    return release["published_at"]


def _published_assets(adapter, binding):
    actual = adapter.published_installation_assets(_ROLE, binding["release_id"])
    require(actual.keys() == binding["assets"].keys() and all(
        type(item.get("asset_id")) is int and item["asset_id"] > 0
        and {key: item[key] for key in ("sha256", "size_bytes")} == binding["assets"][name]
        for name, item in actual.items()), "ARTIFACT_BYTES_MISMATCH",
        "Published downloads no longer match the approved release files")
    return actual


def _download_receipt(adapter, binding, run, receipt_id):
    artifact = adapter.artifact_metadata(_ROLE, receipt_id)
    workflow = artifact.get("workflow_run") or {}
    require(artifact["id"] == receipt_id and artifact["expired"] is False and workflow.get("id") == run["id"]
            and workflow.get("repository_id") == binding["repository_id"] == workflow.get("head_repository_id")
            and workflow.get("head_sha") == binding["source_commit"]
            and _time(run["run_started_at"]) <= _time(artifact.get("created_at")) <= _time(run["updated_at"]),
            "RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "Receipt artifact does not belong to this workflow attempt")
    files = adapter.artifact_files(_ROLE, receipt_id, source_commit=binding["source_commit"], workflow_run_id=run["id"])
    require(files.keys() == {_FILENAME}, "RELEASE_SMOKE_RECEIPT_INVALID", "Expected one release-smoke.json receipt")
    try:
        receipt = json.loads(files[_FILENAME])
    except (ValueError, UnicodeError):
        raise DeliveryError("RELEASE_SMOKE_RECEIPT_INVALID", "Release installation receipt is unreadable") from None
    expected = {"schema_version": 1, "release_id": binding["release_id"], "tag": binding["tag"],
                "source_commit": binding["source_commit"], "workflow_run_id": run["id"], "run_attempt": run["run_attempt"]}
    require(isinstance(receipt, dict) and all(type(receipt.get(key)) is type(val) and receipt[key] == val
                                              for key, val in expected.items())
            and isinstance(receipt.get("installations"), dict) and receipt["installations"].keys() == binding["assets"].keys(),
            "RELEASE_SMOKE_RECEIPT_INVALID", "Receipt must bind this release, workflow attempt, and every installation file")
    return receipt["installations"]


def observe_release_smoke(adapter, context, *, workflow_run_id, run_attempt, artifact_id):
    """Read an exact, configured GitHub Actions run and its installation receipt."""
    policy = smoke_policy(context["project"])
    binding = _binding(context, policy)
    platform_by_file = {item["file_name"]: item["platform"] for item in context["candidate"]["artifacts"]}
    require(set(platform_by_file.values()) == policy["jobs"].keys(), "RELEASE_SMOKE_POLICY_REQUIRED",
            "Configure an installation workflow job for every frozen platform")
    published_at = _publication(adapter, binding)
    run = adapter.workflow_attempt(_ROLE, workflow_run_id, run_attempt)
    path = run.get("path")
    require(run.get("id") == workflow_run_id and run.get("run_attempt") == run_attempt
            and run.get("workflow_id") == policy["id"] and isinstance(path, str) and path.split("@", 1)[0] == policy["path"]
            and run.get("event") in {"release", "workflow_dispatch"}
            and run.get("head_sha") == binding["source_commit"]
            and (run.get("repository") or {}).get("id") == binding["repository_id"] == (run.get("head_repository") or {}).get("id"),
            "RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "Require the configured workflow at the frozen release source and repository")
    require(run.get("status") == "completed", "RELEASE_SMOKE_PENDING", "The configured release installation run is still pending")
    started, updated = _time(run.get("run_started_at")), _time(run.get("updated_at"))
    require(_time(published_at) <= started <= updated,
            "RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "Installation verification must run after publication")
    jobs = adapter.workflow_attempt_jobs(_ROLE, workflow_run_id, run_attempt)
    installations = _download_receipt(adapter, binding, run, artifact_id)
    assets = _published_assets(adapter, binding)
    observed = {}
    for name, platform in platform_by_file.items():
        evidence = installations[name]
        asset = assets[name]
        require(isinstance(evidence, dict) and evidence.get("platform") == platform
                and all(type(evidence.get(key)) is type(value) and evidence[key] == value for key, value in asset.items())
                and type(evidence.get("installed")) is bool and type(evidence.get("launched")) is bool
                and (evidence["installed"] or not evidence["launched"]), "RELEASE_SMOKE_RECEIPT_INVALID",
                "Installation receipt differs from the frozen asset or includes an invalid outcome")
        label = policy["jobs"][platform]
        matched = [job for job in jobs if job.get("name") == label]
        require(len(matched) == 1 and type(evidence.get("job_id")) is int and matched[0].get("id") == evidence["job_id"]
                and matched[0].get("run_id") == workflow_run_id and matched[0].get("head_sha") == binding["source_commit"]
                and matched[0].get("status") == "completed", "RELEASE_SMOKE_PROVENANCE_UNVERIFIED",
                "Installation receipt must name this attempt's real completed job on the frozen commit")
        job = matched[0]
        observed[name] = {**asset, "platform": platform, "job_id": job["id"], "job_name": label,
                          "job_conclusion": job["conclusion"], "installed": evidence["installed"], "launched": evidence["launched"]}
    conclusions = {item["job_conclusion"] for item in observed.values()}
    all_launched = all(item["installed"] and item["launched"] for item in observed.values())
    if conclusions & _FAILURE or conclusions <= {"success"} and not all_launched:
        status, code = "FAIL", "RELEASE_SMOKE_FAILED"
    elif run["conclusion"] == "success" and conclusions == {"success"} and all_launched:
        status, code = "PASS", None
    else:
        status, code = "BLOCKED", "RELEASE_SMOKE_UNVERIFIED"
    return {"status": status, "code": code, "binding": binding, "published_at": published_at,
            "workflow_id": policy["id"], "workflow_path": policy["path"], "workflow_run_id": workflow_run_id,
            "run_attempt": run_attempt, "artifact_id": artifact_id, "started_at": run["run_started_at"],
            "workflow_conclusion": run["conclusion"], "installations": observed}


def current_release_smoke(adapter, context, observation):
    """Accept only persisted evidence of these release bytes and the current smoke policy."""
    binding = _binding(context, smoke_policy(context["project"]))
    require(observation["binding"] == binding, "RELEASE_SMOKE_PROVENANCE_UNVERIFIED",
            "Saved installation evidence is stale for this Release or policy")
    if observation["status"] != "PASS":
        return observation
    require(_publication(adapter, binding) == observation["published_at"],
            "RELEASE_SMOKE_PROVENANCE_UNVERIFIED", "Saved installation evidence is stale for this published Release")
    actual = _published_assets(adapter, binding)
    require(all(actual[name]["asset_id"] == item["asset_id"] for name, item in observation["installations"].items()),
            "ARTIFACT_BYTES_MISMATCH", "The published release asset IDs changed after installation verification")
    return observation


def newer_release_smoke(selected, previous):
    if selected["binding"] != previous["binding"]:
        return True

    def generation(value):
        return _time(value["started_at"]), value["workflow_run_id"], value["run_attempt"]

    return generation(selected) >= generation(previous)
