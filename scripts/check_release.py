"""Validate the published fixture wheel and emit release-smoke.json."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from check_wheel import install_and_check


def github(path):
    return json.loads(subprocess.check_output(["gh", "api", path]))


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    release_id = int(os.environ["RELEASE_ID"])
    workflow_id = int(os.environ["GITHUB_RUN_ID"])
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    check_run_id = int(os.environ["CHECK_ID"])
    source = os.environ["GITHUB_SHA"]
    release = github(f"repos/{repo}/releases/{release_id}")
    assert release["id"] == release_id and release["published_at"] and not release["draft"]
    tag = release["tag_name"]
    asset, = release["assets"]
    name = "coco_add_fixture-0.0.0-py3-none-any.whl"
    assert asset["name"] == name and asset["state"] == "uploaded"
    jobs = github(f"repos/{repo}/actions/runs/{workflow_id}/attempts/{attempt}/jobs")["jobs"]
    job, = (entry for entry in jobs if entry["check_run_url"].endswith(f"/check-runs/{check_run_id}"))
    with TemporaryDirectory(prefix="coco-release-download-") as folder:
        subprocess.run(["gh", "release", "download", tag, "--repo", repo, "--pattern", name, "--dir", folder], check=True)
        wheel = Path(folder) / name
        raw = wheel.read_bytes()
        digest = sha256(raw).hexdigest()
        assert asset["digest"] == f"sha256:{digest}" and asset["size"] == len(raw)
        os.environ.pop("GH_TOKEN", None)
        evidence = {"platform": "macos", "asset_id": asset["id"], "sha256": digest, "size_bytes": len(raw),
                    "job_id": job["id"], "installed": False, "launched": False}
        try:
            install_and_check(wheel, include_independent_tests=False, outcome=evidence)
            evidence["launched"] = True
        finally:
            Path("release-smoke.json").write_text(json.dumps({"schema_version": 1, "release_id": release_id,
                "tag": tag, "source_commit": source, "workflow_run_id": workflow_id, "run_attempt": attempt,
                "installations": {name: evidence}}, sort_keys=True))


if __name__ == "__main__":
    main()
