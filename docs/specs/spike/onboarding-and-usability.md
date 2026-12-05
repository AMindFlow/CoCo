# CoCo 外部用户首跑闭环、完整公开契约与控制台可用性（onboarding-and-usability 维度）

本维度基于 2026-12-05 首轮（F01–F10，M5 / Beta 2）、二轮（C01–C10，M6 / Beta 3）与三轮（P0-01/P1-01/P1-02/P2-01～05，M7 / Beta 4）外部用户盲测反馈，持续收敛 CoCo 本地受管交付闭环、重试恢复、同项目多轮演进、可观测性与控制台体验。当前 M5（`39d5c31`）、M6（`a65ef2f`）与 M7（`COCO-BETA-R20`～`R23`，候选 **`a9d1352`**）均已达到 **`approved / complete`**（准备打包 Beta 4 交付四轮盲测，待人工 `verified`）。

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

## COCO-BETA-R16 真实 Worker Oracle 冻结、可读 Oracle 透传与环境隔离的 `verification.local`（关闭 C01/C06/C08）

- **要求**：
  1. **真实 Runner Git 产出可直接冻结为 Oracle（C01）**：`controller/core.py` 的 `_new_oracle`（服务于 `oracle.register` 与 `oracle.draft`）校验 `content_ref` 归属独立 Test 作者时，不再使用精确双键字典相等 `output == {"kind": "object", "ref": p["content_ref"]}`，改为接受作者 `result_manifest["outputs"]` 中任意 `kind == "object"` 且 `ref == content_ref` 的产出条目（包括携带 `source_kind: "git_commit"`、`commit`、`required_object_refs` 的真实 Runner 产出）以及该 Git 产出条目中经验证的 `required_object_refs`（如 patch ref）；对非独立 Test 作者产出的任意对象 ref（如 Leader 写入的 `object.put` 或其他 attempt 产出）仍严格拒绝 `ORACLE_NOT_READY`，并在错误 `details` 中返回 `author_attempt_id`、`provided_content_ref`、`available_output_refs` 与可操作恢复提示。
  2. **`oracle.register` / `oracle.draft` 冲突自解释（C06）**：当 `expected_revision` 与当前 `task_revision` 不一致（含 `bool` 误用防护）时，`STATE_CONFLICT` 错误 `details` 须返回 `revision_field: "task_revision"`、`expected_revision`、`actual_revision` 与恢复说明。
  3. **Develop Worker 可读 Oracle 内容透传**：`adapters/cli_harnesses.py` 的 `_fetch_oracle` 读取 `oracle_object_ref` 时，若对象为 `kind == "git_commit"` JSON 回执且含 `objects[].ref`（patch），自动读取对应 patch 对象并将其可读文档内容附入 `Reviewed Oracle:` 提示，避免受管 Develop Worker 只看到纯 JSON 回执元数据；普通纯文本 Oracle 保持原样透传。
  4. **`verification.local` 测试解释器隔离与缺失 `pytest` 结构化恢复（C08）**：
     - `verification.local`（契约与 `local_verification._settings`）新增可选字段 `python_executable`（非空字符串，支持绝对路径或相对项目工作区路径；拒绝空白、NUL、目录或不可执行路径并返回 `INPUT_INVALID`）。
     - 测试解释器选择规则：显式提供 `python_executable` 时严格使用该解释器（不静默降级）；未提供时优先检测 `sys.executable` 是否可运行 `-m pytest --version`，否则依次探测项目工作区本地虚拟环境（`.venv/bin/python`、`venv/bin/python`）；若所选解释器仍缺失 `pytest`，严禁因 `importlib.metadata.version("pytest")` 抛出 `PackageNotFoundError` / 500 `INTERNAL_ERROR`，而须返回结构化可恢复错误 `TEST_RUNNER_UNAVAILABLE`（`details` 含 `python_executable` 与明确安装/传参恢复命令），且不得持久化污染 `local_verification` 缓存。
     - `tool_versions["pytest"]` 从实际执行测试的解释器实测获取；`verification_id` 仅在显式提供 `python_executable` 时将其计入 `settings`（未传参时保持既有摘要兼容）；同一项目“通过 → 注入业务 Bug 失败 → 修复新 commit 重新通过”须生成独立可追溯回执，绝不复用旧通过回执。
