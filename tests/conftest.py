"""Pytest xdist worker and distribution defaults for isolated parallel regression."""

import os
import pytest


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    raw = os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return min(12, max(1, os.cpu_count() or 1))


def pytest_configure(config):
    if getattr(config.option, "numprocesses", None):
        raw_args = [str(a) for a in getattr(config.invocation_params, "args", ())]
        if not any(a == "--dist" or a.startswith("--dist=") for a in raw_args):
            if getattr(config.option, "dist", None) == "load":
                config.option.dist = "loadfile"
