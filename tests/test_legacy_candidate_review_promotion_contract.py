"""Old candidates can retain history without authorizing new GitHub mutations."""

import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

from controller import github_runtime
from controller.storage import Store
from test_handoff_contract import handoff_job
import test_release_flow_dev as release
from test_transport_contract import LocalDelivery
from test_verification_contract import listen


SCOPE = "project"
CANDIDATE = "rc1"
LEGACY = "c6f9ad7d06feab438ee420d728a199dcaa715b52"
PHASE = "phase/current"


class LegacyRemote(release.Remote):
    def __init__(self, store):
        super().__init__(store)
        self.pull = None
        self.parents[release.P] = [release.B, release.C]
        self.tree[release.B] = "0" * 40

    def branch_sha(self, role, branch):
        return release.C if branch == PHASE else super().branch_sha(role, branch)

    def open_promotion_pull(self, *, head, base, head_sha, base_sha, candidate_id, marker, reconcile_only):
        assert (head, base, head_sha, base_sha, candidate_id) == (PHASE, "main", release.C, release.B, CANDIDATE)
        if self.pull is None and not reconcile_only:
            self.call("open", reconcile_only=False)
            self.pull = {"number": 8, "repository_id": 42, "head_repository_id": 42,
                         "head_ref": PHASE, "base_ref": "main", "base_sha": release.B, "head_sha": release.C,
                         "state": "open", "draft": False, "merged": False, "merge_commit_sha": release.P,
                         "url": "https://github.com/owner/repo/pull/8"}
        return self.pull

    def pull_request(self, role, number):
        assert number == 8 and self.pull is not None
        return dict(self.pull)

    def serial_protection(self, target):
        assert target == "main"
        return {"app_id": 92, "installation_id": 93, "protection": {
            "restrictions": {"apps": [{"id": 92}], "users": [], "teams": []},
            "enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False}, "required_linear_history": {"enabled": False},
        }, "required_status_checks": {"strict": True, "checks": [{"context": "promote", "app_id": 92}]}}

    def merge_pull_request_at_base(self, number, *, base_sha, tested_sha, head_sha, operation):
        assert (number, base_sha, tested_sha, head_sha) == (8, release.B, release.P, release.C)
        self.call("merge", reconcile_only=False)
        self.tip = release.M
        self.pull.update(state="closed", merged=True, merge_commit_sha=release.M)
        return release.M


def produce_legacy_ledger(home, mode):
    case = release.ReleaseFlowTests()
    case.legacy_candidate = True
    case.setUp()
    try:
        project = case.store.get(SCOPE, "project", SCOPE)
        case.store.put(SCOPE, "project", SCOPE, {**project, "target_branch": PHASE,
                       "control_revision": 0, "plan_revision": 0}, project["revision"])
        candidate = case.store.get(SCOPE, "candidate", CANDIDATE)
        manifest = {key: value for key, value in candidate.items() if key not in {"revision", "candidate_digest"}}
        manifest["phase_id"] = PHASE
        digest = release.delivery._digest(manifest)
        case.store.put(SCOPE, "candidate", CANDIDATE, {**manifest, "candidate_digest": digest}, candidate["revision"])
        case.approval["expected_candidate_digest"] = digest
        assert "candidate_review_ref" not in manifest
        case.operator = release.Caller("local-operator", "operator", SCOPE)
        case.remote = LegacyRemote(case.store)
        case.flow = release.ReleaseFlow(case.store, case.remote)

        if mode == "prepared-promotion":
            case.command("candidate.accept", **case.approval)
            case.command("promotion.open")
            assert case.command("promotion.prepare")["state"] == "PREPARED"
            assert sum(kind == "open" for kind, _ in case.remote.calls) == 1
        else:
            case.promote()
            record = case.command("release.request")
            while record["stage"] != "READY_TO_PUBLISH":
                record = case.command("release.advance")
            if mode == "pending-publish":
                case.remote.lose_reply.add("publish")
                case.reject("OPERATION_UNKNOWN", "release.advance", request="historical-publish")
                assert case.remote.release["draft"] is False
            else:
                assert case.remote.release["draft"] is True

        case.store.backup(home / "state.sqlite")
        copytree(case.store.root / "projects", home / "projects", dirs_exist_ok=True)
        return {"tip": case.remote.tip, "pull": case.remote.pull, "tags": case.remote.tags,
                "release": case.remote.release, "candidate_digest": digest}
    finally:
        case.doCleanups()


