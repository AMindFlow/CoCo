"""Retain only DONE work whose original rule inputs survive a private handoff."""

from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from test_execution_contract import ExecutionProject, git, start_arguments
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery, local_delivery


HOST_HANDLE = "fixture:unportable-host-handle"


def commit_rule(repo, rule):
    (repo / "AGENTS.md").write_text(rule)
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-m", "Record fixture rules")
    return git(repo, "rev-parse", "HEAD")


def complete_analysis(source):
    project = ExecutionProject(source, source.workspace)
    held = project.write("subagent.reserve", **project.reservation(project.chain(), {
        "mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}))
    began = project.write("subagent.begin", **start_arguments(held))
    running = project.write("subagent.bind", attempt_id=began["attempt_id"], expected_revision=began["revision"], handle=HOST_HANDLE)
    context = project.read("task.context", task_id="work", attempt_id=running["attempt_id"])
    output = project.write("object.put", content="Verified analysis result.")["object_ref"]
    manifest = {key: context[key] for key in ("schema_version", "project_id", "task_id", "task_revision", "task_brief_digest",
                                               "attempt_id", "authority_epoch")}
    project.write("task.submit_result", attempt_id=running["attempt_id"], expected_revision=running["task_revision"],
                  manifest={**manifest, "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": output}]})
    running = project.read("subagent.status", attempt_id=running["attempt_id"])
    project.write("subagent.confirm_exit", attempt_id=running["attempt_id"], expected_revision=running["revision"],
                  exit_code=0, evidence_ref="fixture:observed-terminal")
    review = project.write("object.put", content="Review the analysis output under the pinned rules.")["object_ref"]
    current = project.read("task.get", task_id="work")
    done = project.write("task.complete", task_id="work", expected_revision=current["revision"], review_ref=review)
    assert done["state"] == "DONE"
    return project, held, context


def test_private_handoff_retains_the_original_rule_closure_and_rebuilds_when_missing(local_delivery):
    source = local_delivery
    git(source.workspace, "init", "-b", "main")
    original_rule = "Inspect the pinned output using the approved procedure.\n"
    original_commit = commit_rule(source.workspace, original_rule)
    project, held, context = complete_analysis(source)
    assert context["inputs"]["instruction_source_commit"] == original_commit

    later_rule = "Use this different rule in a future approved task.\n"
    assert commit_rule(source.workspace, later_rule) != original_commit
    revision = project.read("project.status")["project"]["revision"]
    checkpoint = project.write("checkpoint.create", expected_revision=revision)
    [record] = checkpoint["manifest"]["task_frontier"]
    rule_ref = record["rules_snapshot_ref"]
    assert {"kind": "rules_snapshot", "digest": rule_ref} in checkpoint["manifest"]["object_refs"]

    key_file = source.workspace / "fixture-handoff.key"
    archive = source.workspace / "fixture-handoff.coco"
    key_ready = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="fixture-key", key_file=str(key_file))
    assert key_ready["status"] == "SUCCEEDED"
    exported = handoff_job(source, "handoff.export", scope_id="alpha", request_id="export-rules", expected_revision=revision,
                           key_file=str(key_file), destination=str(archive))
    assert exported["status"] == "SUCCEEDED", exported
    header = b"CoCoProjectExport\x01"
    content = archive.read_bytes()
    assert content.startswith(header)
    raw = AESGCM(key_file.read_bytes()).decrypt(content[len(header):len(header) + 12], content[len(header) + 12:], header)
    exported_snapshot = json.loads(raw)
    objects = {reference: b64decode(row["data"], validate=True) for reference, row in exported_snapshot["objects"].items()}
    assert held["context_ref"] not in objects
    for private in (str(source.workspace.resolve()), HOST_HANDLE, held["ticket"]):
        assert private.encode() not in raw and all(private.encode() not in body for body in objects.values())
    assert sha256(objects[rule_ref]).hexdigest() == rule_ref
    rule_snapshot = json.loads(objects[rule_ref])
    assert rule_snapshot == {"schema_version": 1, "task_id": "work", "task_revision": context["task_revision"],
        "task_brief_digest": context["task_brief_digest"], "effective_specs_digest": context["inputs"]["effective_specs_digest"],
        "spec_profile_revision": context["inputs"]["spec_profile_revision"], "role": "test", "instruction_source_commit": original_commit,
        "role_rules": context["role_rules"], "applicable_instructions": context["applicable_instructions"]}
    assert [entry["content"] for entry in rule_snapshot["applicable_instructions"]] == [original_rule]

    target_repo = source.workspace / "target-rule-checkout"
    target_repo.mkdir()
    git(target_repo, "init", "-b", "main")
    commit_rule(target_repo, later_rule)
    with TemporaryDirectory(prefix="cc-rules-") as directory:
        target = LocalDelivery(Path(directory), target_repo, source.resources)
        try:
            target.start()
            imported = handoff_job(target, "handoff.import", scope_id="authority", request_id="import-rules", expected_absent=True,
                                   key_file=str(key_file), source=str(archive), target_project_id="restored")
            assert imported["status"] == "SUCCEEDED", imported
            scope = {"scope_id": "restored"}
            target_project = target.cli("project.status", **scope)["project"]
            target.cli("project.attach", **scope, request_id="attach-unapproved-rules", expected_revision=target_project["revision"],
                       workspace=str(target_repo))
            retained = target.cli("recover.plan", **scope)
            assert retained["selected_checkpoint"] == checkpoint["checkpoint_id"]
            assert retained["keep_tasks"] == ["work"] and retained["authority_status"] == "RECOVERY_READ_ONLY"
            assert target.cli("object.get", **scope, object_ref=rule_ref)["content"].encode() == objects[rule_ref]

            [blob] = target.home.glob(f"projects/*/objects/{rule_ref}")
            unavailable = target.home / "rule-input-quarantine"
            blob.rename(unavailable)
            try:
                rebuild = target.cli("recover.plan", **scope)
                assert rebuild["selected_checkpoint"] == checkpoint["checkpoint_id"]
                assert rebuild["keep_tasks"] == [] and rebuild["rebuild_tasks"] == ["work"]
                assert rebuild["rebuild_reasons"]["work"] == "TASK_RULES_UNAVAILABLE"
                assert any(item.get("task_id") == "work" and item.get("ref") == rule_ref for item in rebuild["missing_inputs"])
            finally:
                unavailable.rename(blob)
        finally:
            target.close()
