---
summary: 定义 CoCo M12（Beta 9，COCO-BETA-R39～R43）冻结规格：N 路并行多 Develop 组合验证、批量派发与波次终态等待、高智力子代理任务拆解与分层推理路由、精简 CLI 输出与多视口美学探针及交付技能对齐。
read_when:
  - 设计、实现、复核或验收 M12（Beta 9）并行任务拆解与组合验证改造
  - 核对 verification.local 多 Develop、task.batch_dispatch、wave_terminal、candidate.freeze_local、oracle.apply_decomposition、coco-architect 或 coco-ui-probe --audit 契约
---

# 并行任务拆解与多模块组合验证（parallel-decomposition-and-composition 维度）

本维度基于 2026-12-07 Beta 8 A/B #2 实测归因（单体串行 `t-dev` 占关键路径 71%、外层 60s PTY 轮询与冗长 JSON 放大外层 Token、本地模式 `candidate.freeze` 要求数字 GitHub ID），定义 **M12 / Beta 9（`COCO-BETA-R39`～`R43`）** 冻结规格。目标在不削弱独立 Oracle、隔离测试与零泄露安全边界的前提下，将 `t-oracle` 冻结契约后的 `t-test` 与多路 `t-dev-*` 彻底并行化，并通过高智力子代理拆解与分层推理路由显著提升性价比与 UI 交付品质。

## COCO-BETA-R39 N 路并行多 Develop 组合验证与选择性重试

- **要求（`controller/local_verification.py`、`controller/command_contracts.py`、`controller/core.py`、`controller/intent.py`、`mcp_facade.py`）**：
  1. **多 Develop 契约兼容**：`verification.local` 保留 `develop_task_id` 于 `required_fields`（向后兼容既定 M2 契约），新增可选 `develop_task_ids`（1..16 个去重非空修剪任务 ID 字符串数组）与 `expected_develop_commits`（`task_id -> full_sha` 映射）。`validate_command_payload` 在提供 `develop_task_ids` 时视 `develop_task_id` 已满足；同时提供 `develop_task_id` 与 `develop_task_ids`（或同时提供 `expected_develop_commit` 与 `expected_develop_commits`）或 `expected_develop_commits` 含未知 key 均报 `INPUT_INVALID`。
  2. **组合前置校验与顺序合并**：全部目标 Develop 须满足 `role=="develop"`、`kind=="change"`、`state in {"OUTPUT_READY","DONE"}`（`DONE` 须 `completion_tier=="local"`，且至少 1 项处于 `OUTPUT_READY`，幂等命中除外）、无 `pending_change_id`/`policy_revalidation`、共享同一 `baseline_ref`/`effective_specs_digest`/Git `base_commit` 与同一已审阅冻结 `oracle_id`（且全部在 `oracle.task_ids` 内）；`[test, *develops]` 的 `owned_paths` 须两两不相交（否则 `WRITE_SCOPE_CONFLICT`）。`_combine_tree` 按 `[test_commit, *develop_commits]` 顺序合并（冲突报 `COMBINATION_CONFLICT`）。
  3. **回执、结单、选择性重试与集成摘要**：回执记录数组字段 `develop_task_ids`、`develop_attempt_ids`、`develop_output_refs`、`develop_commits`，并保留兼容标量 `develop_task_id=develop_task_ids[0]`、`develop_attempt_id=develop_attempt_ids[0]`、`develop_output_ref=develop_output_refs[0]`、`develop_commit=develop_commits[-1]`。`PASSED` 时原子关闭 `test`（若 `OUTPUT_READY`）与全部本地 `OUTPUT_READY` Develop 至 `DONE`（`completed_local`）。`FAILED` 时 `core.task_retry` 与 `intent._matching_verifications` 按对齐索引匹配任意参与 Develop 以便单模块定向重试。`verification.materialize_local` 与 `_build_local_delivery_summary` 覆盖全部 `develop_commits` 并生成完整 `recommended_integration_commands`。`project.brief` 对同 Oracle 下 `>=2` 个活跃 Develop 全部就绪时发出携带 `develop_task_ids` 与 `expected_develop_commits` 的 `VERIFY_LOCAL`。
- **验收标准**：3 路不相交 Node ESM Develop 模块与独立 `t-test` 一次 `verification.local` 合并通过并全员 `DONE`；重叠 `owned_paths` 报 `WRITE_SCOPE_CONFLICT`；单模块失败仅重试该模块可携 `retry_context` 恢复并复验全绿；`materialize_local` 与 `recommended_integration_commands` 覆盖全部 3 个提交；既有单 `develop_task_id` 用法 100% 兼容。
- **来源**：2026-12-07 A/B #2 串行单体瓶颈归因；状态 `approved / complete`（候选 `05d5eb5`）。

## COCO-BETA-R40 批量并行派发、波次终态阻塞与本地候选冻结