- **来源**：2026-12-05 二轮外部用户盲测反馈 C01/C06/C08 与用户推进授权；状态 `approved / complete`（候选 `a65ef2f`）。

## COCO-BETA-R17 控制台真实响应解包与严格一次性 `/auth?ticket=...` 兑换（关闭 C02/C04）

- **要求**：
  1. **控制台 Dry-Run 与 Apply 真实响应解包（C02）**：`controller/console_static/app.js` 的 `runDryRun()` 与 `runApply()` 须对 `/api/resources/update` 返回的 `{"accepted": true, "result": {...}}`（兼容直出平坦对象）解包内层对象，使真实服务器下修改配置（如 `maxConcurrent` `2 → 3 → 2`）时，Dry-Run 准确展示 `previous_configuration_revision → target_configuration_revision` 及真实 JSON Pointer 差异表且零落盘；Apply 后准确展示实际新 `configuration_revision` 与 `backup_ref`（不得显示 `—` 或“没有字段差异”），并与刷新后的 snapshot 与事件流一致。
  2. **严格一次性 `/auth?ticket=...` 链接兑换（C04）**：`controller/console_server.py` 对 `GET /auth?ticket=...` 实施严格一次性消费（首次有效 `GET` 兑换成功并签发 `HttpOnly; SameSite=Strict` Cookie 后立即标记 ticket 已消费；`HEAD` 不消费）：
     - 首次兑换得到的已认证 Cookie 会话持续有效，可正常访问 `/api/snapshot`、`/api/resources/update` 等受保护端点；
     - 任何未携带有效 Cookie 的全新会话再次请求同一 `/auth?ticket=...` 必须返回 `403`（`code: "AUTH_REQUIRED"`，明确说明一次性认证链接已失效）；
     - 错误 ticket 仍返回 `403 AUTH_REQUIRED`；既有程序化 `X-CoCo-Console-Token` 头认证保持向后兼容。
- **来源**：2026-12-05 二轮外部用户盲测反馈 C02/C04；状态 `approved / complete`（候选 `a65ef2f`）。

## COCO-BETA-R18 前置条件感知的 `project.brief` 导航与全量运维契约对齐（关闭 C03/C05）

- **要求**：
  1. **前置条件感知的 `next_actions`（C03）**：`controller/intent.py` 生成 `project.brief.next_actions` 时，首项须满足当前实际前置条件：
     - 当存在 `role == "test"` 且 `kind == "analysis"` 的任务处于 `OUTPUT_READY`、且当前有效规格尚无已冻结或草稿 Oracle 时，首项推荐 `REGISTER_ORACLE`，自动带入真实 `task_id`、当前 `task_revision`、`author_attempt_id`、从 `output_manifest_ref` 解析出的真实 `content_ref` 与待绑定 `develop` 任务 ID 列表；
     - 当存在 `draft` Oracle 待审时优先推荐 `REVIEW_ORACLE`；
     - `DISPATCH_TASK` 不得向缺少已冻结 Oracle（且策略要求 Oracle 前置）的 `develop/change` 任务作为首项推荐；存在就绪 `test` 任务时优先推荐 `test` 任务；
     - `VERIFY_LOCAL` 仅在同时具备 `OUTPUT_READY`/`DONE` 的测试任务（优先 `kind == "verification"`，严禁将 `kind == "analysis"` Oracle 任务误推荐为 `test_task_id`）与 `OUTPUT_READY` 的 `develop/change` 任务时才生成，且填入两者的真实 `task_id`（不得输出 `<develop-task-id>` 占位符）；
     - 若 `OUTPUT_READY` 的 `develop/change` 任务当前 attempt 已有最新 `FAILED` 的 `local_verification` 回执且尚无同 attempt 的 `PASSED` 回执，优先推荐 `RETRY_FAILED_VERIFICATION`（指向 `task.retry` 与失败用例摘要）而非重复执行必然复现失败的 `verification.local`。
  2. **高频运维命令契约对齐（C05）**：补齐 `controller/command_contracts.py` 中 `subagent.status`（必填 `scope_id`、`attempt_id`）、`subagent.cancel`、`subagent.confirm_exit`、`subagent.reconcile_suspect`、`subagent.next_fallback`、`subagent.waiting`、`subagent.resume`、`events.read`、`events.ack`、`resources.candidates`、`resources.reload`、`resources.inspect_schema`、`resources.validate`、`resources.migrate_plan`、`session.status` 的真实 `required_fields`、`optional_fields`、`scope_kind`、`revision_field` 与可执行 `example_payload`，确保按 `command.contract` 填参不再触发缺少未声明必填字段的诊断死循环。