@pytest.fixture(scope="module")
def archived_runtime(tmp_path_factory):
    repository = Path(__file__).resolve().parents[1]
    runtime = tmp_path_factory.mktemp("old-candidate-runtime")
    archive = subprocess.run(["git", "-C", str(repository), "archive", LEGACY], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(runtime)], check=True, input=archive)
    return runtime


@pytest.fixture
def legacy_delivery(archived_runtime, tmp_path, request, monkeypatch):
    with TemporaryDirectory(prefix="cc-legacy-candidate-") as root:
        home = Path(root)
        mode = request.param
        env = os.environ | {"PYTHONPATH": str(archived_runtime)}
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), root, mode],
                                cwd=archived_runtime, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        seeded = json.loads(result.stdout)
        with closing(Store(home)) as store:
            remote = LegacyRemote(store)
            remote.tip, remote.pull, remote.tags, remote.release = (
                seeded["tip"], seeded["pull"], seeded["tags"], seeded["release"],
            )

            def journal(kind, **fields):
                remote.calls.append((kind, fields))

            def intent(step):
                with closing(Store(home)) as active:
                    assert active.db.execute(
                        "SELECT 1 FROM outbox WHERE kind=? AND status='PREPARED'", (f"release.{step}",),
                    ).fetchone()

            class Provider:
                def __init__(self, _path):
                    pass

                def identities(self, repository_id, *, permissions_by_role=None):
                    assert repository_id == 42
                    return {"integrate": {}, "leader": {}}

            monkeypatch.setattr(remote, "call", journal)
            monkeypatch.setattr(remote, "assert_write_intent", intent)
            monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
            monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
            candidate = store.get(SCOPE, "candidate", CANDIDATE)
            assert candidate["candidate_digest"] == seeded["candidate_digest"]
            assert "candidate_review_ref" not in candidate
            yield mode, LocalDelivery(home, tmp_path, None), store, remote


async def command(client, operation, label, version):
    return await asyncio.to_thread(handoff_job, client, operation, scope_id=SCOPE, request_id=label,
                                   candidate_id=CANDIDATE, expected_revision=version)


@pytest.mark.parametrize("legacy_delivery", ["prepared-promotion"], indirect=True)
def test_old_approval_open_pull_and_preflight_cannot_dispatch_a_new_merge(legacy_delivery):
    _, client, store, remote = legacy_delivery

    async def exercise():
        async with asyncio.timeout(12), listen(client.home):
            revision = store.get(SCOPE, "candidate", CANDIDATE)["revision"]
            assert store.get(SCOPE, "promotion_pull", CANDIDATE)["number"] == remote.pull["number"] == 8
            assert store.get(SCOPE, "promotion", CANDIDATE)["state"] == "PREPARED"
            rejected = await command(client, "promotion.apply", "fresh-merge-on-legacy-candidate", revision)
            assert [kind for kind, _ in remote.calls if kind == "merge"] == []
            assert remote.tip == release.B and not remote.pull["merged"]
            assert (rejected["status"], rejected.get("error", {}).get("code")) == ("FAILED", "CANDIDATE_REVIEW_UNCONFIRMED")

    asyncio.run(exercise())


@pytest.mark.parametrize("legacy_delivery", ["ready-to-publish", "pending-publish"], indirect=True)
def test_old_release_cannot_publish_again_and_pending_receipt_can_be_observed(legacy_delivery):
    mode, client, store, remote = legacy_delivery

    async def exercise():
        async with asyncio.timeout(12), listen(client.home):
            record = store.get(SCOPE, "release", CANDIDATE)
            assert record["stage"] == "READY_TO_PUBLISH"
            result = await command(client, "release.advance", "current-release-advance", record["revision"])
            published = [(kind, fields["reconcile_only"]) for kind, fields in remote.calls if kind == "publish"]
            if mode == "ready-to-publish":
                assert published == []
                assert remote.release["draft"] is True
                assert (result["status"], result.get("error", {}).get("code")) == ("FAILED", "CANDIDATE_REVIEW_UNCONFIRMED")
            else:
                assert result["status"] == "SUCCEEDED", result
                assert result["result"]["result"]["stage"] == "PUBLISHED"
                assert published == [("publish", True)] and remote.release["draft"] is False

    asyncio.run(exercise())


if __name__ == "__main__":
    print(json.dumps(produce_legacy_ledger(Path(sys.argv[1]), sys.argv[2])))