- **要求（`controller/intent.py`、`controller/daemon.py`、`controller/core.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
  1. **`task.batch_dispatch`**：项目级写命令（必填 `scope_id`、`request_id`、`config_groups`；可选 `run_id`、`task_ids`、`base_commit`、`max_tasks`、`constraints`、`max_attempts_per_candidate`、`max_total_attempts`）。未传 `task_ids` 时按 `_ready_task_sort_key` 自动筛选全部就绪合格任务，受 `max_tasks` 与资源组 `available_for_admission` 上限约束；需 Git worktree 的任务自动生成不冲突分支名（`coco/<task_id>` 或 `-r<rev>`）并对齐共享 `base_commit`（显式值 → 绑定冻结 Oracle Test 基线 → 目标分支 `HEAD`），以确定性幂等子 `request_id`（`f"{request_id}:{task_id}"`）并行派发并返回 `dispatched`/`skipped`/`dispatched_count`/`latest_cursor`。当 `len(eligible_ready) >= 2` 且组容量 `>= 2` 时，`project.brief` 优先发出 `BATCH_DISPATCH_TASKS`。
  2. **`project.wait(wait_for="wave_terminal")`**：扩展 `wait_for` 枚举为 `{"any","task_terminal","wave_terminal"}`（不新增 `optional_fields` 键以保持 M3 R8 契约精确集合兼容）。在 `wave_terminal` 下过滤终态事件，且持续阻塞至 scope 内无任何在飞尝试（`idle=True`）或出现需紧急干预事件（`attempt.suspect`/`subagent.waiting`/`subagent.report_start_failure`），一次返回全波次终态事件与可选内联 `brief`。存在 `>=2` 项在飞任务时 `project.brief` 的 `WAIT_FOR_TASKS` 自动输出 `wait_for="wave_terminal"`。
  3. **`candidate.freeze_local`**：项目级写命令（必填 `scope_id`、`request_id`、`candidate_id`；可选 `run_id`、`verification_id`、`bundle_sha256`、`notes`），仅限非委托 Leader/operator。校验 `candidate_id` 非空修剪、`bundle_sha256`（若提供）为 64 位十六进制、存在对应或最新 `PASSED` 本地验证回执且全部活跃任务均 `DONE`（`completion_tier=="local"`，否则 `CANDIDATE_PHASE_INCOMPLETE`），持久化不可变 `local_candidate` 记录并发出 `candidate.frozen_local` 事件；`project.brief` 暴露 `local_candidates` 并在尚未冻结时发出 `FREEZE_LOCAL_CANDIDATE`。
- **验收标准**：`task.batch_dispatch` 单次并行拉起多路就绪任务；4 路并行任务错峰结束时 `wave_terminal` 仅在全部结束时单次唤醒并带回全量终态事件与 `brief`；`candidate.freeze_local` 在本地项目零 GitHub ID 依赖下冻结不可变候选，未完成任务时拒绝（`CANDIDATE_PHASE_INCOMPLETE`）。
- **来源**：2026-12-07 A/B #2 外层轮询与本地 `candidate.freeze` 摩擦归因；状态 `approved / complete`（候选 `05d5eb5`）。

## COCO-BETA-R41 高智力子代理任务拆解（`oracle.apply_decomposition` + `coco-architect`）与分层推理路由

- **要求（`controller/architect.py`、`pyproject.toml`、`controller/core.py`、`controller/intent.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
  1. **`coco-workpacks` v1 契约与 `coco-architect` CLI**：新增 `controller/architect.py` 并在 `pyproject.toml` 注册 `coco-architect = "controller.architect:main"`。提供 `extract_and_validate_workpacks(text)` 解析纯 JSON 或 Markdown 中 ```` ```coco-workpacks ... ``` ```` 代码块，严格校验：`intent_decisions`（非空合法数组）、`acceptance_checks`（非空非空白字符串数组）、`tasks`（2..8 项，含恰好 1 项 `role=="test", kind=="verification", deliver_to=="local"` 与 1..7 项 `role=="develop", kind=="change", deliver_to=="local"`，路径相对无 `..` 且两两不相交，支持可选 `resource_policy.constraints.effort` 分层路由）。CLI 支持 `coco-architect validate --file <path>` 确定性离线校验，以及 `coco-architect decompose --brief <file_or_text> --workspace <dir> [--model gpt-6.2-sol] [--effort ultra] [--leaf-effort high] --out <blueprint.json>` 调用独立只读高智力 `codex exec --disable multi_agent --sandbox read-only` 子代理产出含模块导出契约、安全与数据边界、UI 美学设计系统与 `coco-workpacks` 的蓝图（不合法报 `ARCHITECT_OUTPUT_INVALID`）。
  2. **`oracle.apply_decomposition`**：项目级原子写命令（必填 `scope_id`、`request_id`、`task_id`、`expected_revision`、`author_attempt_id`、`oracle_id`、`content_ref`、`review_ref`、`actor_id`、`raw_message`；可选 `run_id`、`workpacks`），仅限非委托 Leader/operator。校验 `task_id` 为 `OUTPUT_READY` 的 `role=="test", kind=="analysis"` 任务且 `content_ref` 归属其 `author_attempt_id`；解析并校验 `workpacks`（路径彼此且与现有活跃任务不相交）；单事务内完成：① 注册冻结 `oracle_id`（附 `intent_decisions`/`acceptance_checks` 与 `review_ref`）；② 结单 `task_id` 为 `DONE`（`completed_local`）；③ 记录 `change_plan` 决定并向计划追加全部 `workpacks["tasks"]` 为 `READY`，同时将 `t-test` 与全部 `t-dev-*` 预绑定至 `oracle_id`。
  3. **`oracle.bind` 扩展**：`oracle_bind_target_current` 与 `oracle.bind` 同步支持预执行态（`PLANNED`/`READY`）的 `role=="test", kind=="verification"` 任务与 `role=="develop", kind=="change"` 任务。
