---
summary: 定义 CoCo M11（Beta 8，COCO-BETA-R34～R38）的冻结规格与验收条款：零轮询阻塞等待与简报闭环、防套娃单职责 Worker、多生态原生本地验证、概率质量保证循环（意图锁定/快速热修重绑/内置离屏 UI 探针）及精简工作流文档。
read_when:
  - 设计、实现、复核或验收 M11（Beta 8）低摩擦协调与概率质量保证循环改造
  - 核对 project.wait 终态阻塞、codex_exec 防嵌套子代理、verification.local 原生 Node 测试、oracle.bind 或 coco-ui-probe 契约
---

# 低摩擦协调与概率质量保证循环（low-friction-qa-loop 维度）

本维度基于 2026-12-06～2026-12-07 Beta 7 七轮盲测（剩余 1 项非阻断 P2）与 `CoCo Beta 7 vs managit` 对照实验实测归因，定义 **M11 / Beta 8（`COCO-BETA-R34`～`R38`）** 的冻结规格与验收条款。目标是在**不弱化任何独立测试、冻结 Oracle 或安全隔离不变式**的前提下，消除协调摩擦与重复损耗，并将“意图锁定 → 独立验证 → 真实渲染反馈 → 条件定点修复”沉淀为可重复提升交付期望质量的概率质量保证循环。

相关基线见 [brief-idempotency-and-oracle-preview.md](brief-idempotency-and-oracle-preview.md)（`COCO-BETA-R32`～`R33`）与 [integration-runner-mcp-hardening.md](integration-runner-mcp-hardening.md)（`COCO-BETA-R28`～`R31`）。

## COCO-BETA-R34 零轮询终态阻塞 `project.wait` 与 `project.brief` 动作闭环

