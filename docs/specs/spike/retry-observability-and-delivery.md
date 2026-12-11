# CoCo 原生重试修复上下文、零产出 fail-closed、流式可观测与交付物化（retry-observability-and-delivery 维度）

本维度基于 2026-12-05 四轮外部用户盲测报告（`croncheck` 217/298 项测试通过、4 份回执与控制台/MCP 实测通过后暴露的 2 项 P1、3 项 P2 与 2 项体验项），定义 **M8 / Beta 5（`COCO-BETA-R24`～`R27`）** 的冻结规格与验收条款。

相关基线见 [onboarding-and-usability.md](onboarding-and-usability.md)（`COCO-BETA-R12`～`R23`）与 [controller.md](controller.md)（`COCO-BETA-R1`～`R9`）。

## COCO-BETA-R24 原生 `task.retry` 冻结修复上下文与 Prompt 自动透传（关闭四轮 P1-01）

- **要求**：
  1. **重试元数据持久化与冻结上下文（`controller/core.py`、`controller/context.py`）**：
     - `task.retry` 在将任务重置为 `READY` 时持久化 `retry_from_attempt_id = attempt["attempt_id"]` 与 `retry_reason = p["reason"]`；若本次重试针对失败的本地验收回执，保留 `retry_local_verification_id`；若针对非本地验收失败，清除过期的 `retry_local_verification_id`。
     - `task_context(store, project, task, attempt)` 在 `task_brief` 中透传 `"kind": task["kind"]`；当任务存在 `retry_reason` 或 `retry_from_attempt_id` 时，在冻结上下文中注入结构化、已脱敏且受 `context_budget_bytes` 约束的 `retry_context`（首轮普通任务不注入，保持既有上下文兼容）：
       - `retry_reason`、`prior_attempt_id`、`prior_failure_class`、`prior_error`（脱敏截断）、`prior_verified_commits`、`worktree_head`（若存在绑定 Git worktree）；
       - 若关联 `FAILED` 的 `local_verification` 记录，附加 `failed_verification`：`verification_id`、`evidence_ref`、`status`、`failure_class`、`test_task_id`、`develop_task_id`、`develop_commit`、`test_commit`、`passed_count`、`failed_count`、`skipped_count`、`failed_cases`（上限 25 项）及经密钥脱敏并按剩余 `context_budget_bytes` 动态裁剪的 `failure_excerpt`。
  2. **CLI 宿主 Prompt 自动透传（`adapters/cli_harnesses.py`）**：
     - `_build_prompt(context, oracle_text)` 检测到 `context.get("retry_context")` 时，附加清晰的 `Retry Context` 段落（包含 `retry_reason`、`prior_attempt_id`、`worktree_head`/`prior_verified_commits`、失败分类/错误摘要、`failed_verification` 编号/统计/`failed_cases`/`failure_excerpt`），明确要求 Worker 检视当前绑定工作区并产出修复该失败的真实 Git 变更，不得重复前一次失败修改。
- **验收标准**：同一缺陷场景可连续 3 次执行 `FAILED → task.retry(reason=...) → 同一绑定 worktree task.dispatch → PASSED`，不改计划、不手工改源码；每次冻结上下文与 Worker Prompt 均包含精确失败回执与 `retry_reason`，全部历史失败与通过回执独立保留。
- **来源**：2026-12-05 四轮外部用户盲测反馈 P1-01 与用户推进授权；状态 `approved / complete`（代码候选 `ba1a386`，待人工 `verified`）。

## COCO-BETA-R25 代码任务零 Git 产出 fail-closed 与一致恢复入口（关闭四轮 P1-02）

- **要求**：
  1. **内置 CLI 适配器零 Git 产出拒绝冒充 `OUTPUT_READY`（`adapters/cli_harnesses.py`）**：
     - 当任务属于代码/测试交付类（`task_brief.kind in {"change", "verification"}`）且运行在 Git worktree 内，若 Worker 退出码为 0 却未产生任何有效工作区改动也未推进 `HEAD`（仅输出文字说明），适配器**严禁**回退为纯 `object` 产出并提交 `OUTPUT_READY`；须将文字内容持久化为诊断对象 `diagnostic_ref`，写入 `adapter-outcome.json`（`failure_class="RESULT_INVALID"`，说明 `no_git_output` 与 `diagnostic_ref`）并以非零码退出，使控制器确认终止并将任务置为 `BLOCKED`（`attempt.state="FAILED"`, `failure_class="RESULT_INVALID"`, `terminal_confirmed=True`）。`analysis`/`document` 与非 Git `stdio_file` 任务保持原有文字对象产出不变。
  2. **一致的 `task.retry` 判定与 `project.brief` 可执行恢复指引（`controller/core.py`、`controller/intent.py`）**：
     - `task_retry` 仅在 `attempt.get("terminal_confirmed") is not True` 时返回 `OPERATION_UNKNOWN`；对 `terminal_confirmed=True` 且 `state="SUCCEEDED"` 的 `OUTPUT_READY` 任务，若属于缺失已验证 Git 产出的绑定工作区 `change`/`verification` 任务（`worktree_base_commit` 已绑定且 `verified_git_commits` 为空），允许直接 `task.retry` 并清理过期产出引用；其他已终态成功且无需重试的情形返回语义准确的 `STATE_CONFLICT`，不再误报 `OPERATION_UNKNOWN`。
     - `project.brief.next_actions` 对可重试的 `BLOCKED` 任务或缺失 Git 产出的 `OUTPUT_READY` 代码任务，直接输出零占位符的 **`RETRY_BLOCKED_TASK`**（含真实 `task_id`、记录 `expected_revision = task["revision"]` 与诊断原因的 `deliveryctl task.retry` 命令；资源类故障则指向具体 `subagent.next_fallback`）。
