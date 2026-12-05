# CoCo 外部用户首跑闭环、完整公开契约与控制台可用性（onboarding-and-usability 维度）

本维度基于 2026-12-05 首轮外部用户盲测试用报告（F01–F10）收敛 CoCo Beta 2（M5 里程碑）开箱首跑闭环、公开命令可发现性、契约完整性、本地资源零阻断探活与本机控制台真实集成修复，当前状态为 **`approved / complete`**（技术完成候选 `39d5c31`，已打包 Beta 2 交付二轮盲测，待人工 `verified`）。

相关基线见 [controller.md](controller.md)（`COCO-BETA-R1`～`R9`）、[resource-workbench.md](resource-workbench.md)（`COCO-BETA-R10`）与 [remote-delivery.md](remote-delivery.md)（`COCO-BETA-R11`）。

## COCO-BETA-R12 统一公开命令目录、完整契约与自解释冲突/启动错误（关闭 F01/F03/F05/F06/F10）

- **要求**：
  1. **只读命令目录 `command.list`**：新增只读命令 `command.list`（`COMMAND_CONTRACTS` `reject_unknown=True`，可选 `scope_id`、`category`；`mcp_facade.py` 同步暴露 `delivery_command_list` 与 `delivery_command_contract`），返回全部公开命令的结构化目录（每项含 `command`、`category`、`summary`、`scope_kind`（`"authority"` | `"project"` | `"any"`）、`required_fields`、`optional_fields`、`revision_field`、`example_payload`）。
  2. **消灭空壳占位契约**：补齐所有核心命令在 `COMMAND_CONTRACTS` 中的真实必填/可选字段、字段类型、`scope_kind`、`revision_field` 与 `example_payload`（至少覆盖 `project.register`、`baseline.confirm`、`plan.commit`、`run.start`/`pause`/`resume`/`cancel`、`project.status`、`task.get`/`context`/`submit_result`/`complete`/`retry`、`workspace.prepare`、`resources.diagnose`、`resources.observe`、`resources.bootstrap_local`、`harness.observe`、`harness.probe`、`doctor`、`job.status`、`daemon.health`/`stop`、`object.put`/`get`）；按 `command.contract` 填写 `project.register`、`plan.commit`、`resources.diagnose` 可一次成功，错误提示不再循环指向缺字段的空壳契约。
  3. **冲突与启动自解释**：
     - `baseline.confirm`、`plan.commit`、`run.start`/`pause`/`resume`/`cancel`、`harness.observe` 发生 `STATE_CONFLICT` 时，错误 `details` 须包含 `revision_field`、`expected_revision` 与 `actual_revision`，并在消息中指明应读取的状态字段。
     - `deliveryctl --help` 展示按阶段分组的核心命令速查与 `command.list` / `command.contract` 示例；连接未启动或已停止的 `deliveryd` 时在错误信息中明确提示缺失控制器端点并给出 `deliveryd --home <HOME>` / `deliveryctl --home <HOME> daemon.start` 启动建议（保留非零退出码）。
     - `deliveryd --help` 明确说明 `--home` 须为 `0700` 私有目录；遇 `HOME_NOT_PRIVATE` 在 `stderr` 输出清晰单行结构化/可读提示（含 `chmod 700 <HOME>` 修复命令），不打印冗长 Python traceback。
     - `delivery-mcp` 启动与 `--help` 消除 `pydantic_settings` `IncompleteFieldDefinitionWarning`（`lifespan`）噪音。
- **来源**：2026-12-05 首轮外部用户盲测反馈 F01/F03/F05/F06/F10 与用户推进授权；状态 `approved / in_progress`。

## COCO-BETA-R13 本地资源零阻断探活、权限范围直白提示与诊断分层（关闭 F02/F08）

- **要求**：
  1. **直白范围报错**：`harness.observe`、`resources.observe`、`resources.probe`、`harness.probe`、`resources.bootstrap_local` 当非委托 `operator` 传入项目 scope 而非 `authority` 时，报错消息须明确指出 `scope_id='authority'` 并在 `details` 返回 `expected_scope_id: "authority"`。
  2. **真实本地宿主探活与零伪造引导 `resources.bootstrap_local`**：
     - `adapters/cli_harnesses.py` 的 `probe_harness` 扩展支持本机只读探测 `agy`（仅执行本地 `--version` 探测、零网络、不伪造执行器）。
     - 新增命令 `resources.bootstrap_local`（非委托 `operator` 于 `scope_id="authority"` 调用，必填 `scope_id`、`request_id`，可选 `harnesses` 数组）：对配置中的本地宿主执行真实有界 CLI 探活；仅对实测已安装且返回有效版本的宿主，幂等写入真实 `harness` 观测记录（`source="local_cli_probe"`）并为对应启用的资源档位发布 `HOST_EXPOSED` 正向观测（持久化至 SQLite 供重启恢复）；对未安装或探活失败的宿主严禁伪造正向信号，并在 `unavailable_harnesses` 中如实回报。返回 `{configuration_revision, observed_harnesses, unavailable_harnesses, observed_option_count, available_by_role, next_step}`。
  3. **`doctor` 渐进分层**：每条 `doctor` 检查附带 `stage`（`"local"` | `"remote_github"`）与 `required_for_local`（`bool`）；非数字 `repository_id` 的本地项目中所有 `github.*` 检查标注 `stage="remote_github", required_for_local=false`；资源池与宿主绑定阻塞项直接给出可复制的 `resources.bootstrap_local` / `harness.observe`（含 `scope_id="authority"`）命令。
