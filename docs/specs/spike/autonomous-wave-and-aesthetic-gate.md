---
summary: 定义 CoCo M13（Beta 10，COCO-BETA-R44～R47）冻结规格：单调用复合波次推进 wave.advance、多模块故障归因与阶梯升档/本地完成态微调重开、verification.local 可选 ui_probe 门禁、基线正文透传与只读 analysis 契约注入及精简技能对齐。
read_when:
  - 设计、实现、复核或验收 M13（Beta 10）复合波次推进、故障归因与零盲区只读 Oracle 改造
  - 核对 wave.advance、suspect_develop_task_ids、task.retry escalate_effort/reopen_completed_local、verification.local ui_probe、baseline_content 注入或 read-only analysis 契约
---

# 复合波次推进、故障归因与零盲区 Oracle（autonomous-wave-and-aesthetic-gate 维度）

本维度基于 2026-12-08 Beta 9 A/B #3（`Reconcile Lite`）实测归因（CoCo 并行 Worker 本身仅消耗 `2.08M` Token / `472K` 加权算力即产出 58 项全绿测试，较 `managit` 子代理低 **62%**，但外层编排因 3 项通用缺陷额外消耗 `20M` Token 与 28 分钟：① `baseline` 需求正文未注入 Worker 提示词且 `kind=="analysis"` 以 `workspace-write` 运行缺 `coco-workpacks` 契约，导致 `t-oracle` 重跑 3 次；② `task.batch_dispatch` + `project.wait` + `verification.local` 需多轮外层工具往返并受 60s PTY 截断触发 44 次外层重入；③ 视觉复核发现小问题时 `DONE (local)` 任务无法原地 `task.retry`），定义 **M13 / Beta 10（`COCO-BETA-R44`～`R47`）** 冻结规格。所有改造严格保持 **100% 领域与技术栈无关**（适用于纯本地数据/金融应用、Python CLI/库、静态 Web 应用与服务端多模块项目）。

## COCO-BETA-R44 单调用复合波次推进（`wave.advance`）