- **要求（`controller/intent.py`、`controller/daemon.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
  1. **`project.wait` 长阻塞与终态过滤**：
     - `timeout_seconds` 上限由 `300` 放宽至 `1800`（默认仍为 `30.0`，向后兼容；超出 `0..1800` 报 `INPUT_INVALID`）。
     - 新增可选枚举字段 `wait_for`：`"any"`（默认，保持既有行为）或 `"task_terminal"`（仅匹配持久化的任务/尝试终态与阻断类事件：`task.submit_result`、`subagent.confirm_exit`、`subagent.report_start_failure`、`subagent.suspect_resolved`、`attempt.suspect`、`subagent.waiting`；若同时提供 `event_types` 则取交集；非法值报 `INPUT_INVALID`，且与 `ack_consumed=true` 互斥）。
     - 当 `wait_for == "task_terminal"` 且 `after_cursor` 之后无匹配事件、同时当前 scope 内**不存在任何在飞尝试**（`RESERVED`/`STARTING`/`RUNNING`/`WAITING_INPUT`/`CANCEL_REQUESTED`/`QUEUED`）时，立即返回 `idle: true`、`matched: false`、`timed_out: false`，避免无在飞任务时空等超时。
     - 新增可选布尔字段 `include_brief`（默认 `false`）：为 `true` 时在 `project.wait` 返回前同步内联附带 `"brief": project_brief(core, scope, {"scope_id": scope})`，消除等待结束后再次调用 `project.brief` 的额外往返；`mcp_facade.delivery_project_wait` 同步暴露 `wait_for` 与 `include_brief`。
  2. **`project.brief` 动作闭环与七轮 P2 收口**：
     - `project_summary` 新增整数 `latest_cursor`（当前 scope 最新持久化事件序号，无事件时为 `0`）。
     - `REGISTER_ORACLE` 推荐动作同时覆盖 `role == "test"` 且 `kind in {"analysis", "verification"}` 的 `OUTPUT_READY` 任务（当存在仍需冻结 Oracle 的下游 `develop` 任务时触发），关闭七轮盲测唯一 P2；`COMPLETE_ORACLE_TASK` 继续仅针对 `kind == "analysis"` 的 Oracle 分析任务。
     - 当存在在飞尝试（`open_attempt_tasks` 非空）且当前无立即可执行的本地写动作时，`next_actions` 发出零占位符的 `WAIT_FOR_TASKS` 动作，直接给出携带实时 `after_cursor`、`wait_for: "task_terminal"`、`timeout_seconds: 600` 与 `include_brief: true` 的 `project.wait` 命令。
- **验收标准**：
  - `project.wait` 接受 `timeout_seconds=600`/`1800` 并拒绝 `1801`；在 `wait_for="task_terminal"` 下忽略 `subagent.start`/`subagent.bind` 等中间事件，直至真实终态事件写入立即唤醒，且 `include_brief=true` 时一次返回最新 `brief` 与 `next_actions`；无在飞任务时立即返回 `idle=true`（耗时 `< 1s`）。
  - `kind="verification"` 的 Test 任务达 `OUTPUT_READY` 后，`project.brief` 准确发出 `REGISTER_ORACLE`；任务运行中且无其它就绪动作时发出 `WAIT_FOR_TASKS` 且含正确 `latest_cursor`。
- **来源**：2026-12-06 七轮盲测非阻断 P2 与 2026-12-07 A/B 对照实验归因（外层 74 次 wait/sleep 轮询）；状态 `approved / complete`（候选 `7d6909e`，待人工 `verified`）。

## COCO-BETA-R35 单职责防套娃 `codex_exec` Worker 与精简任务执行纪律

- **要求（`adapters/cli_harnesses.py`、`controller/resources.py`）**：
  1. **默认禁用递归嵌套子代理**：`codex_exec` 适配器默认在拉起 `codex exec` 时注入 `--disable multi_agent`，避免 CoCo 外层多 Agent 编排与 Codex 内置 `spawn_agent` 双层套娃膨胀会话与 Token 消耗。
  2. **显式可控放行**：支持在 `resources.json` 资源池条目或 `invocation` 中配置可选布尔字段 `allow_nested_subagents`（默认 `false`）；仅当显式为 `true` 时省略 `--disable multi_agent`（通过 driver `--allow-nested-subagents` 标志透传）；非布尔值在配置或启动校验阶段 fail-closed 报 `RESOURCE_CONFIG_INVALID` / `LAUNCH_PLAN_INVALID`。
  3. **Prompt 执行纪律与冻结意图透传**：`_build_prompt` 在默认禁用嵌套子代理时注入单行直接执行纪律（要求在当前 worktree 直接完成实现与自检，不派生递归子编排）；当绑定 Oracle 带有 `intent_decisions` 或 `acceptance_checks`（见 `COCO-BETA-R37`）时，在 `Reviewed Oracle` 之前显式渲染 `Locked Intent Decisions` 与 `Mandatory Acceptance Checks` 区块，确保 Develop 无法遗漏已锁定决策。
- **验收标准**：
  - 默认 `codex_exec` 启动参数包含 `["--disable", "multi_agent"]`；设置 `allow_nested_subagents: true` 时不包含该参数；传入非法类型（如 `"yes"`）被拒绝。
  - Develop Prompt 包含冻结 Oracle 附带的 `intent_decisions` 与 `acceptance_checks` 条目以及直接执行纪律提示。
- **来源**：2026-12-07 A/B 对照实验归因（4 个 CoCo Worker 内部又派生 7 个嵌套子会话消耗 6.73M Token）；状态 `approved / complete`（候选 `7d6909e`，待人工 `verified`）。

## COCO-BETA-R36 多生态原生 `verification.local`（`pytest` + `node --test`）

- **要求（`controller/local_verification.py`、`controller/command_contracts.py`、`controller/context.py`）**：
  1. **多运行器契约**：`verification.local` 新增可选参数 `test_runner`（`"auto"` 默认 | `"pytest"` | `"node_test"`）与 `node_executable`（非空可执行文件路径，无 NUL，与 `python_executable` 同级校验）。禁止组合 `test_runner="node_test"` 与 `python_executable`，或 `test_runner="pytest"` 与 `node_executable`（报 `INPUT_INVALID`）。
  2. **自动识别（`test_runner="auto"`）**：
     - 显式传 `python_executable` → `pytest`；显式传 `node_executable` → `node_test`；
     - 否则检查 Test 提交（`base..test`）在 `test_targets` 范围内新增/修改的测试文件：存在 `.py` 文件 → `pytest`（100% 兼容存量 Python 项目）；否则若存在 `.mjs`/`.js`/`.cjs` 文件 → `node_test`；否则回退 `pytest`。
  3. **原生 `node_test` 隔离执行与防作弊对等保障**：
     - 探活 `[node_exec, "--version"]` 要求主版本 `>= 22`（支持 `--test-reporter=junit`），缺失或版本不足报 `TEST_RUNNER_UNAVAILABLE` 并附 `recoverable_action`。
     - 在隔离临时 Git 仓库中执行 `[node_exec, "--test", "--test-reporter=junit", "--test-reporter-destination=../evidence/junit.xml", "--test-reporter=spec", "--test-reporter-destination=stdout", *targets]`，解析 `junit.xml` 得到 `passed_cases`/`failed_cases`/`skipped_cases`。
     - 当省略 `required_cases` 时，自动扫描 Test 提交变更的 `.mjs`/`.js`/`.cjs` 文件中顶层或套件内 `test("...")`/`test('...')`/`it("...")`/`it('...')` 静态字面量用例名（`required_cases_mode="auto_discovered_all_tests"`），任何必检用例被跳过或缺失均以 `VERIFICATION_REQUIRED_CASES_MISSING` 失败。
     - 回执记录 `test_runner` 与 `tool_versions`（`node_test` 记录 `git`、`node`），保持树篡改检测（`VERIFICATION_TREE_MUTATED`）、`stdout_sha256`/`stderr_sha256`、`combined_tree` 与 `$COCO_HOME/tmp` 隔离清理不变。
  4. **可移植元数据与重试上下文兼容**：`local_verification_evidence_metadata` 兼容并归一化 `pytest` 与 `node --test` 两类命令；`controller/context.py` 的 `_retry_context` 兼容提取 Node 测试失败摘要（`failed_cases`、`not ok`、`AssertionError`、`ERR_ASSERTION`、`✖`）透传给下一轮修复 Worker。
- **验收标准**：
  - 纯 Node ESM 项目（无 Python、无 `pytest`）在不传 `test_runner` 与 `python_executable` 时，`verification.local` 自动选择 `node_test` 通过并产出 `combined_tree`；注入失败用例拦截并生成包含 Node 失败摘要的 `retry_context`；跳过任一自动发现的 `test(...)` 用例触发 `VERIFICATION_REQUIRED_CASES_MISSING`。
  - 既有 Python `pytest` 项目行为与元数据校验 100% 向后兼容。
- **来源**：2026-12-07 A/B 对照实验归因（Web 项目被迫编写 Python 包装器与建 `test-venv` 耗时 5+ 分钟）；状态 `approved / complete`（候选 `7d6909e`，待人工 `verified`）。

## COCO-BETA-R37 概率质量保证循环：意图决策锁定、同规格快速热修 `oracle.bind` 与内置本地 UI 探针 `coco-ui-probe`

- **要求（`controller/core.py`、`controller/command_contracts.py`、`controller/intent.py`、`controller/ui_probe.py`、`pyproject.toml`）**：
  1. **Oracle 意图决策与验收清单锁定**：
     - `oracle.register` 与 `oracle.draft` 新增可选字段 `intent_decisions`（对象数组，每项含非空字符串 `topic`、`decision` 与 `source in {"user_explicit", "agent_default"}`）及 `acceptance_checks`（非空字符串数组）。非法结构报 `INPUT_INVALID` 并带 `field_path`。
     - 持久化至 Oracle 记录，在 `project.brief(include_details=True)` 的 `details.oracles[*]` 中透传，并经 `COCO-BETA-R35` 自动注入 Develop Worker Prompt。
  2. **同规格快速热修重绑 `oracle.bind`**：
     - 新增公开项目级写命令 `oracle.bind`（`scope_id`, `request_id`, `oracle_id`, `expected_revision`, `target_task_ids`, 可选 `run_id`），仅限 Leader/operator 调用。
     - 校验目标 Oracle 处于已审阅 `frozen` 状态、无 `blocking_reasons`、作者 Test 尝试仍 `SUCCEEDED`、且待绑定的 `target_task_ids` 均为同一 `effective_specs_digest` 下的活跃 `develop` 任务且满足 `oracle_input_digest` 校验；校验通过后将新任务追加至 `oracle.task_ids` 并双向写入任务 `oracle_ref`，支持 `verification.local` 直接复用既有 `DONE` 独立测试任务对单文件热修进行全量回归验证，无需重复起一轮冷启动 Test Worker。
     - 当 `project.brief` 检测到存在需冻结 Oracle 的就绪 `develop` 任务、无待注册新 Test 产出、且同 `effective_specs_digest` 下已有有效 `frozen` Oracle 时，在 `next_actions` 中发出零占位符的 `BIND_EXISTING_ORACLE` 命令。
  3. **内置零依赖本地 UI 渲染探针 `coco-ui-probe`**：
     - 新增 `controller/ui_probe.py` 并在 `pyproject.toml` 注册 CLI 入口 `coco-ui-probe`。
     - 支持 `--url`（严格仅允许 `http://127.0.0.1`、`http://localhost`、`http://[::1]` 回环地址，拒绝任意外网地址 `INPUT_INVALID`）或 `--html <local_path>`（拒绝 `..` 越界与不存在文件）、`--viewport <WxH>`（默认 `1440x900`）、`--out <png_path>`（可选截图输出）、`--wait-ms <int>`、`--eval-js <code_or_@file>`、`--inline-assets`（将同目录相对 CSS/JS 内联以便离线沙箱渲染）与 `--timeout <sec>`。
     - macOS 下编译并按源码哈希缓存轻量级进程内 Swift WebKit 离屏渲染器于 `$TMPDIR/coco-ui-probe-cache/`（可在 macOS Seatbelt 沙箱内稳定运行），输出结构化 JSON：`ok`、`engine`、`viewport`、`screenshot_path`、`console_errors`、`page_errors`、`dom_metrics`（`title`、`root_text_len`、`scroll_width`、`client_width`、`horizontal_overflow`、`interactive_count`）及 `eval_result`。
     - 缺失本机渲染引擎（如无 `swiftc`/非 macOS 且无受支持引擎）时返回确定性结构化 `ENGINE_UNAVAILABLE` JSON（非零退出码，不崩溃）。
