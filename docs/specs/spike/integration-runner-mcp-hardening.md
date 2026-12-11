---
summary: 定义 CoCo M9（Beta 6，COCO-BETA-R28～R31）的冻结规格与验收条款：目标分支感知跨轮集成、macOS Runner 退出清场竞态与诊断、MCP 完整本地接入与契约、二轮基线前置对齐与根因富摘要。
read_when:
  - 设计、实现、复核或验收 M9（Beta 6）针对五轮外部用户盲测反馈的整改项
  - 核对跨轮推荐集成命令、macOS Runner EPERM/LOST 诊断、delivery-mcp 接入或二轮共享基线防呆合同
---

# CoCo 跨轮集成、Runner 退出可靠性与 MCP 接入（integration-runner-mcp-hardening 维度）

本维度基于 2026-12-06 五轮外部用户盲测报告（`semverx` 两轮交付 1,636 passed、5 份回执、0 P0 后暴露的 2 项 P1、3 项 P2 与 2 项体验项），定义 **M9 / Beta 6（`COCO-BETA-R28`～`R31`）** 的冻结规格与验收条款。

相关基线见 [retry-observability-and-delivery.md](retry-observability-and-delivery.md)（`COCO-BETA-R24`～`R27`）与 [onboarding-and-usability.md](onboarding-and-usability.md)（`COCO-BETA-R12`～`R23`）。

## COCO-BETA-R28 目标分支感知的无冲突跨轮集成命令（关闭五轮 P1-1）

- **要求（`controller/intent.py`）**：
  1. `_build_local_delivery_summary` 在 `integrated=False` 且 `target_head` 可解析时，必须按 **`target_branch` 现状**计算每项已验收提交的未并入序列：使用 `git cherry <target_head> <commit>` 提取全部 `+ <sha>`（按由旧到新顺序），自动跳过已在 `target_head` 存在的 `- <sha>`（仅在 `target_head` 缺失或不可解析时回退至 `worktree_base_commit..commit`）。
  2. 保持 O(n) Git 调用（`integrated=True` 时 0 次 Git 调用）、保序原地吞并与 `covered` 去重，确保：
     - **跨轮未并入 `main` 场景**：首轮 Test + 首轮 Develop（含重试）均未并入 `main`，二轮 `patch` 复用 Develop 并以首轮实现提交为基线派生二轮 Test/Develop 且含重试，推荐命令完整覆盖首轮+二轮所需提交且无重复；
     - **部分已并入 `main` 场景**：首轮已并入 `main` 后仅推荐二轮新增提交，不触发空 cherry-pick。
- **验收标准**：在真实 Git 仓库复现五轮跨轮未集成+两轮各自重试路径，直接按序执行 `recommended_integration_commands` 一次 `exit 0`、零冲突、最终 `main^{tree} == combined_tree` 且 `project.brief.local_delivery_summary.integrated_into_target_branch` 变为 `True`。
- **来源**：2026-12-06 五轮外部用户盲测反馈 P1-1 与用户三轮闭环推进授权；状态 `approved / complete`（候选 `da3eec4`）。

## COCO-BETA-R29 macOS Runner 退出清场竞态根治与 `LOST` 阶段化诊断（关闭五轮 P1-2）

- **要求（`controller/runner.py`、`controller/macos_runner.py`、`controller/daemon.py`、`controller/core.py`）**：
  1. **根治 macOS `killpg` `EPERM` 崩溃**：`controller/runner.py` 在退出清场及超时/取消路径中对 `os.killpg(process.pid, ...)` 捕获 `(ProcessLookupError, PermissionError)`（覆盖 XNU 对 zombie/退出中子进程组返回 `EPERM` 的平台特性），避免正常退出且已写出 `result.json` 的执行因 `killpg` 未捕获异常在写 `exit.json` 前崩溃。
  2. **Wrapper 错误落盘与阶段诊断**：`controller/macos_runner.py` 的 `prepare()` 在 `macos-job.plist` 中配置私有 `StandardErrorPath`（`<spool>/runner-stderr.log`）；`controller/runner.py` 跟踪执行阶段 `stage`（`bind_scope`/`read_environment`/`prepare_context`/`spawn_child`/`supervise`/`drain_logs`/`killpg_cleanup`/`record_exit`），顶层异常处理器在退出前写出脱敏 `runner-fault.json`（含 `stage`、`error_type`、`error`）。
  3. **`missing_receipt` / `LOST` 诊断透传**：`controller/daemon.py` 在 `missing_receipt=True` 确认退出时安全只读（`O_NOFOLLOW` + 长度上限 + 脱敏）读取 `runner-fault.json` / `runner-stderr.log` 与 `result.json` 存在性，持久化 `diagnostic_ref` 并向 `subagent.confirm_exit` 写入可读 `error`（含阶段与原因），使 `subagent.status` 与 `project.brief` 的 `RETRY_BLOCKED_TASK` 不再仅剩裸 `coalition empty`。
- **验收标准**：构造子进程组含 zombie 触发 `killpg` `PermissionError` 的回归场景下，Runner 仍正常写出 `exit.json` 并被控制器接收为 `SUCCEEDED`；人为注入包装器故障缺失 `exit.json` 时，`LOST` attempt 必须带明确 `stage`/`error` 与 `diagnostic_ref`；连续 20 次独立 Test+Develop 执行零误判 `LOST`。
- **来源**：2026-12-06 五轮外部用户盲测反馈 P1-2；状态 `approved / complete`（候选 `da3eec4`）。

## COCO-BETA-R30 MCP 本地接入闭环与完整认证契约（关闭五轮 P2-1）