- **要求（`controller/core.py`、`controller/daemon.py`、`controller/intent.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
  1. **契约与权限**：新增项目级写命令 `wave.advance`（及 MCP 封装 `delivery_wave_advance`），仅限非委托 Leader/operator。必填：`scope_id`、`request_id`、`config_groups`；可选：`run_id`、`task_ids`、`base_commit`、`max_tasks`、`constraints`、`max_attempts_per_candidate`、`max_total_attempts`、`timeout_seconds`（数字 `0..1800`，默认 `900`）、`auto_verify`（布尔，默认 `true`）、`test_runner`（`"auto"|"pytest"|"node_test"`）、`python_executable`、`node_executable`、`ui_probe`（对象，透传至 `verification.local`）、`compact`（布尔，默认 `true`）。
  2. **复合执行语义**：
     - **阶段 A（按需批量派发）**：若存在符合条件的 `READY` 任务（或显式传入 `task_ids`），以确定性子 `request_id`（`f"{request_id}:batch"`）执行 `task.batch_dispatch` 并记录 `dispatch` 结果；若未传 `task_ids` 且无 `READY` 任务但存在在飞尝试，跳过派发（`dispatch={"dispatched": [], "skipped": [], "dispatched_count": 0, "latest_cursor": <current>}`）直接进入等待；若既无就绪任务又无在飞尝试，`dispatch` 为空且直接进入后续校验。
     - **阶段 B（单次波次终态阻塞）**：基于阶段 A 前/后的 `after_cursor` 调用 `project.wait(wait_for="wave_terminal", timeout_seconds=timeout_seconds)`，在 daemon 异步事件循环内单次阻塞至全波次终态（`idle=true`）、紧急干预事件或超时。
     - **阶段 C（可选自动组合验证）**：当 `auto_verify=true`、`wait["idle"] is True` 且 `not wait["timed_out"]` 时，检查当前 `project.brief` 的 `next_actions`：若存在就绪 `VERIFY_LOCAL` 动作，以确定性子 `request_id`（`f"{request_id}:verify"`）自动执行 `verification.local`（合并透传可选 `test_runner`/`python_executable`/`node_executable`/`ui_probe` 覆盖项），记录 `verification` 结果；若无就绪 `VERIFY_LOCAL`（如仅有 `t-oracle` 分析任务完成），`verification` 为 `null`。
     - **阶段 D（紧凑终态回报）**：返回 `{"scope_id", "dispatch", "wait", "verification", "brief"}`（`brief` 默认按 `compact=true` 生成），并在 `(caller.identity, request_id)` 上保持严格幂等与 daemon 并发去重 / `asyncio.shield` 保护（不同 payload 同 `request_id` 报 `STATE_CONFLICT`）。
  3. **向后兼容**：严格保持 M11/M12 的 `project.wait`（含 `optional_fields` 精确集合与 `WAIT_FOR_TASKS` 默认 `timeout_seconds=600`）与 `task.batch_dispatch` 行为不变。
- **验收标准**：单次 `wave.advance` 在真实 `LocalDelivery` daemon 上可一次完成多路任务批量派发、错峰波次终态等待、自动多 Develop `verification.local` 通过结单并返回紧凑 `brief`；重复调用同 `request_id` 幂等返回一致结果；既有 `project.wait` / `task.batch_dispatch` 契约零回归。
- **来源**：2026-12-08 A/B #3 外层 44 次 `wait` 与多轮命令往返归因；状态 `approved / complete`（候选 `05e7e4a`，11 项 M13 契约 + 9 项加固回归 + 全量 `1089 passed, 13 skipped, 52 subtests passed` 0 失败，双向异家只读复核 `PASS`）。

## COCO-BETA-R45 多模块故障归因、阶梯推理升档与本地完成态微调重开

- **要求（`controller/local_verification.py`、`controller/core.py`、`controller/intent.py`、`controller/command_contracts.py`）**：
  1. **确定性模块故障归因（`suspect_develop_task_ids`）**：当 `verification.local` 返回 `status=="FAILED"` 时，确定性扫描 `stdout`、`stderr`、`failed_cases` 以及可选 `ui_probe_result` 中的仓库相对路径，与各参与 Develop 任务的 `owned_paths` 匹配（`failure_class=="VERIFICATION_UI_PROBE_FAILED"` 时优先匹配拥有 `ui_probe.html` 所在目录的 Develop 任务），在验证回执中持久化有序去重的 `"suspect_develop_task_ids": [...]`（无法明确归因时为 `[]`）。`project.brief` 在 `verified_evidence.local_verifications` 中透传该字段，且当 `suspect_develop_task_ids` 非空时，`RETRY_FAILED_VERIFICATION` 仅优先针对疑似故障模块发出重试建议（不误报无辜已绿模块）。
  2. **阶梯推理升档（`task.retry` `escalate_effort: true`）**：`task.retry` 新增可选布尔字段 `escalate_effort`（默认 `false`）与 `reopen_completed_local`（默认 `false`）。当 `escalate_effort=true` 时，自动按 `("low", "medium", "high", "xhigh", "ultra")` 阶梯将该任务的 `resource_policy.constraints.effort` 上调一档（基线取当前任务约束或上次尝试 `requested_effort`，无则升至 `"high"`，封顶 `"ultra"`），并在任务 `retry_context` 与事件中记录 `escalated_from` / `escalated_to`。
  3. **本地完成态微调重开（`task.retry` `reopen_completed_local: true`）**：当 `reopen_completed_local=true` 且目标任务满足 `role=="develop"`、`kind=="change"`、`deliver_to=="local"`、`state=="DONE"`、`completion_tier=="local"` 且无在飞尝试、无 `pending_change_id`/`policy_revalidation` 时，允许原地将该任务重开回 `READY`（保留原 `oracle_ref`、`workspace` 与 `worktree_base_commit`，清空 `verified_output_ref`/`delivery_outcome`/`completion_tier`/`completion_review_ref`，记录 `retry_reason` 与 `reopen_completed_local=true` 至 `retry_context` 供同工作区直接修复并复验），无需经历 `change.propose` + 退场旧任务 + `oracle.bind` 的多步流程；对非 `DONE(local)` 或非 `develop/change` 任务传入 `reopen_completed_local=true` 须安全拒绝（`STATE_CONFLICT`）。
- **验收标准**：多 Develop 组合验证仅 `dev-server` 抛错时，`suspect_develop_task_ids == ["dev-server"]` 且简报仅推荐重试 `dev-server`；`task.retry(..., escalate_effort=True)` 将 `medium` 升档为 `high` 并由 `resources.candidates` 生效；`DONE (local)` 的 Develop 任务经 `task.retry(..., reopen_completed_local=True, reason=...)` 原地重开保留 `oracle_ref` 与工作区，提交微调后复验 `PASSED` 且 `candidate.freeze_local` 正常冻结新树。
- **来源**：2026-12-08 A/B #3 截图微调需退场旧任务重绑 Oracle 的实测摩擦归因；状态 `approved / complete`（候选 `05e7e4a`）。

## COCO-BETA-R46 `verification.local` 可选 `ui_probe` 门禁、基线正文注入与只读 `analysis` 契约保护

- **要求（`controller/local_verification.py`、`controller/context.py`、`adapters/cli_harnesses.py`、`controller/command_contracts.py`）**：
  1. **可选 `ui_probe` 门禁（零非 UI 开销）**：`verification.local` 新增可选对象字段 `ui_probe`（必填 `html` 仓库相对 POSIX 路径，禁止绝对路径/`..`/NUL；可选 `inline_assets` 布尔默认 `true`、`viewports` 字符串数组默认 `["1440x900","390x844"]`、`audit` 布尔默认 `true`、`eval_js` 字符串）。未传 `ui_probe` 时零额外开销；传入且单测通过后，在隔离合并目录中对 `html` 调用 `controller.ui_probe.run_ui_probe(...)`，持久化脱敏/结构化的 `ui_probe_result` 至验证回执。若探针失败（`not ok`）或启用 `audit` 时 `not audit_passed`，则验证结果为 `FAILED`（`failure_class="VERIFICATION_UI_PROBE_FAILED"`），不关闭任务以便直接 `task.retry` 修复。
  2. **已确认基线正文注入（消除 Worker 需求盲区）**：`controller/context.py` 的 `task_context` 在组装任务上下文时，从 `store.object_get(scope, baseline_ref)` 解析当前基线对象并写入脱敏、有界（上限 16 KiB）的 `inputs["baseline_content"]`；`adapters/cli_harnesses.py` 的 `_build_prompt` 在 `Reviewed Oracle` 之前渲染 `Confirmed Baseline Requirements:` 段，使 `t-oracle` 及全部叶任务首轮即可直接读取已确认需求正文，不再仅见不可读的 SHA-256 `baseline_ref`。
  3. **只读 `analysis` 沙箱强制与 `coco-workpacks` 契约自动注入**：
     - `adapters/cli_harnesses.py` 对 `kind=="analysis"` 且 `owned_paths==[]` 的 `codex_exec` 任务自动强制使用 `--sandbox read-only`（而非 `workspace-write`），严防分析类任务污染主工作区文件。
     - `_build_prompt` 针对 `kind=="analysis"` 且无 `owned_paths` 的任务替换写工作区提示为只读分析规范（禁止写盘、直接以 Markdown/文本输出完整结论）；当 `(role, kind)==("test", "analysis")` 时，自动追加简洁的 `coco-workpacks` v1 JSON 块契约（字段、路径不相交、1 Test + 1..4 自适应 Develop 与分层 `resource_policy.constraints.effort`）及通用 UI 视觉层级提示（若基线含 Web UI，明确首屏/空态结构、配色令牌与双视口响应式契约），让 `t-oracle` 首轮一次产出合规蓝图。
- **验收标准**：`verification.local` 携带 `ui_probe` 在干净页面 `PASSED` 并持久化 `ui_probe_result`，在 `0x0` 按钮或溢出页面 `FAILED`（`VERIFICATION_UI_PROBE_FAILED`）且归因到 UI Develop 任务；未传 `ui_probe` 的 Python/Node 非 UI 项目行为零变化；`task.context` 与 `_build_prompt` 均包含已确认基线正文（且敏感字段脱敏）；`kind=="analysis", owned_paths==[]` 的 `codex_exec` 调用参数严格含 `--sandbox read-only`，且 `(test, analysis)` 提示词自动含 `coco-workpacks` v1 契约。
- **来源**：2026-12-08 A/B #3 首轮 `t-oracle` 无需求正文、二轮写脏主仓且缺 schema 重跑 3 次的根因归因；状态 `approved / complete`（候选 `05e7e4a`）。

## COCO-BETA-R47 通用精简技能手册、MCP 门面与 Beta 10 试用包对齐

- **要求（`skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md`、`README.md`、`mcp_facade.py`）**：
  1. 在 `mcp_facade.py` 暴露 `delivery_wave_advance`，并在 `skills/SKILL.md`、`skills/roles/leader.md`、`README.md` 中更新通用极简 **2 波次交付主路径**：`t-oracle`（自动注入基线正文 + 只读沙箱 + `coco-workpacks` 契约，首轮即成）→ `oracle.apply_decomposition` → 单调用 `wave.advance(..., auto_verify=true, ui_probe=...)` → `candidate.freeze_local` → `daemon.stop`；小修使用 `task.retry(reopen_completed_local=true)` 或故障归因后的 `task.retry(escalate_effort=true)`。明确指导外层 Leader 勿在波次等待期间反复读取 `spool/*/stdout.log`、编写重复外部 QA 脚本或逐个 `git show` 审查已由门禁验证的模块，保持外层上下文紧凑。
  2. 严格保留 M6/M7/M10/M11/M12 全部既有技能与契约锚点，且全程 100% 领域与技术栈无关。
- **验收标准**：`managit check --root .` 0 错误；全量回归（含 M6/M7/M10/M11/M12 全部既有契约测试）0 失败；M13 技能覆盖新增 `wave.advance`、`suspect_develop_task_ids`、`escalate_effort`、`reopen_completed_local` 与 `ui_probe` 门禁。
- **来源**：2026-12-08 用户第 2/2 轮优化循环授权；状态 `approved / complete`（候选 `05e7e4a`，`managit check` 0 错误，`ANTI-OVERFITTING AUDIT: PASS`）。