- **来源**：2026-12-05 二轮外部用户盲测反馈 C03/C05；状态 `approved / complete`（候选 `a65ef2f`）。

## COCO-BETA-R19 首跑文档、技能示例与隔离测试环境说明一致性（关闭 C06/C07/C09/C10）

- **要求**：
  1. 修正 `skills/roles/leader.md` 中 `daemon.stop` 示例（移除非法 `request_id`，仅保留 `{"scope_id":"authority"}`），并与 `skills/SKILL.md` 及发行包 `README.md` 保持一致（C07）。
  2. 修正 `skills/SKILL.md` 与发行包 `README.md` 中 `oracle.register` 的 `expected_revision` 说明，明确从 `task.get` / `project.brief` 动态读取（`task.dispatch` 含 `workspace_prepare` 会递增 `task_revision`），消除写死过期值（C06）。
  3. 统一 `README.md` 与 `skills/SKILL.md` 的推荐本地首跑模型示例（默认 `gpt-6-astra` / `medium`，说明按需升级路径，C09）；补齐 CoCo 环境与项目 `pytest` 测试环境隔离说明及 `verification.local` 的 `python_executable` 用法（C08）；补充 CLI `scope_id` 与 MCP `project_id` 字段映射说明（C10）。
- **来源**：2026-12-05 二轮外部用户盲测反馈 C06/C07/C08/C09/C10；状态 `approved / complete`（候选 `a65ef2f`）。
- **M6 验收与已验证证据**：
  - **独立契约 Oracle（60 项用例，2,127 行）**：`tests/test_m6_r16_r18_oracle_verification_contracts_contract.py`（44 项，Codex `gpt-6-astra medium` 编写，覆盖真实 Runner Git 产出 `oracle.register`/`oracle.draft`、`_fetch_oracle` 可读补丁透传、`verification.local` `python_executable`/缺 `pytest` 恢复/真实 Bug 门禁往返及 15 条运维命令契约）与 `tests/test_m6_r17_r18_r19_console_brief_docs_contract.py`（16 项，Gemini 4 编写，含 Node 执行真实 `app.js` 解包 `2→3→2` 服务器响应、严格一次性 `/auth?ticket` 兑换、`project.brief.next_actions` 五态导航及 `skills/` 契约校验）全部通过。
  - **三模型并行实现与双向异家只读交叉审查全部 `PASS`（绑定确切候选 `a65ef2f`）**：Codex `gpt-6.2-sol high`（Track A）由 Gemini 4 只读 `research` 复核 `PASS_WITH_MINOR_NOTES`（0 P0–P2，4 项 P3 全部收敛修复）；Gemini 4（Track B）、Claude Opus 5.5（Track C 控制台 UI）与最终收敛补丁 `a65ef2f` 由 Codex `gpt-6-astra (medium, read-only)` 复核 **`PASS`**（0 P0–P3）。
  - **全量回归**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q` 实测 **`859 passed, 13 skipped, 52 subtests passed in 726.35s`**（0 失败、0 错误、0 警告）。

## COCO-BETA-R20 标准重试 `runner_commit` 接收与本地 `workspace.prepare` 确定失败语义（关闭 P0-01/P1-01）

- **要求**：
  1. **同工作区重试的受管 `runner_commit` 接收（P0-01）**：`controller/outputs.py` 的 `commit_worktree_output` 在 `head != base` 时须区分三类场景：
     - **当前 attempt 幂等重放**：`head` 已携带当前 `attempt_id` 的完整 `runner_commit` trailers 与作者/提交者身份，且其唯一父提交为 `base` 或本 `(project_id, task_id, task_revision)` 合法先前 attempt 提交，清理未复位索引后幂等返回 `resolve_git_output(..., head, ...)`。
     - **新重试 attempt 在合法先前 attempt 提交之上继续修复**：`base` 为 `head` 祖先且 `base..head` 中每个提交均已归属 `store` 中同一 `(project_id, task_id, task_revision)` 的已知先前 attempt（其 `result_ref` manifest 的 `git_commit` 或对应先前 `attempt_id` 的 `runner_commit` trailers），以 `parent = head` 作为起点构建本次重试的新 `runner_commit`（`tree != parent^{tree}`，即使修复后树内容恰好回退至 `base^{tree}` 亦合法接收；继续执行 `validate_git_changes(root, base, commit, task["owned_paths"])` 校验路径边界；通过 `update-ref branch commit parent` 原子推进并复位索引），使 `verification.local` 产出独立新通过回执且保留先前失败回执。
     - **外部篡改拒绝**：若 `base..head` 中存在任何不属于本任务已知先前 attempt 的外部/手动提交，仍严格拒绝 `WORKSPACE_HEAD_CHANGED`。
  2. **本地 `workspace.prepare` 前置拒绝确定失败（P1-01）**：`controller/workspaces.py` 在写入持久化工作区 `intent` 之前（`intent is None`，尚无磁盘/Git 副作用）触发的所有确定性前置拒绝（`STATE_CONFLICT`、`INPUT_INVALID`、`WORKSPACE_CONFLICT`、`WORKSPACE_BRANCH_CONFLICT`、`AUTHORITY_LOST`、`EVIDENCE_STALE`）统一附带 `operation_status="REJECTED"`，使 `Jobs` 落账为 `FAILED` / outbox `REJECTED` 而非 `UNKNOWN`；同时 `controller/intent.py` 若观测到本地 `workspace.prepare` 类型 `UNKNOWN` outbox，不得误报 `UNKNOWN_REMOTE_RECONCILIATION_REQUIRED`。
- **来源**：2026-12-05 三轮外部用户盲测反馈 P0-01/P1-01 与用户推进授权；状态 `approved / complete`（候选 `a9d1352`）。

## COCO-BETA-R21 同项目二轮计划演进与 `change.*` / `decision.submit` / `feedback.*` 完整契约（关闭 P1-02）

- **要求**：
  1. **补齐计划演进与审批公开契约**：在 `controller/command_contracts.py` 补全 `change.propose`、`change.apply`、`change.get`、`decision.submit`、`feedback.record`、`feedback.get` 的真实 `required_fields`、`optional_fields`、`scope_kind="project"`、`revision_field` 与可直接参照执行的 `example_payload`（包含 `new_tasks`/`edits` 及 `decision.submit` 的 `change_plan` 审批流）。
  2. **结构化缺字段/修订冲突报错**：`controller/changes.py` 的 `propose_change` 对缺失或非整数 `expected_plan_revision` / `expected_baseline_revision` 返回结构化 `INPUT_INVALID`（明确 `field_path` 与 `missing_fields`），对修订不匹配返回 `STATE_CONFLICT`（`details` 含实际与期望的 `plan_revision`/`baseline_revision` 与恢复动作）；`controller/core.py` 的 `plan_commit` 拒绝已有计划时在 `details.recoverable_action` 明确指明 `change.propose` → `decision.submit (kind="change_plan")` → `change.apply` 流程。
  3. **同项目二轮演进黑盒可用**：外部用户可仅凭公开契约与文档，在同一已有 `completed_local` 任务的项目中追加新任务并完成派发、验收，同时保留首轮历史验证回执。
- **来源**：2026-12-05 三轮外部用户盲测反馈 P1-02；状态 `approved / complete`（候选 `a9d1352`）。

## COCO-BETA-R22 任务收尾指引、本地完成态表达与执行/Oracle 可观测性（关闭 P2-01/P2-03/P2-04）

- **要求**：
  1. **冻结 Oracle 后的 `COMPLETE_ORACLE_TASK` 引导（P2-01）**：当 `role=="test", kind=="analysis"` 任务处于 `OUTPUT_READY` 且其当前 attempt 已关联 `frozen` Oracle 时，`project.brief.next_actions` 自动生成 `COMPLETE_ORACLE_TASK`（附真实 `task_id`、记录 `expected_revision = task["revision"]` 与 `review_ref = oracle["review"]["evidence_ref"]` 的 `task.complete` 命令，零占位符），排序位于活跃派发/验证/重试之后，无更高优先级动作时自然成为首项。
  2. **全部本地任务完成态清晰表达（P2-04）**：当项目非空且全部未取消/未替代任务均已 `DONE` 且无技术证据缺口时，`project.brief` 的 `project_summary` 暴露 `local_delivery_complete: True`（当全部为本地完成且无待定人工阻断项），并在 `markdown` 与 `coco-console` 交付页清晰说明“全部本地任务已完成（`completed_local`），顶层运行态保持 `EXECUTING` 供 `change.propose` 追加迭代或候选验收”。
  3. **执行活动与 Oracle 正文直读（P2-03）**：`subagent.status`（`_attempt_view`）附带真实 `last_activity_at`（取 spool 日志最新 mtime 或 `began_at`/`reserved_at`）及存在的 `spool_logs`；`project.brief`（`include_details=True`）为每项 Oracle 附带脱敏可读 `oracle_preview`（自动解析 `git_commit` 回执的 patch 文本）与 `oracle_document_ref`。
- **来源**：2026-12-05 三轮外部用户盲测反馈 P2-01/P2-03/P2-04；状态 `approved / complete`（候选 `a9d1352`）。

## COCO-BETA-R23 隔离验证临时目录、无污染 `pytest` 恢复提示与二轮迭代文档（关闭 P2-02/P2-05）

- **要求**：
  1. **无污染 `pytest` 恢复文案（P2-02）**：`controller/local_verification.py` 的 `TEST_RUNNER_UNAVAILABLE` `recoverable_action` 严禁建议对 CoCo 运行环境解释器执行 `pip install pytest`，改为给出独立的项目测试 venv 创建与 `python_executable` 传参指引。
  2. **`COCO_HOME/tmp` 临时目录统一隔离（P2-05）**：`controller/local_verification.py` 优先将 `coco-local-verify-*` 临时目录创建在 `core.store.root / "tmp"`（`0700` 私有目录，位于 `COCO_HOME` 内且在项目工作区外；仅当 `COCO_HOME` 位于项目工作区内时回退系统 `gettempdir()`）。
  3. **文档与技能同步**：更新 `skills/SKILL.md`、`skills/roles/leader.md`、`skills/common.md` 及 Beta 4 发行包 `README.md`，补齐 Oracle 冻结后的 `task.complete`、同项目二轮迭代（`change.propose` → `decision.submit` → `change.apply`）可复制命令链、本地全部完成态说明与 `COCO_HOME/tmp` 隔离说明。
- **来源**：2026-12-05 三轮外部用户盲测反馈 P2-02/P2-05；状态 `approved / complete`（候选 `a9d1352`）。
- **M7 验收与已验证证据**：
  - **独立契约 Oracle（33 项用例，1,623 行）**：`tests/test_m7_r20_r21_retry_runner_commit_and_change_contract.py`（23 项，Codex `gpt-6-astra medium` 编写，覆盖前向修复与精确回退基线两种同工作区重试 `runner_commit`、外部篡改拒绝、`workspace.prepare` 前置确定 `FAILED`、6 条 `change.*`/`decision.submit`/`feedback.*` 契约与同项目二轮迭代保留双回执）与 `tests/test_m7_r22_r23_completion_observability_isolation_contract.py`（10 项，Gemini 4 编写，含 `COMPLETE_ORACLE_TASK` 零占位符执行、`local_delivery_complete` 与真实 Node `app.js` 渲染、spool `last_activity_at`、全量脱敏含 CRLF/转义引号未闭合凭据的 `oracle_preview`、无污染 `pytest` 恢复提示与 `COCO_HOME/tmp` 隔离验证）全部通过。
  - **三模型并行实现与双向异家只读交叉审查全部 `PASS`（绑定最终候选 `a9d1352`）**：Codex `gpt-6.2-sol high` + `gpt-6-astra medium`（Track A）由 Gemini 4 只读 `research` 审查，暴露的 2 项 P1 / 1 项 P2 / 2 项 P3 全数在 `993b1c3` 收敛修复；Gemini 4（Track B + 审查收敛）与 Claude Opus 5.5（Track C 控制台 UI）由 Codex `gpt-6-astra (medium, read-only)` 复核并验证 `993b1c3` / `8824fa1` / `9810ccd` / **`a9d1352`** 最终 **`PASS`**（0 P0–P3）。
  - **全量回归**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q` 实测 **`892 passed, 13 skipped, 52 subtests passed in 824.32s`**（0 失败、0 错误、0 警告）。
