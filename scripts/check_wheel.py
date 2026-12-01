"""Install a supplied wheel into a fresh environment and check the actual CLI."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import venv


def install_and_check(wheel, *, include_independent_tests, outcome=None):
    root = Path(__file__).resolve().parents[1]
    wheel = Path(wheel).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="coco-fixture-wheel-") as folder:
        environment = Path(folder) / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / "bin" / "python"
        subprocess.run([python, "-m", "pip", "install", "--no-index", "--no-deps", wheel], cwd=folder, check=True)
        if outcome is not None:
            outcome["installed"] = True
        if include_independent_tests:
            if (root / "tests/test_installed_cli.py").is_file():
                subprocess.run([python, "-m", "unittest", "discover", "-s", root / "tests", "-v"], cwd=folder, check=True)
            if (test := root / "tests/test_coco_add.py").is_file():
                env = {**os.environ, "PATH": str(environment / "bin") + os.pathsep + os.environ["PATH"]}
                subprocess.run([python, test], cwd=folder, env=env, check=True)
        command = environment / "bin" / "coco-add"
        for args, expected in [(("2", "3"), b"5\n"), (("-2", "3"), b"1\n"), (("+7", "-7"), b"0\n")]:
            observed = subprocess.run([command, *args], cwd=folder, capture_output=True, timeout=10)
            if (observed.returncode, observed.stdout, observed.stderr) != (0, expected, b""):
                raise SystemExit(f"Installed fixture did not satisfy arithmetic case {args!r}")
        for args in (("a", "3"), ("2", "3.5"), ("2",), ("2", "3", "4")):
            observed = subprocess.run([command, *args], cwd=folder, capture_output=True, timeout=10)
            if not observed.returncode or observed.stdout or not observed.stderr.strip():
                raise SystemExit(f"Installed fixture did not satisfy input error case {args!r}")



if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("wheel", type=Path)
    args.add_argument("--smoke-only", action="store_true")
    parsed = args.parse_args()
    install_and_check(parsed.wheel, include_independent_tests=not parsed.smoke_only)
