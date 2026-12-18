"""Official MCP SDK facade. Disconnecting it cannot stop deliveryd."""
import argparse
import asyncio
import json
import os
from typing import Literal
import warnings

warnings.filterwarnings("ignore", message=r"Field 'lifespan' has an incomplete definition.*", category=UserWarning)

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from adapters import wakeup_harnesses
from cli.client import request
from controller.command_contracts import DEFAULT_WAVE_TIMEOUT_SECONDS
from controller.errors import DeliveryError

server = FastMCP("CoCo Delivery")
_HOME_OVERRIDE: str | None = None


@server.tool()
async def delivery_command(command: str, payload: dict) -> dict:
    """Call a scoped delivery command. Mutations require request_id and expected revision.

    Scope and authority are bound to COCO_TOKEN, never to a role supplied in payload.
    First local run: discover commands with command.list, then use resources.bootstrap_local,
    project.register, baseline.confirm, plan.commit, run.start, oracle.apply_decomposition,
    wave.advance, candidate.freeze_local, and project.brief.
    Read project.status/task.get/events.read before planning a mutation.
    Poll branch.push jobs with job.status. Use branch.push.reconcile with the
    original_request_id to observe an unknown push without repeating it.
    Protected PR integration and promotion also use job.status and explicit
    reconciliation with original_request_id after an unknown outcome.
    Native merge queue uses merge_queue.start, merge_queue.advance and
    merge_queue.reconcile. Poll job.status to find the durable queue operation.
    Use verification.prepare and verification.observe for independent Test/Develop PRs.
    Use verification.reconcile with the verification_id after an unknown ref push.
    Poll doctor jobs with job.status to read the configuration checklist.
    Use metrics.read with an explicit scope_id for recent local request timings.
    """
    try:
        if not os.environ.get("COCO_TOKEN"):
            raise DeliveryError("AUTH_REQUIRED", "MCP requires an explicitly scoped COCO_TOKEN")
        if command in {"wave.start", "wave.advance", "harness.dispatch"} and isinstance(callback := payload.get("callback"), dict):
            resolver = getattr(wakeup_harnesses, "resolve_wakeup_callback", None)
            if resolver is not None:
                callback = callback.copy()
                resolved = await asyncio.to_thread(resolver, callback)
                payload = {**payload, "callback": callback if resolved is None else resolved}
        return await request(command, payload, home=_HOME_OVERRIDE, token=os.environ["COCO_TOKEN"])
    except DeliveryError as error:
        raise ToolError(json.dumps({"code": error.code, "message": str(error), **error.details}, ensure_ascii=False)) from None


@server.tool()
async def delivery_command_list(category: str | None = None, names_only: bool | None = None) -> dict:
    """List public commands, optionally filtered by category."""
    payload = {key: value for key, value in locals().items() if value is not None}
    return await delivery_command("command.list", payload)


@server.tool()
async def delivery_command_contract(command: str) -> dict:
    """Read the input contract and example for a public command."""
    return await delivery_command("command.contract", {"command": command})


@server.tool()
async def delivery_project_status(project_id: str) -> dict:
    """Return current project summary without synchronous external calls."""
    return await delivery_command("project.status", {"scope_id": project_id})


@server.tool()
async def delivery_events_read(project_id: str, cursor: int | None = None, limit: int = 100,
                               session_id: str | None = None) -> list:
    """Read durable Inbox events after an explicit or bound session cursor."""
    payload = {"scope_id": project_id, "limit": limit}
    if cursor is not None:
        payload["cursor"] = cursor
    if session_id is not None:
        payload["session_id"] = session_id
    return await delivery_command("events.read", payload)