- **来源**：2026-12-05 首轮外部用户盲测反馈 F02/F08；状态 `approved / in_progress`。

## COCO-BETA-R14 控制台真实集成缺陷修复与行动引导（关闭 F04/F07/F09/F10）

- **要求**：
  1. **修复控制台 `resources.update` 必报 `RESOURCE_SOURCE_UNREADABLE`（F04）**：`controller/console_static/app.js` 发起 `/api/resources/update` Dry-Run 与 Apply 时不得把 UI 标识字符串（`"coco-console"`）作为 `source` 文件路径发送；`controller/console_server.py` 防御性校验或剥离非路径调用来源标识，默认由后端读取 `controller.resources.source`，仅在确实缺失配置文件时返回明确初始化路径与命令。
  2. **修复模型档位解包与可读展示（F09）**：`app.js` 的 `normOption` 须解包后端 `resources.overview` 返回的 `o.entry`（`model`、`effort`、`harness`），默认展示可读模型名、推理强度、宿主名与缩写短 ID（悬停展示完整 64 位 ID），并将常见机器排除码（`NO_POSITIVE_SIGNAL`、`DISABLED`、`GROUP_DISABLED`、`HOST_CAPACITY_FULL` 等）映射为中文可读解释与修复提示。
  3. **修复首次连接状态语义（F10）**：`app.js` 在首次 `/api/snapshot` 成功返回并启动事件长轮询后立即将连接指示切换为 `live`（不再停留在“正在建立本机连接”直至 25 秒超时），且保持零内联脚本/样式的严格 CSP。
  4. **消除空项目“零缺口”误导并给出下一步引导（F07）**：`controller/intent.py` 的 `project.brief` 新增 `next_actions` 字段（保持既有 `evidence_gaps`/`pending_decisions` 向后兼容），对 `DRAFT`（待确认基线）与 `BASELINED` 且 0 任务/0 Oracle 的项目明确提示“尚未提交任务计划与验收依据”及对应下一步命令（如 `plan.commit`、`run.start`），同时 `verified_evidence.local_verifications` 保留失败用例与命令摘要；`app.js` 在空项目页、零候选资源页与交付页醒目展示当前阻断与可复制的下一步 CLI 命令。
- **来源**：2026-12-05 首轮外部用户盲测反馈 F04/F07/F09/F10；状态 `approved / in_progress`。

## COCO-BETA-R15 随包单仓库本地首跑手册（关闭 F01）

- **要求**：更新随包 `skills/SKILL.md`、`skills/common.md`、`skills/roles/leader.md` 与外部试用包 `README.md`，提供不依赖任何源仓文档或 GitHub 写权限的完整单仓库本地首跑可复制命令链（`chmod 700` → `deliveryd` → `command.list` → `resources.bootstrap_local` → `project.register` → `baseline.confirm` → `plan.commit` → `run.start` → `task.dispatch` / Oracle + Develop → `verification.local` → `project.brief` → `coco-console` → `daemon.stop`）。
- **验收与已验证证据**：
  - **独立契约 Oracle（39 项用例，1,310 行）**：`tests/test_m5_r12_r13_onboarding_contracts_bootstrap_contract.py`（30 项）与 `tests/test_m5_r14_console_integration_contract.py`（9 项，真实 `LocalDelivery` + 真实 `ConsoleServer` HTTP Cookie 认证与 Dry-Run/Apply + 真实 `LocalProject(variant="buggy")` 失败回执 + `skills/` 首跑检查）全部通过。
  - **三模型并行实现与双向异家只读交叉审查全部 `PASS`（绑定确切候选 `39d5c31`）**：Codex `gpt-6.2-sol high`（Track A）由 Gemini 4 只读 `research` 复核 **`PASS`**（0 P0–P3）；Gemini 4（Track B）与 Claude Opus 5.5（Track C 控制台 UI）由 Codex `gpt-6-astra (medium, read-only)` 复核 **`PASS`**（0 P0–P3）。
  - **全量回归与 Beta 2 洁净室自检**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q` 实测 **`799 passed, 13 skipped, 52 subtests passed in 685.08s`**（0 失败、0 错误、0 警告）；隔离非可编辑 wheel 试用包 `/tmp/coco-trial-bundle-v2`（`coco_delivery-0.1.0-py3-none-any.whl`，`423,059` 字节）通过洁净室端到端自检（`BETA2_CLEANROOM_SELFTEST_PASSED`），涵盖 0755 修复提示、`command.list`、`resources.bootstrap_local`、项目/基线/计划/启动、`coco-console` HTTP 200 Dry-Run 与 `daemon.stop`。
