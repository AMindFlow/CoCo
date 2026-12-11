"""Run a noninteractive text CLI as a CoCo Worker."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deliveryctl", default="deliveryctl", help="Path to the installed CoCo CLI")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Third-party CLI and arguments after --")
    arguments = parser.parse_args()
    command = arguments.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("provide a CLI and its arguments after --")
    if not all(os.environ.get(key) for key in ("COCO_HOME", "COCO_TOKEN", "COCO_CONTEXT_PATH", "COCO_RESULT_PATH")):
        parser.error("run this wrapper inside a CoCo CLI attempt")

    context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
    # Only deliveryctl needs the current attempt's CoCo token.
    cli_environment = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
                       if key in os.environ}
    completed = subprocess.run(command, input=context["goal"], encoding="utf-8", stdout=subprocess.PIPE,
                               env=cli_environment, check=False)
    if completed.returncode:
        return completed.returncode if completed.returncode > 0 else 128 - completed.returncode

    payload = {"scope_id": context["project_id"], "run_id": context["run_id"],
               "request_id": "cli-worker-output-" + context["attempt_id"], "content": completed.stdout}
    with NamedTemporaryFile("w", encoding="utf-8") as request:
        json.dump(payload, request, ensure_ascii=False)
        request.flush()
        response = subprocess.check_output([arguments.deliveryctl, "object.put", "--payload", "@" + request.name],
                                           encoding="utf-8")

    binding = {key: context[key] for key in ("project_id", "task_id", "attempt_id", "task_revision",
                                            "task_brief_digest", "authority_epoch")}
    manifest = {"schema_version": 1, **binding, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": json.loads(response)["result"]["object_ref"]}]}
    destination = Path(os.environ["COCO_RESULT_PATH"])
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / "result.json"
        staged.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        staged.replace(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