- **验收标准**：
  - `oracle.register` 持久化并透传 `intent_decisions`/`acceptance_checks`，非法 `source` 报 `INPUT_INVALID`；同规格二轮热修通过 `change.propose` → 批准应用 → `oracle.bind` → 单 Develop Worker → `verification.local` 复用已 `DONE` Test 任务全绿通过；跨规格（不同 `effective_specs_digest`）`oracle.bind` 被拒绝（`EVIDENCE_STALE`）。
  - `coco-ui-probe` 拒绝外网 URL（如 `https://example.com`）；对本地 HTML 在 1440×900 与 390×844 下成功生成有效 PNG 截图（非空魔数 `\x89PNG`）、准确采集 `dom_metrics`（含横向溢出检测）与 `console_errors`、`eval_result`。
- **来源**：2026-12-07 A/B 对照实验归因与用户概率质量保证循环目标；状态 `approved / complete`（候选 `7d6909e`，待人工 `verified`）。

## COCO-BETA-R38 精简本地交付技能与文档对齐

- **要求（`skills/SKILL.md`、`skills/common.md`、`skills/roles/test.md`、`skills/roles/develop.md`、`skills/roles/leader.md`、`README.md`）**：
  1. 更新 `skills/SKILL.md` 首跑速查与 `README.md`：呈现推荐的**低摩擦 2-Worker 本地闭环**（1 个 `verification` Test 任务同出 `ORACLE.md` 与原生 `pytest`/`node --test` 测试 → 单次 `project.wait(wait_for="task_terminal", include_brief=true)` 阻塞等待 → `oracle.register` 锁定 `intent_decisions`/`acceptance_checks` → 1 个 `change` Develop 任务 → `verification.local` 自动识别运行器），并补充 `oracle.bind` 同规格快速热修与 `coco-ui-probe` 前端视觉自检入口。
  2. 更新 `skills/roles/test.md` 与 `skills/roles/develop.md`：引导 Test 在 Oracle 中显式区分用户显性要求与默认决策并列出核心交互验收项；引导 Develop 在 UI 项目中先跑 `coco-ui-probe` 检视桌面/移动端渲染与控制台零报错后再提交 `OUTPUT_READY`。
  3. 严格保留既有 M10 契约要求（`skills/SKILL.md` 继续使用 `local` 组与 `codex_exec` harness，`skills/common.md` 保留 MCP `initialize` 与 `AUTH_REQUIRED` 精确说明）。
- **验收标准**：`managit check --root .` 0 错误；M10 既有文档断言测试全部通过；新技能内容准确覆盖 `project.wait(wait_for="task_terminal", include_brief=true)`、`node_test`、`oracle.bind`、`coco-ui-probe` 与防套娃默认行为。
- **来源**：2026-12-07 A/B 对照实验与用户优化循环授权；状态 `approved / complete`（候选 `7d6909e`，待人工 `verified`）。