- **验收标准**：`t-oracle`（`analysis`）产出含 `coco-workpacks` 的契约后，一次 `oracle.apply_decomposition` 原子冻结 Oracle、结单 `t-oracle` 并解锁 `t-test` + 3 路 `t-dev-*`（全部携带冻结 Oracle、意图锁与分层 `resource_policy`）；非法/重叠路径拆解 fail-closed 报 `INPUT_INVALID` / `WRITE_SCOPE_CONFLICT`；`coco-architect validate` 离线通过正例、拦截反例。
- **来源**：2026-12-07 用户要求激发 Leader 任务分解潜能及引入更高智力子代理拆解；状态 `approved / complete`（候选 `05d5eb5`）。

## COCO-BETA-R42 精简 CLI 输出与多视口美学探针 `coco-ui-probe --viewports --audit`

- **要求（`cli/main.py`、`controller/command_contracts.py`、`controller/core.py`、`controller/intent.py`、`controller/ui_probe.py`）**：
  1. **精简上下文输出**：`deliveryctl` 新增 `--compact` 标志，输出单行紧凑 JSON（`separators=(",",":")`），并在执行 `project.brief` 未显式指定 `compact` 时自动注入 `"compact": true`。`command.list` 支持可选布尔 `"names_only"`（为 `true` 时仅返回 `{"commands": ["..."]}`）；`project.brief` 支持可选布尔 `"compact"`（为 `true` 时裁剪冗余 `tasks` 详情与已通过验证的 `stdout_excerpt`，保留摘要、缺口、决定、`next_actions`、交付摘要与 `local_candidates`）。
  2. **多视口美学与交互自检**：`coco-ui-probe` 新增 `--viewports <WxH,WxH,...>`（单次调用复用缓存 WebKit 二进制串行渲染多个视口，多视口 `--out` 按 `<stem>-<WxH>.png` 输出）与 `--audit` 标志，在 WebKit 中采集 `zero_size_interactive_count`、`small_tap_target_count`（视口宽度 `<=480` 时可见交互控件高或宽 `<28px`）、`css_custom_property_count`、`landmark_counts` 与 `body_contrast_ok`，输出 `audit_passed` 与 `audit_issues`（零报错、零溢出、零 0 尺寸交互元素且正文/背景非同色时 `audit_passed=true`）。
- **验收标准**：`command.list --payload '{"names_only":true}'` 体积显著缩减且仅含命令名列表；`deliveryctl --compact project.brief` 返回单行紧凑 JSON 且保留 `next_actions`；`coco-ui-probe --viewports 1440x900,390x844 --audit` 一次产出双视口结果与 PNG，准确捕获 0 尺寸按钮或同色隐身文本使 `audit_passed=false`。
- **来源**：2026-12-07 A/B #2 外层 14M Token 膨胀与额外 `verification_design` 子代理开销归因；状态 `approved / complete`（候选 `05d5eb5`）。

## COCO-BETA-R43 技能手册与 Beta 9 试用包对齐

- **要求（`skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md`、`README.md`）**：
  1. 更新技能与首跑指南，以 **Architect-First 4 路并行波次** 作为多模块项目默认推荐路径：`maxConcurrent: 4` 与分层 `resources.json`（`t-oracle` 用 `ultra` 拆解与冻结契约，叶任务 `t-test`/`t-dev-*` 用 `high`/`medium` 并行执行）→ `oracle.apply_decomposition` → `task.batch_dispatch` → `project.wait(wait_for="wave_terminal", include_brief=true)` → 多 Develop `verification.local` → `coco-ui-probe --viewports 1440x900,390x844 --audit` → `candidate.freeze_local`；强调用 `deliveryctl --compact` 与 `names_only: true` 控制外层上下文并禁止另起冗余 QA 子代理。
  2. 严格保留 M10 与 M11 全部既有技能契约锚点（`skills/common.md` 的 `## 本地 MCP 接入（3 步）` / `initialize` / `AUTH_REQUIRED`，以及 `skills/SKILL.md` 的 `local`、`codex_exec`、`wait_for`、`include_brief`、`node_test`、`oracle.bind`、`coco-ui-probe`）。
- **验收标准**：`managit check --root .` 0 错误；M10/M11 技能契约测试全部保持绿灯；M12 技能覆盖新增并行拆解与精简工作流命令。
- **来源**：2026-12-07 用户 2 轮优化循环授权；状态 `approved / complete`（候选 `05d5eb5`）。