- **验收标准**：`change` Worker 退出 0 但仅打印受阻文字时，任务进入 `BLOCKED`（非 `OUTPUT_READY`），`project.brief` 给出可直接执行的 `RETRY_BLOCKED_TASK`，执行 `task.retry → task.dispatch` 后恢复并产出真实 Git 提交；既有 `OUTPUT_READY` 缺失 Git 产出记录调用 `task.retry` 亦不再返回 `OPERATION_UNKNOWN`。
- **来源**：2026-12-05 四轮外部用户盲测反馈 P1-02；状态 `approved / complete`（代码候选 `ba1a386`，待人工 `verified`）。

## COCO-BETA-R26 变更契约嵌套 Schema、实时流式日志/心跳与配置来源透明化（关闭四轮 P2-01/P2-02 与体验项）

- **要求**：
  1. **`command.contract("change.propose")` 嵌套 schema 与三态完整示例（`controller/command_contracts.py`、`controller/changes.py`）**：
     - 为 `change.propose` 的 `edits` 与 `new_tasks` 展开 `item_schema`（完整声明 `edits[]` 的 `task_id`、`expected_task_revision`、`patch`（可编辑任务字段）与 `retire`（布尔值，与 `patch` 互斥）），并在 `examples` 中提供 **新增任务（`new_tasks`）、修改目标（`edits[].patch`）、退役任务（`edits[].retire: true`）** 三种可直接执行的完整示例。
     - `controller/changes.py` 对 `edits[]` 校验失败返回含精确 `field_path`（如 `/edits/0/expected_task_revision`、`/edits/0/patch`）与清晰 `recoverable_action` 的 `INPUT_INVALID`。
  2. **实时逐行流式日志、Runner 心跳与分层活动语义（`adapters/cli_harnesses.py`、`controller/runner.py`、`controller/core.py`）**：
     - `_run_codex_exec` 与 `_run_dsh_headless` 改用 `subprocess.Popen` 并发逐行流式读取 stdout/stderr 并立即 `flush()`，杜绝长时间运行期间输出全量滞留内存；`controller/runner.py` 的 `drain()` 逐行写入后立即 `flush()`。
     - `_attempt_view` 安全读取（`O_NOFOLLOW` + 常规文件校验）`heartbeat.json` 与 spool 日志，在 `subagent.status` 暴露明确区分的 `last_heartbeat_at`、`spool_bytes`（`{"stdout": int, "stderr": int}`）、`last_spool_write_at`（空文件为 `None`）、`last_activity_at`、`activity_source`（`"spool_output"` | `"heartbeat"` | `"attempt_lifecycle"`）与 `spool_buffering: "line_streamed"`。
  3. **资源配置来源透明化（`controller/core.py`、`controller/doctor.py`、`controller/resources.py`）**：
     - `daemon.health`（同时为 `daemon.start` 返回体）附加 `resources_source`、`resources_loaded` 与 `configured_groups`；`RESOURCE_GROUP_UNKNOWN` 报错 `details` 附带 `configured_groups`、`resources_source` 与指向 `--resources <path>` 的 `recoverable_action`。
- **验收标准**：仅凭 `command.contract("change.propose")` 即可一次构造并通过新增/修改/退役三类变更；运行中子进程输出实时落盘且 `subagent.status` 在 10 秒内持续刷新 `last_heartbeat_at` 与 `spool_bytes`；`daemon.start`/`daemon.health` 与 `RESOURCE_GROUP_UNKNOWN` 均明确展示实际资源配置来源。
- **来源**：2026-12-05 四轮外部用户盲测反馈 P2-01/P2-02 与体验打磨项；状态 `approved / complete`（代码候选 `ba1a386`，待人工 `verified`）。

## COCO-BETA-R27 交付卫生过滤、Markdown Oracle 正文预览与可运行交付目录物化（关闭四轮 P2-03 与体验项）

