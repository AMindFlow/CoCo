from hashlib import sha256
from unittest import TestCase

from controller import delivery
from controller.ci_checkout import checkout_binding, evaluate_checkout, observe_checkout
from controller.storage import canonical


B, H, T, BLOB = (key * 40 for key in "bacd")
WORKFLOW = {"workflow_id": 44, "workflow_path": ".github/workflows/tests.yml", "workflow_blob": BLOB, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies"}
EVIDENCE = {"workflow_run_id": 55, "run_attempt": 2, "artifact_id": 66}


def entry(checkout, artifact_id):
    return {"checked_out_sha": checkout, "artifact_id": artifact_id, "artifact_digest": "sha256:" + "a" * 64}


class Actions:
    owner = "actual"
    repo = "work"

    def __init__(self):
        self.workflow_reads = []
        self.workflow_versions = {B: BLOB, H: BLOB, T: BLOB}
        self.report = {"schema_version": 2, "workflow_run_id": 55, "run_attempt": 2, "producer_check_run_id": 102,
                       "jobs": {"100": entry(T, 170), "101": entry(T, 171)}}
        self.created = "2026-11-30T08:01:00Z"
        self.artifact_name = "coco-checkout-2-102"
        self.producer_conclusion = "success"
        self.sources_completed = "2026-11-30T08:00:45Z"
        self.fragment_created = "2026-11-30T08:00:15Z"
        self.fragment_mismatch = False

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        return {"id": 55, "run_attempt": 2, "status": "completed", "workflow_id": 44,
                "path": WORKFLOW["workflow_path"] + "@refs/pull/3/merge", "repository": {"id": 77},
                "head_repository": {"id": 77}, "head_sha": H, "event": "pull_request", "pull_requests": [{"number": 3}],
                "run_started_at": "2026-11-30T08:00:00Z", "updated_at": "2026-11-30T08:02:00Z"}

    def workflow_blob(self, role, path, commit):
        self.workflow_reads.append((path, commit))
        return self.workflow_versions[commit]

    def artifact_metadata(self, role, artifact_id):
        parent = artifact_id == 66
        name = self.artifact_name if parent else f"coco-job-checkout-2-{artifact_id - 70}"
        return {"id": artifact_id, "name": name, "expired": False, "digest": "sha256:" + "a" * 64,
                "created_at": self.created if parent else self.fragment_created, "workflow_run": {
                    "id": 55, "repository_id": 77, "head_repository_id": 77, "head_sha": H}}

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        assert (source_commit, workflow_run_id) == (H, 55)
        if artifact_id == 66:
            return {"coco-checkout.json": canonical(self.report).encode()}
        check = artifact_id - 70
        checkout = H if self.fragment_mismatch else self.report["jobs"][str(check)]["checked_out_sha"]
        return {"checkout.json": canonical({"check_run_id": check, "checked_out_sha": checkout}).encode()}

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        sources = [{"id": 10 + index, "run_id": 55, "head_sha": H, "status": "completed", "name": name,
                    "completed_at": self.sources_completed, "started_at": "2026-11-30T08:00:03Z",
                    "steps": [{"name": "Install dependencies", "started_at": "2026-11-30T08:00:20Z", "conclusion": "success"}],
                    "check_run_url": f"https://api.github.com/repos/actual/work/check-runs/{100 + index}"}
                   for index, name in enumerate(("Linux", "macOS"))]
        return [*sources, {"id": 12, "run_id": 55, "head_sha": H, "status": "completed", "name": "checkout-evidence",
                           "conclusion": self.producer_conclusion, "started_at": "2026-11-30T08:00:50Z",
                           "completed_at": "2026-11-30T08:01:10Z",
                           "check_run_url": "https://api.github.com/repos/actual/work/check-runs/102"}]


def registered(name, number):
    return {"id": number, "name": name, "app_id": 1, "head_sha": H, "status": "completed", "conclusion": "success"}


class CheckoutTests(TestCase):
    def setUp(self):
        self.github = Actions()
        self.binding = checkout_binding(WORKFLOW, repository_id=77, head_sha=H, base_sha=B, tested_sha=T,
                                       workflow_commits=[B, H, T], pr_number=3)
        self.required = ["Linux", "macOS"]
        self.checks = [registered("Linux", 100), registered("macOS", 101)]

    def test_real_checkout_t_and_reported_h_have_distinct_meaning(self):
        proof = observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        observation = evaluate_checkout(self.required, self.checks, proof, self.binding)
        self.assertEqual((observation["target_sha"], observation["reported_sha"], observation["tested_sha"]), (H, H, T))
        self.assertEqual(observation["sha_relationship"]["kind"], "test_merge")
        self.assertEqual([run["head_sha"] for run in self.checks], [H, H])
        self.assertCountEqual(self.github.workflow_reads, [(WORKFLOW["workflow_path"], sha) for sha in (B, H, T)])

    def test_green_matrix_requires_evidence_of_each_required_checks_own_checkout(self):
        with self.assertRaisesRegex(delivery.DeliveryError, "Collect checkout evidence"):
            evaluate_checkout(self.required, self.checks, None, self.binding)
        for jobs in ({"100": entry(T, 170)}, {"100": entry(T, 170), "101": entry(H, 171)}):
            with self.subTest(jobs=jobs):
                self.github.report["jobs"] = jobs
                proof = observe_checkout(self.github, "develop", self.binding, EVIDENCE)
                with self.assertRaisesRegex(delivery.DeliveryError, "Every required check"):
                    evaluate_checkout(self.required, self.checks, proof, self.binding)
        self.github.report["jobs"] = {"100": entry(T, 170), "101": entry(T, 171)}
        proof = observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        with self.assertRaisesRegex(delivery.DeliveryError, "Every required check"):
            evaluate_checkout(self.required, [*self.checks, registered("macOS", 205)], proof, self.binding)

    def test_same_head_cannot_substitute_old_attempt_or_modified_workflow_definition(self):
        self.github.created = "2026-11-30T07:51:00Z"
        with self.assertRaisesRegex(delivery.DeliveryError, "current workflow attempt producer"):
            observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        self.github.created = "2026-11-30T08:01:00Z"
        self.github.workflow_versions[T] = sha256(b"unapproved definition").hexdigest()[:40]
        with self.assertRaisesRegex(delivery.DeliveryError, "approved workflow definition"):
            observe_checkout(self.github, "develop", self.binding, EVIDENCE)


    def test_github_artifact_needs_the_successful_producer_and_comes_after_source_jobs(self):
        for field, value, message in (
            ("producer_conclusion", "failure", "must complete successfully"),
            ("artifact_name", "coco-checkout-2-101", "current workflow attempt producer"),
            ("created", "2026-11-30T08:00:49Z", "current workflow attempt producer"),
            ("created", "2026-11-30T08:01:11Z", "current workflow attempt producer"),
            ("sources_completed", "2026-11-30T08:01:00Z", "unverifiable job"),
        ):
            with self.subTest(field=field, value=value):
                self.github = Actions()
                setattr(self.github, field, value)
                with self.assertRaisesRegex(delivery.DeliveryError, message):
                    observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        self.github = Actions()
        proof = observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        self.assertEqual(proof["producer_check_run_id"], 102)
        failed = {**self.checks[0], "conclusion": "failure"}
        with self.assertRaises(delivery.DeliveryError) as captured:
            evaluate_checkout(self.required, [failed, self.checks[1]], proof, self.binding)
        self.assertEqual(captured.exception.code, "CI_CHECKS_NOT_PASSED")

    def test_later_same_name_fragment_and_different_archived_checkout_do_not_count(self):
        for created in ("2026-11-30T08:00:20Z", "2026-11-30T08:00:39Z"):
            with self.subTest(created=created):
                self.github.fragment_created = created
                with self.assertRaisesRegex(delivery.DeliveryError, "before this job executes project code"):
                    observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        self.github.fragment_created = "2026-11-30T08:00:15Z"
        self.github.report["jobs"]["100"]["artifact_digest"] = "sha256:" + "b" * 64
        with self.assertRaisesRegex(delivery.DeliveryError, "fragment digest differs"):
            observe_checkout(self.github, "develop", self.binding, EVIDENCE)
        self.github.report["jobs"]["100"] = entry(T, 170)
        self.github.fragment_mismatch = True
        with self.assertRaisesRegex(delivery.DeliveryError, "fragment contents differ"):
            observe_checkout(self.github, "develop", self.binding, EVIDENCE)

    def test_phase_proof_requires_exact_protected_branch_and_checkout_sha(self):
        binding = checkout_binding(WORKFLOW, repository_id=77, head_sha=H, base_sha=B, tested_sha=H,
                                   workflow_commits=[B, H], phase_ref="phase/delivery")
        workflow = self.github.workflow_attempt("leader", 55, 2)
        self.github.workflow_attempt = lambda *args: workflow
        with self.assertRaisesRegex(delivery.DeliveryError, "another protected workflow ref"):
            observe_checkout(self.github, "leader", binding, EVIDENCE)
        workflow.update(event="push", head_branch="phase/other")
        with self.assertRaisesRegex(delivery.DeliveryError, "another protected workflow ref"):
            observe_checkout(self.github, "leader", binding, EVIDENCE)
        workflow["head_branch"] = "phase/delivery"
        wrong_checkout = observe_checkout(self.github, "leader", binding, EVIDENCE)
        with self.assertRaisesRegex(delivery.DeliveryError, "required check needs evidence"):
            evaluate_checkout(self.required, self.checks, wrong_checkout, binding)
        self.github.report["jobs"] = {"100": entry(H, 170), "101": entry(H, 171)}
        checkout = observe_checkout(self.github, "leader", binding, EVIDENCE)
        result = evaluate_checkout(self.required, self.checks, checkout, binding)
        self.assertEqual(result["tested_sha"], H)
