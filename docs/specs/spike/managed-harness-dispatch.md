# Spike Spec：受限参数化的外部 Harness 受管代派发接口（Issue #5）

- **状态**：`in_progress`（已冻结验收条款，待独立 Test 红测与实现）
- **需求追踪**：`COCO-BETA-R87`、`COCO-BETA-R88`（GitHub Issue #5）
- **目标**：将 Leader 自行拼装外部 Harness CLI 命令的路径收敛为 CoCo 控制面受管接口，用受限白名单参数统一代派发外部只读/受限工作流（跨模型复核、独立视觉复核、只读分析），纳入统一资源池并发/租约控流与 Runner spool 可观测性，并收紧 `task.dispatch` CLI `invocation` 白名单，杜绝参数注入与命令幻觉。

---

## COCO-BETA-R87：受管代派发与状态查询接口（`harness.dispatch` / `harness.status`）

1. **命令注册与双端对等（CLI + MCP + 契约表）**：
   - 新增项目级命令 `harness.dispatch`（写操作，角色限于 `operator` / `leader`，`scope_kind="project"`，`reject_unknown=True`）与 `harness.status`（读操作，角色限于 `operator` / `leader`，`scope_kind="project"`，`reject_unknown=True`）。
   - 同步在 `controller/command_contracts.py` 注册完整 `COMMAND_CONTRACTS`（含 `category="execution"`、`summary`、`example_payload`、`domain_validated=True`）及 `_OBJECT_KEYS` / `_RESULT_KEYS`。
   - 同步在 `mcp_facade.py` 暴露 `delivery_harness_dispatch` 与 `delivery_harness_status`；在 `cli/main.py` 与 `mcp_facade.py` 中对 `harness.dispatch` 的 `callback` 支持 `resolve_wakeup_callback` 自动会话解析（MCP 中经 `asyncio.to_thread` 执行，不阻塞事件循环）。

2. **严格白名单入参校验与注入拒绝**：
   - `harness.dispatch` 必填字段：`scope_id`、`request_id`、`purpose`（枚举 `"cross_review" | "visual_review" | "analysis"`）、`config_groups`（非空字符串列表）、`prompt`（非空字符串，UTF-8 编码 `<= 131072` 字节）。
   - `harness.dispatch` 可选字段：`run_id`、`role`（枚举 `"review" | "visual_review" | "test" | "develop"`；缺省时 `visual_review` 优先选用资源池中已配置的 `"visual_review"`，否则回退 `"review"`；`cross_review`/`analysis` 优先 `"review"`，否则回退 `"test"`）、`sandbox_mode`（固定 `"read_only"`，默认 `"read_only"`；与任务和独立 worktree 解耦的辅助派发严格只读，写入型任务须经 `task.dispatch` 绑定任务与 `owned_paths`/worktree）、`constraints`（仅允许 `harness`/`model`/`effort` 三个键，字符串或字符串列表，严禁任何值以 `"-"` 开头或含控制字符）、`ordered_option_ids`、`input_refs`（最多 16 个已存在于当前项目 store 的 64 位小写 hex `object_ref`）、`verification_id`、`attachment_relpaths`（最多 16 个相对 POSIX 路径，严禁 `..`/绝对路径/符号链接，经逐段 `O_NOFOLLOW` 校验为常规文件且严格位于项目 `artifacts/ui-probe/` 或已注册 `workspace` 根目录内；Runner 启动子进程前须通过已验文件描述符将附件复制到私有 `0700` spool 快照目录，令外部 Harness 仅消费不可变快照，杜绝消费前符号链接替换 TOCTOU）、`cwd_relpath`（默认 `"."`，相对 `workspace` 的常规目录，严禁 `..` 或符号链接逃逸）、`timeout_seconds`（数值 `10..3600`，默认 `300`）、`wait`（布尔值，默认 `True`）、`callback`（经 `wakeup_harnesses.validate_wakeup` 校验）、`notify_on`（`"wave_terminal" | "any_terminal" | "failed_only" | "none"`，默认 `"wave_terminal"`）。
   - **硬拒规则**：
     - 传入任意原始 CLI/环境字段（如 `argv`、`flags`、`raw_command`、`binary`、`env` 或任何未声明键）必须以 `INPUT_INVALID` 拒绝；
     - 无论 `purpose` 为 `cross_review`、`visual_review` 或 `analysis`，传入 `sandbox_mode="workspace_write"` 或任何非 `"read_only"` 值必须以 `INPUT_INVALID` 拒绝；
     - `constraints` 中任何以 `"-"` 开头的值必须以 `INPUT_INVALID` 拒绝。