@server.tool()
async def delivery_task_dispatch(project_id: str, request_id: str, task_id: str, expected_revision: int,
                                 config_groups: list[str], run_id: str | None = None,
                                 workspace_prepare: dict | None = None, ordered_option_ids: list[str] | None = None,
                                 constraints: dict | None = None, allow_cross_group: bool | None = None,
                                 selection_reason: str | None = None, max_attempts_per_candidate: int | None = None,
                                 max_total_attempts: int | None = None, invocation: dict | None = None) -> dict:
    """Prepare and dispatch a task using the approved resource pool."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("task.dispatch", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_task_batch_dispatch(project_id: str, request_id: str, config_groups: list[str],
                                       run_id: str | None = None, task_ids: list[str] | None = None,
                                       base_commit: str | None = None, max_tasks: int | None = None,
                                       constraints: dict | None = None, max_attempts_per_candidate: int | None = None,
                                       max_total_attempts: int | None = None) -> dict:
    """Dispatch a wave of ready tasks within available resource group capacity."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("task.batch_dispatch", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_wave_advance(project_id: str, request_id: str, config_groups: list[str],
                                run_id: str | None = None, task_ids: list[str] | None = None,
                                base_commit: str | None = None, max_tasks: int | None = None,
                                constraints: dict | None = None, max_attempts_per_candidate: int | None = None,
                                max_total_attempts: int | None = None, timeout_seconds: float = DEFAULT_WAVE_TIMEOUT_SECONDS,
                                auto_verify: bool = True, test_runner: str | None = None,
                                python_executable: str | None = None, node_executable: str | None = None,
                                ui_probe: dict | None = None, compact: bool = True,
                                async_mode: bool = False, callback: dict | None = None,
                                caller_harness: str | None = None,
                                execution_mode: Literal["auto", "native_lease", "cli_sandbox"] | None = None,
                                lease_ttl_seconds: int | None = None, max_grants: int | None = None,
                                notify_on: Literal["wave_terminal", "any_terminal", "failed_only", "none"] | None = None) -> dict:
    """Dispatch ready tasks, wait for the wave, and optionally run local verification."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("wave.advance", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_wave_acquire(project_id: str, request_id: str, config_groups: list[str],
                               run_id: str | None = None, task_ids: list[str] | None = None,
                               execution_mode: Literal["auto", "native_lease", "cli_sandbox"] = "auto",
                               caller_harness: str | None = None, lease_ttl_seconds: int | None = None,
                               max_grants: int | None = None, base_commit: str | None = None,
                               constraints: dict | None = None, max_attempts_per_candidate: int | None = None,
                               max_total_attempts: int | None = None) -> dict:
    """Grant ready tasks leases up to available resource capacity."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("wave.acquire", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_lease_release(project_id: str, request_id: str, releases: list[dict], run_id: str | None = None) -> dict:
    """Release one or more finished attempts and report available capacity."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("lease.release", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_lease_renew(project_id: str, request_id: str, attempt_id: str | None = None,
                              lease_id: str | None = None, lease_ttl_seconds: int | None = None,
                              run_id: str | None = None) -> dict:
    """Extend the expiry of an active lease."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("lease.renew", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_wave_collect_and_verify(project_id: str, request_id: str, run_id: str | None = None,
                                          releases: list[dict] | None = None, attempt_ids: list[str] | None = None,
                                          test_task_id: str | None = None, develop_task_ids: list[str] | None = None,
                                          test_runner: str | None = None, python_executable: str | None = None,
                                          node_executable: str | None = None, ui_probe: dict | None = None,
                                          wall_seconds: float | None = None, compact: bool = True,
                                          develop_task_id: str | None = None) -> dict:
    """Collect completed attempts and run combined local verification."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("wave.collect_and_verify", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_harness_dispatch(
    project_id: str, request_id: str, purpose: Literal["cross_review", "visual_review", "analysis"],
    config_groups: list[str], prompt: str, run_id: str | None = None,
    role: Literal["review", "visual_review", "test", "develop"] | None = None,
    sandbox_mode: Literal["read_only"] | None = None,
    constraints: dict | None = None, ordered_option_ids: list[str] | None = None,
    input_refs: list[str] | None = None, verification_id: str | None = None,
    attachment_relpaths: list[str] | None = None, cwd_relpath: str | None = None,
    timeout_seconds: float | None = None, wait: bool | None = None, callback: dict | None = None,
    notify_on: Literal["wave_terminal", "any_terminal", "failed_only", "none"] | None = None,
) -> dict:
    """Run a managed auxiliary review or analysis."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("harness.dispatch", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_harness_status(project_id: str, dispatch_id: str) -> dict:
    """Read progress and results for an auxiliary harness dispatch."""
    return await delivery_command("harness.status", {"scope_id": project_id, "dispatch_id": dispatch_id})


