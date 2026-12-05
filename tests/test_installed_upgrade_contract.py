"""NFR-07 installed runtime upgrades preserve the confirmed baseline and user configuration."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_dsh_packaged_runner_contract import build_local_wheel, install_local_wheel
from test_generic_cli_wrapper_contract import InstalledLocalDelivery
from test_transport_contract import register_project


LEGACY = "c454ad8c780793f095c3f7e1978612162de9b1a8"
SCOPE = "installed-upgrade"


def installed_source(runtime, source):
    response = subprocess.run([str(runtime["python"]), "-c", """
import json
from controller import daemon, storage
print(json.dumps({'storage': storage.__file__, 'daemon': daemon.__file__}))
"""], cwd=runtime["runtime"], env=runtime["env"], text=True, capture_output=True, check=True)
    modules = {}
    for name, file in json.loads(response.stdout).items():
        installed = Path(file).resolve()
        expected = source / "controller" / f"{name}.py"
        assert installed.is_relative_to(runtime["site_packages"].resolve()), installed
        assert installed.read_bytes() == expected.read_bytes(), name
        modules[name] = sha256(installed.read_bytes()).hexdigest()
    return modules


def test_installed_wheel_upgrade_keeps_baseline_and_orchestrator_bytes(tmp_path):
    source = Path(__file__).resolve().parents[1]
    old_source = tmp_path / "legacy-source"
    old_source.mkdir()
    archive = subprocess.run(["git", "-C", str(source), "archive", LEGACY], capture_output=True,
                             env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
    assert archive.returncode == 0, f"Required legacy source {LEGACY} is unavailable: {archive.stderr.decode()}"
    subprocess.run(["tar", "-xf", "-", "-C", str(old_source)], input=archive.stdout, check=True)
    current = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    old_wheel = build_local_wheel(old_source, tmp_path / "old-wheel")
    new_wheel = build_local_wheel(source, tmp_path / "new-wheel")
    wheel_digests = [sha256(file.read_bytes()).hexdigest() for file in (old_wheel, new_wheel)]
    assert wheel_digests[0] != wheel_digests[1]

    runtime = install_local_wheel(old_wheel, tmp_path)
    runtime["env"] = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
                      if key in os.environ}
    legacy = installed_source(runtime, old_source)
    resources = tmp_path / "orchestrator.json"
    resource_bytes = (
        b' { "g" : { "maxConcurrent" : 1, "pool" : { "test" : [\n'
        b'   { "model" : "fixture", "harness" : "fixture", "effort" : "high" } ] } } }\n\n'
    )
    resources.write_bytes(resource_bytes)

    with TemporaryDirectory(prefix="cc-upgrade-") as home:
        daemon = InstalledLocalDelivery(Path(home), tmp_path, resources, runtime)
        try:
            daemon.start()
            register_project(daemon, SCOPE)
            specification = "旧环境确认的规格。\r\n Preserve these exact bytes.\n"
            spec = daemon.cli("object.put", scope_id=SCOPE, request_id="save-approved-specification",
                              content=specification)["result"]["object_ref"]
            approved = daemon.cli("baseline.confirm", scope_id=SCOPE, request_id="confirm-upgrade-baseline", expected_revision=0,
                                  baseline={"requirements": ["Preserve this approved baseline"], "spec_object_refs": [spec]},
                                  raw_message="Approve the baseline for the installation upgrade fixture.",
                                  actor_id="fixture-user")["result"]
            assert approved["baseline_ref"] != spec and approved["baseline_revision"] == 1
            fields = ("baseline_ref", "baseline_revision", "effective_specs_digest", "approved_spec_digests")

            def baseline_binding():
                project = daemon.cli("project.status", scope_id=SCOPE)["project"]
                return {name: project[name] for name in fields}

            def read_objects():
                return {ref: daemon.cli("object.get", scope_id=SCOPE, object_ref=ref)["content"].encode("utf-8")
                        for ref in (approved["baseline_ref"], spec)}

            baseline = baseline_binding()
            assert baseline == {name: approved[name] for name in fields}
            objects = read_objects()
            assert objects[spec] == specification.encode("utf-8")
            assert all(sha256(data).hexdigest() == ref for ref, data in objects.items())
            assert resources.read_bytes() == resource_bytes

            previous = daemon.daemon
            daemon.close()
            assert previous.returncode == 0
            subprocess.run([str(runtime["python"]), "-m", "pip", "install", "--no-index", "--no-deps",
                            "--force-reinstall", str(new_wheel)], cwd=tmp_path, env=runtime["env"], check=True)
            upgraded = installed_source(runtime, source)
            assert upgraded["storage"] != legacy["storage"]
            daemon.start()
            assert daemon.daemon.pid != previous.pid
            assert baseline_binding() == baseline
            assert read_objects() == objects
            assert resources.read_bytes() == resource_bytes
        finally:
            daemon.close()

    print("NFR-07 installed upgrade", json.dumps({
        "legacy_commit": LEGACY, "current_checkout": current, "wheel_sha256": wheel_digests,
        "installed_legacy_source_sha256": legacy, "installed_current_source_sha256": upgraded,
        "installed_site_packages": str(runtime["site_packages"]),
        "baseline_ref": baseline["baseline_ref"], "spec_object_ref": spec,
        "orchestrator_sha256": sha256(resource_bytes).hexdigest(), "same_private_home_and_venv": True,
    }, sort_keys=True))