3. **统一资源池选型、并发控流（Auxiliary Attempt）与 Runner Spool 执行**：
   - 通过 `resources.candidates` 按 `role`、`config_groups`、`constraints`、`ordered_option_ids` 选出可用且已配置托管适配器（`codex_exec`、`codex_app_server`、`agy_exec`、`dsh_headless`）的候选；无可用候选时返回 `RESOURCE_UNAVAILABLE`（`visual_review` 角色未配置时返回 `RESOURCE_ROLE_UNCONFIGURED` 或 `RESOURCE_UNAVAILABLE` 并附可恢复提示）。
   - 预留真实 `attempt` 记录并标记 `auxiliary=True`、`dispatch_id=<dispatch_id>`、`task_id=None`（不创建或修改计划任务 DAG）：
     - `resource_ops` / `capacity_by_group` / `core._eligibility` 必须将所有开放状态的 `auxiliary=True` attempt 计入对应 `config_group` 的 `maxConcurrent` 与 `hostReserve` 配额（写满上限时后续派发/任务预留受控排队或拒绝）；
     - `project.brief["tasks"]`、`wave.start`、`verification.local`、`candidate.freeze_local` 均忽略 `auxiliary=True` 的 attempt，不污染任务状态机。
   - 通过真实 `Runner` spool（`heartbeat.json`、`progress.json`、`adapter-outcome.json`）在脱敏环境中执行（剔除 `COCO_TOKEN`、`ANTIGRAVITY_CSRF_TOKEN` 及未白名单的 `*_API_KEY`，并对 `request_secrets` 脱敏）；在无额外显式授权时严禁绕过 `Runner` 直接 `subprocess.Popen` 裸跑。
   - 持久化 `"harness_dispatch"` 记录（并把 `"harness_dispatch"` 加入 `controller/stages.py:_HISTORICAL_KINDS`，不加入 `recovery.py:_PORTABLE_KINDS`），并在终态将脱敏文本输出写入内容寻址 `"evidence"` 对象作为 `output_ref`。该对象仅使用可移植键（如 `dispatch_id`、`purpose`、`status`、`selected_model`、`selected_harness`、`selected_effort`、`output_text`），**严禁**包含 `recovery.py:_UNPORTABLE` 键（如 `stdout`/`stderr`/`argv`/`env`/`cwd`/`workspace`/`transcript`/`logs`）及以 `/`/`~/`/`file:`/Windows 盘符开头的本机路径或密钥。
   - `wait=True` 时 `daemon.py` 阻塞等待至经确认的终态（`SUCCEEDED` / `FAILED` / `CANCELLED`）或超时与 Runner `SIGTERM`/`SIGKILL` 回收对账宽限期届满；若宽限期届满时进程终止尚未确认，严禁伪造终态，而是返回当前真实 `harness.status` 视图（如 `RUNNING`）供调用方继续轮询 `harness.status` 至终态确认；`wait=False` 立即返回 `RUNNING`/`QUEUED` 视图（含 `dispatch_id`、`attempt_id`、`selected_option`），终态时按 `notify_on` 触发 `callback` 并落盘 `wakeup_receipt`。
   - `harness.status(scope_id, dispatch_id)` 返回 `dispatch_id`、`status`、`purpose`、`sandbox_mode`、`attempt_id`、`selected_option`（`option_id`、`config_group`、`model`、`effort`、`harness`）、运行期 `live_progress`、终态 `output_ref`、`output_excerpt`（`<= 1200` 字符脱敏摘要）、`error` 与 `wakeup_receipt`。

---

## COCO-BETA-R88：Adapter 安全参数合成与 `task.dispatch` `invocation` 白名单收紧

1. **Adapter 层统一安全参数合成（`adapters/cli_harnesses.py`）**：
   - 在 `adapters/cli_harnesses.py` 提供统一的只读辅助执行 / 参数合成路径（如 `build_managed_invocation_args(...)` 与辅助上下文支持），禁止调用方自行拼装 CLI flag 字符串：
     - 所有 `model` / `effort` / 参数值若以 `"-"` 开头或含 NUL/换行，必须直接失败拒绝（防 CLI flag 注入）；
     - 针对只读附件（如 PNG 截图或只读文档），按各 Harness 原生受控只读接口合成参数：`codex_exec` 使用 `--skip-git-repo-check` 与 `-i <attachment_path>`（只读沙箱 `-s read-only`，确保在非 Git 的隔离截图目录如 `spool/<attempt_id>/attachments` 下正常执行），`agy_exec` 使用 `--mode plan --sandbox --add-dir <attachment_parent_dir>`，`dsh_headless` 使用 `--permission-mode read-only --approval-policy never --add-dir <attachment_parent_dir>`；
     - 辅助派发的 `prompt` 内自动注入只读 `input_refs` 内容与校验后的附件相对路径说明，且在 `read_only` 模式下严禁以 `workspace-write` / `danger-full-access` / `--dangerously-skip-permissions` 启动子进程。
2. **`task.dispatch` `invocation` 白名单收紧与既有冻结契约兼容**：
   - 在 `controller/intent.py`（`prepare_dispatch`）收紧 `task.dispatch` 传入的 `invocation` 校验：
     - 当 `invocation.mode == "cli"` 时，仅允许白名单键（`mode`、`adapter`、`harness_family`、`allow_nested_subagents`、`binary`；对 `leader` 及受托调用方，`binary` 严格限于默认/已解析受管可执行文件，而对本地非受托 `operator` 或显式 `policy.allow_raw_cli_invocation is True`，允许指定存在的绝对可执行 `binary` 路径以兼容已冻结 M8/M11 本地测试契约；同边界兼容已冻结 M3 契约，仅当调用方为 `operator` 且 `adapter == "stdio_file"`、`harness_family == "stdio"` 时允许 `command` 键，其余调用方与适配器一律拒绝未知键）；
     - 若 `invocation` 包含原始 `argv` 或未指定已知受管 `adapter`（不在 `cli_harnesses.ADAPTERS`），除非项目策略显式配置 `policy.allow_raw_cli_invocation is True`，否则必须以 `LAUNCH_PLAN_INVALID` 拒绝。
   - **冻结不变量保护**：
     - 严禁增删 `COMMAND_CONTRACTS["task.dispatch"]` 与 `COMMAND_CONTRACTS["project.wait"]` 的顶层 `required_fields` / `optional_fields` 集合；
     - 保留底层 `subagent.reserve` 对原始 `invocation.argv` 的支持，确保 `test_generic_cli_wrapper_contract.py` 与 `test_dsh_terminal_resource_integration.py` 等既有测试 100% 兼容。