- **要求**：
  1. **交付卫生：零 `.pyc`/`__pycache__` 进入 Runner 提交（`controller/outputs.py`、`adapters/cli_harnesses.py`、`skills/`）**：
     - `adapters/cli_harnesses.py` 的 `_safe_env()` 默认注入 `PYTHONDONTWRITEBYTECODE=1`，且 `_build_prompt()` 加入简短卫生约束（不提交字节码/缓存文件、生成说明不使用本机临时绝对路径）。
     - `controller/outputs.py` 的 `commit_worktree_output`（及 `_detect_outputs`）自动忽略未跟踪的 Python/OS 缓存产物（`__pycache__/`、`*.pyc`、`*.pyo`、`.pytest_cache/`、`.DS_Store`），确保生成的 Runner 提交中 `.pyc`/`__pycache__` 数量严格为 0。
  2. **Oracle 正文 Markdown 优先预览与历史回执可追溯摘要（`controller/intent.py`）**：
     - `_resolve_oracle_preview` 对 `git_commit` patch 提取新增文档正文行（剥离 `diff --git`、`new file mode`、`index `、`--- `、`+++ `、`@@ ` 头部与行首 `+`），先全量脱敏再按预算截断，保留 `oracle_document_ref` 供 `object.get` 完整读取。
     - `project.brief` 中的 `local_verifications` 视图补充 `test_commit`、`develop_commit` 与脱敏裁剪后的 `stdout_excerpt`，使历史多轮回执的 ID、输入提交与输出摘要均可通过公开接口直接追溯。
  3. **本地完成态集成状态检查与可运行交付目录物化（`controller/local_verification.py`、`controller/core.py`、`controller/command_contracts.py`、`controller/intent.py`、`controller/console_static/{app.js,styles.css}`）**：
     - 新增受控只读物化命令 **`verification.materialize_local`**（`scope_id`、可选 `verification_id` 默认取最新 `PASSED` 本地验收、可选 `output_dir` 默认落在 `<COCO_HOME>/deliveries/<project_id>/<verification_id[:12]>`，严禁写入用户源码仓库或改写目标分支）：按已通过回执的 `test_commit` + `develop_commit` 组装干净可运行目录并校验其树摘要与 `verification.combined_tree` 严格一致。
     - `project.brief` 在存在已验收本地提交时附加 `local_delivery_summary`（含 `target_branch`、`target_branch_head`、`integrated_into_target_branch` 只读检测、`verified_commits`、`latest_passed_verification_id`、`materialized_delivery_dir`、`materialize_command`、`integration_note` 与 `recommended_integration_commands`），`markdown` 与 `coco-console`（Claude Opus 5.5 UI）清晰区分“已验收本地记录”与“主分支是否已集成”并提供可复制的物化/集成命令。
- **验收标准**：含 `__pycache__/*.pyc` 的工作区经 `runner_commit` 后提交中 `.pyc/__pycache__` 数为 0；`oracle_preview` 首屏为干净 Markdown 正文而非 diff header；`verification.materialize_local` 产出树摘要与 `combined_tree` 字节一致且不改写用户 `main`；`project.brief` 与控制台明确定位可运行交付目录及主分支集成状态。
- **来源**：2026-12-05 四轮外部用户盲测反馈 P2-03 与体验打磨项；状态 `approved / complete`（代码候选 `ba1a386`，待人工 `verified`）。

## M8 技术完成验收记录（候选 `ba1a386`）

- **提交链**：规格 `ea592e1` → 独立 Oracle `0dbc409` → 三模型并行实现 `05723f6` → 审查收敛与一致性修复 `cbbd304` / `6c2d2d1` / `2bf7a75` / `1f6b030` → 洁净室实测修复（守护进程 `materialize_local` SQLite 线程解耦 `2a747bd`、多提交重试链 `base..tip` cherry-pick 与保序去重 `b554ad8` / `f166342` / **`ba1a386`**）。
- **验证证据**：53 项 M8 独立契约测试（29 项 R24/R25 + 24 项 R26/R27，含实机 `controller.daemon` 线程安全与 DAG 集成测试及 Node 实测 `app.js`）；基线全量回归 `1f6b030`（不设 `PYTHONPATH`）**`944 passed, 13 skipped, 52 subtests passed in 893.41s`**，最终候选 **`ba1a386`** 定向回归（M8/M7/M6，79 项）**`79 passed in 154.63s`**（0 失败、0 警告）及独立非可编辑 wheel 洁净室全链路自检 **`BETA5_CLEANROOM_SELFTEST_PASSED`**。
- **双向异家独立审查**：Gemini 4 只读 `research` 审 Codex Track A1/A2（1 P0 / 5 P1 / 5 P2 / 5 P3 全部收敛）；Codex `gpt-6-astra (medium, read-only)` 审 Gemini/Claude Track B/C 及全部收敛提交（`1f6b030`、`2a747bd`、**`ba1a386`** 均为 **`PASS`** 0 P0–P3）。