@server.tool()
async def delivery_wave_start(project_id: str, request_id: str, config_groups: list[str],
                              run_id: str | None = None, task_ids: list[str] | None = None,
                              caller_harness: str | None = None,
                              execution_mode: Literal["auto", "native_lease", "cli_sandbox"] | None = None,
                              lease_ttl_seconds: int | None = None, max_grants: int | None = None,
                              auto_verify: bool = True, test_runner: str | None = None,
                              python_executable: str | None = None, node_executable: str | None = None,
                              ui_probe: dict | None = None, timeout_seconds: float = DEFAULT_WAVE_TIMEOUT_SECONDS,
                              callback: dict | None = None,
                              notify_on: Literal["wave_terminal", "any_terminal", "failed_only", "none"] | None = None,
                              base_commit: str | None = None, constraints: dict | None = None,
                              max_attempts_per_candidate: int | None = None, max_total_attempts: int | None = None) -> dict:
    """Start a durable background wave with an optional wakeup callback."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("wave.start", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_wave_status(project_id: str, wave_job_id: str) -> dict:
    """Read the dispatch, verification and wakeup receipts for a background wave."""
    return await delivery_command("wave.status", {"scope_id": project_id, "wave_job_id": wave_job_id})


@server.tool()
async def delivery_project_wait(project_id: str, after_cursor: int | None = None, session_id: str | None = None,
                                timeout_seconds: float = 30.0, limit: int = 100, event_types: list[str] | None = None,
                                task_ids: list[str] | None = None, attempt_ids: list[str] | None = None,
                                include_authority: bool = False, ack_consumed: bool = False,
                                wait_for: str | None = None, wave_job_id: str | None = None,
                                verification_id: str | None = None, include_brief: bool = False) -> dict:
    """Wait for matching events, a task terminal event, a wave via wave_terminal, or verification_terminal."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("project.wait", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_project_brief(project_id: str, include_details: bool = False, target_sha: str | None = None,
                                 contributions: dict | None = None, compact: bool | None = None) -> dict:
    """Read the project's evidence, open gaps, and pending decisions."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("project.brief", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_oracle_apply_decomposition(project_id: str, request_id: str, task_id: str, expected_revision: int,
                                              author_attempt_id: str, oracle_id: str, content_ref: str,
                                              review_ref: str, actor_id: str, raw_message: str,
                                              run_id: str | None = None, workpacks: dict | None = None,
                                              design_brief: dict | None = None,
                                              amendment_reason: str | None = None) -> dict:
    """Freeze a reviewed analysis Oracle and append its bound workpacks atomically."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("oracle.apply_decomposition", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_verification_screenshots(project_id: str, verification_id: str | None = None) -> dict:
    """Read the local screenshot paths and audit summary for an active-run verification."""
    payload = {"scope_id": project_id}
    if verification_id is not None:
        payload["verification_id"] = verification_id
    return await delivery_command("verification.screenshots", payload)


@server.tool()
async def delivery_review_record_visual(project_id: str, request_id: str, verification_id: str,
                                        verdict: Literal["PASS", "NEEDS_POLISH"], summary: str,
                                        findings: list[str] | None = None,
                                        reviewer_id: str | None = None, ergonomics_passed: bool | None = None,
                                        aesthetics_passed: bool | None = None,
                                        reviewer_model: str | None = None, reviewer_harness: str | None = None,
                                        reviewer_effort: str | None = None) -> dict:
    """Record a PASS or NEEDS_POLISH review of the verification's persisted screenshots."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("review.record_visual", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_review_evaluate_visual(
    project_id: str, request_id: str, config_groups: list[str],
    run_id: str | None = None, verification_id: str | None = None, constraints: dict | None = None,
    ordered_option_ids: list[str] | None = None, allow_same_family: bool | None = None,
    timeout_seconds: float | None = None,
) -> dict:
    """Review persisted verification screenshots using the managed read-only visual review slot."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("review.evaluate_visual", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_candidate_freeze_local(project_id: str, request_id: str, candidate_id: str,
                                          run_id: str | None = None, verification_id: str | None = None,
                                          bundle_sha256: str | None = None, notes: str | None = None) -> dict:
    """Freeze an immutable candidate from passed local delivery evidence."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("candidate.freeze_local", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_github_capabilities(project_id: str, target_branch: str | None = None,
                                       run_id: str | None = None) -> dict:
    """Probe repository GitHub protection, merge queue availability, and supported tiers read-only."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("github.capabilities", {"scope_id": project_id, **payload})


@server.tool()
async def delivery_candidate_evaluate(project_id: str, candidate_id: str, target: str = "Release",
                                      release_target: str | None = None, current_main_sha: str | None = None,
                                      expected_binding: dict | None = None, decision_refs: list[str] | None = None,
                                      required_human_ac: list[str] | None = None,
                                      observation_ref: str | None = None) -> dict:
    """Evaluate frozen candidate integrity, verifier evidence, human acceptance, and release eligibility."""
    payload = {key: value for key, value in locals().items() if key != "project_id" and value is not None}
    return await delivery_command("candidate.evaluate", {"scope_id": project_id, **payload})


def main(argv=None):
    global _HOME_OVERRIDE
    parser = argparse.ArgumentParser(prog="delivery-mcp", description=__doc__)
    parser.add_argument(
        "--home",
        default=None,
        help="CoCo state directory (overrides COCO_HOME environment variable)",
    )
    args = parser.parse_args(argv)
    if args.home is not None and not args.home.strip():
        parser.error("--home must be a non-empty path")
    _HOME_OVERRIDE = args.home
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