- **要求（`mcp_facade.py`、`controller/command_contracts.py`、`skills/`）**：
  1. **`delivery-mcp --home <PATH>` 支持**：`mcp_facade.main()` 支持可选 `--home <PATH>` 参数（同步设置客户端 `home` / `COCO_HOME` 并兼容仅设 `COCO_HOME` 环境变量），严格保留显式 `COCO_TOKEN` 鉴权门禁，绝不绕过作用域隔离。
  2. **补齐认证与会话完整公开契约**：将 `credential.issue`、`session.bind`、`session.yield` 升级为显式 `_contract(...)`，完整声明 `required_fields`、`optional_fields`、`fields`、`revision_field` 与可直接执行的 `example_payload`（其中 `credential.issue` 完整声明 `role`/`identity` 及非 `leader` 角色所需的 `task_id`/`attempt_id`，并演示 operator 签发项目级 `leader` token 用于 `COCO_TOKEN`）；校验缺失或类型错误时返回精确 `field_path`，杜绝“报错指回空契约”的死循环。
  3. 同步更新 `skills/common.md` 与试用包 `README.md`，提供全新 `COCO_HOME` 可直接复制跑通的 3 步 MCP 接入指南（签发 token → `COCO_TOKEN=... delivery-mcp --home "$COCO_HOME"` → 只读 `tools/call` 成功且跨作用域拒绝）。
- **验收标准**：全新 `COCO_HOME` 下仅按契约与 README 完成 `credential.issue` → `delivery-mcp --home "$COCO_HOME"` 启动 → 3 个只读 MCP 工具调用成功，且跨项目/未授权作用域仍被拒绝。
- **来源**：2026-12-06 五轮外部用户盲测反馈 P2-1；状态 `approved / complete`（候选 `da3eec4`）。

## COCO-BETA-R31 二轮共享基线前置对齐、失败根因富摘要与验证隔离结构化回执（关闭五轮 P2-2、P2-3 与体验项）

- **要求（`controller/intent.py`、`controller/context.py`、`controller/local_verification.py`、`controller/command_contracts.py`、`adapters/cli_harnesses.py`、`skills/`）**：
  1. **二轮共享 Git 基线自动推断与派发前防呆**：
     - `project.brief` 的 `DISPATCH_TASK` 按绑定冻结 Oracle 的 Test 任务 `worktree_base_commit` → 同 run 活跃配对任务共享基线 → 最新未并入 `PASSED` `develop_commit`（或 `target_branch_head`）顺序推断 `workspace_prepare.base_commit`，并在任务经 `patch` 修订（`task_revision > 1`）且旧分支已存在时生成不冲突分支名 `coco/<task_id>-r{task_revision}`。
     - `task.dispatch` 在派发 `deliver_to == "local"` 且已绑定冻结 Oracle 的 `develop/change` 任务时，若传入的 `workspace_prepare.base_commit` 与该 Oracle 作者 `verification` Test 任务的 `worktree_base_commit` 不一致，**在启动 Worker 前立即拒绝**（`DEPENDENCY_UNSATISFIED`，`details` 含 `expected_base_commit`、`provided_base_commit`、`oracle_test_task_id` 与可执行对齐 `recoverable_action`）。`verification.local` 检测到 `base != dev_base` 时亦附带结构化 `test_base_commit`/`develop_base_commit` 与 `recoverable_action`。
  2. **失败根因富摘要（`retry_context` 与 `project.brief`）**：
     - `controller/context.py` 的 `_retry_context` 在提取 `failure_excerpt` 时额外保留 pytest 收集/导入/语法错误主因行（`ERROR `、`E   `、`ImportPathMismatchError`、`ModuleNotFoundError`、`ImportError`、`SyntaxError`、`import file mismatch`），避免只剩尾部 `"1 error during collection"`。
     - `controller/intent.py` 的 `RETRY_BLOCKED_TASK` 与任务摘要透传脱敏后的 `result_error`（如 `PR_TREE_MODE_UNSUPPORTED` 及冲突路径）、`error`（如 `no_git_output` / `LOST` 阶段）与 `diagnostic_ref`，首屏即可定位根因。
  3. **验证隔离结构化回执与 Worker 卫生指引**：
     - `verification.local` 回执附加结构化 `isolation` 事实（`work_dir_parent`、`work_dir_mode`、`tmpdir`、`python_executable`、`coco_home_tmp_isolated`、`cleaned_up`）及 `required_cases_mode`（`"explicit"` | `"auto_discovered_all_tests"`），并在 `command.contract("verification.local")` 中明确 `required_cases` 自动推导与 `skip` 语义。
     - `adapters/cli_harnesses.py` 的 `_build_prompt()` 明确告知 Worker：无需在沙箱内直接执行 `git commit` 写外部 `.git` 索引（由 Runner 统一提交），且临时产物应放 `$TMPDIR`，严禁在工作区内残留符号链接或临时快照。
- **验收标准**：二轮错基线在 `task.dispatch` 阶段即被结构化阻断、`project.brief` 对 patched 任务直接给出共享基线与非冲突分支命令；pytest collection mismatch 与 `PR_TREE_MODE_UNSUPPORTED` 在 `retry_context` 和 `project.brief` 首屏均保留精确错误类型与路径；`verification.local` 回执结构化暴露 `isolation` 与 `required_cases_mode`。
- **来源**：2026-12-06 五轮外部用户盲测反馈 P2-2、P2-3 与体验打磨项；状态 `approved / complete`（候选 `da3eec4`）。
