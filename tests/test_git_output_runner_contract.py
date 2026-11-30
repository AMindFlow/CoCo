"""D.5 Worker Git output through the real daemon and controlled CLI Runner."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from test_execution_contract import ExecutionProject, checkout, git, start_arguments
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery, local_delivery


def assert_handoff_keeps_git_output_closure(source, project, task_record, objects):
    key = source.workspace / "git-output-transfer.key"
    generated = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="output-key", key_file=str(key))
    assert generated["status"] == "SUCCEEDED", generated
    bundle = source.workspace / "git-output.coco"
    current_project = project.read("project.status")["project"]
    exported = handoff_job(
        source,
        "handoff.export",
        scope_id="alpha",
        request_id="output-export",
        expected_revision=current_project["revision"],
        destination=str(bundle),
        key_file=str(key),
    )
    assert exported["status"] == "SUCCEEDED", exported

    workspace = source.workspace / "restored-host"
    workspace.mkdir()
    resources = workspace / "orchestrator.json"
    resources.write_bytes(source.resources.read_bytes())
    with TemporaryDirectory(prefix="cc-") as directory:
        target = LocalDelivery(Path(directory), workspace, resources)
        try:
            target.start()
            imported = handoff_job(
                target,
                "handoff.import",
                scope_id="authority",
                request_id="output-import",
                expected_absent=True,
                key_file=str(key),
                source=str(bundle),
                target_project_id="restored",
            )
            assert imported["status"] == "SUCCEEDED", imported
            observed = target.cli("task.get", scope_id="restored", task_id="work")
            assert observed["output_manifest_ref"] == task_record["output_manifest_ref"]
            assert observed["required_object_refs"] == task_record["required_object_refs"]
            for ref, content in objects.items():
                copied = target.cli("object.get", scope_id="restored", object_ref=ref)
                assert copied["content"] == content
        finally:
            target.close()


@pytest.mark.parametrize(
    ("changed_file", "self_reported"),
    [("artifact.txt", False), ("outside.txt", False), ("artifact.txt", True)],
    ids=["owned", "out_of_scope", "self_reported_git_metadata"],
)
def test_runner_adopts_only_valid_git_commit_results(local_delivery, checkout, changed_file, self_reported):
    repo, base = checkout
    project = ExecutionProject(local_delivery, repo, kind="change")
    prepared = project.prepare(base)
    revision = prepared["task_revision"]
    worker = """
import json
import os
import subprocess
import sys
from pathlib import Path

file_name = sys.argv[1]
Path(file_name).write_bytes(b"\\x00binary fixture output\\xff")
subprocess.run(["git", "add", "--", file_name], check=True)
subprocess.run([
    "git", "-c", "user.name=Fixture Worker", "-c", "user.email=worker@example.test",
    "commit", "-m", "Produce a Git output",
], check=True)
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
manifest = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text())
if len(sys.argv) == 3:
    result = {
        "kind": "object", "ref": sys.argv[2], "source_kind": "git_commit",
        "commit": commit, "required_object_refs": ["f" * 64],
    }
else:
    result = {"kind": "git_commit", "ref": commit}
manifest.update(schema_version=1, outcome="OUTPUT_READY", outputs=[result])
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest))
"""
    argv = [sys.executable, "-c", worker, changed_file]
    if self_reported:
        ordinary_object = project.write("object.put", content="An ordinary scoped output.")["object_ref"]
        argv.append(ordinary_object)
    invocation = {"mode": "cli", "argv": argv, "harness_family": "fixture"}
    chain = project.chain(revision)
    held = project.write("subagent.reserve", **project.reservation(chain, invocation, revision=revision))
    project.write("subagent.start", **start_arguments(held))
    terminal = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
    task_record = project.read("task.get", task_id="work")
    head = git(Path(prepared["workspace"]), "rev-parse", "HEAD")
    assert head != base
    assert terminal["exit_code"] == 0
    assert git(repo, "status", "--porcelain") == ""
    original = json.loads(project.read("object.get", object_ref=terminal["result_ref"])["content"])
    if self_reported:
        assert original["outputs"][0]["commit"] == head
        assert terminal["state"] == "SUCCEEDED"
        assert task_record["state"] == "OUTPUT_READY"
        assert task_record["verified_git_commits"] == []
        assert task_record["required_object_refs"] == [ordinary_object]
        normalized = json.loads(project.read("object.get", object_ref=task_record["output_manifest_ref"])["content"])
        assert normalized["outputs"] == [{"kind": "object", "ref": ordinary_object}]
        return

    assert original["outputs"] == [{"kind": "git_commit", "ref": head}]
    if changed_file == "outside.txt":
        assert terminal["state"] == "FAILED"
        assert terminal["failure_class"] == "RESULT_INVALID"
        assert terminal["result_error"]["code"] == "PR_PATH_SCOPE_VIOLATION"
        assert task_record["state"] == "BLOCKED"
        assert not task_record.get("output_manifest_ref")
        assert not task_record.get("required_object_refs")
        assert not task_record.get("verified_git_commits")
        return

    assert terminal["state"] == "SUCCEEDED"
    assert task_record["state"] == "OUTPUT_READY"
    assert task_record["verified_git_commits"] == [head]
    manifest_ref = task_record["output_manifest_ref"]
    manifest_text = project.read("object.get", object_ref=manifest_ref)["content"]
    (normalized,) = json.loads(manifest_text)["outputs"]
    assert normalized["source_kind"] == "git_commit"
    assert normalized["commit"] == head
    receipt_text = project.read("object.get", object_ref=normalized["ref"])["content"]
    (patch,) = json.loads(receipt_text)["objects"]
    assert set(task_record["required_object_refs"]) == {normalized["ref"], patch["ref"]}
    patch_text = project.read("object.get", object_ref=patch["ref"])["content"]
    assert "GIT binary patch" in patch_text

    assert_handoff_keeps_git_output_closure(
        local_delivery, project, task_record,
        {manifest_ref: manifest_text, normalized["ref"]: receipt_text, patch["ref"]: patch_text},
    )
