# CoCo 本地 Controller 与交付闭环（controller 维度）

本维度覆盖 CoCo v1.0 核心本地 Controller、资源调度、规格门禁、受控进程 Runner、GitHub 工程闭环、恢复与跨宿主交付验收。本文件由历史切片 [controller-v1/spec.md](controller-v1/spec.md) 映射而来，当前整体状态仍为 **`approved / in_progress`**（未晋升 `official/`，未获人工 `verified`）。

详细验证合同、前置 Oracle、历史任务与原始证据保留于原切片：[验证合同](controller-v1/design.md)、[任务状态](controller-v1/tasks.md)、[本地运行证据](controller-v1/evidence/local-runtime-20261202.json)；产品基线见 [需求规格](../../project/Multi_Agent_Delivery_Requirements.md) 与 [系统设计](../../project/Multi_Agent_Delivery_Design.md)。

## COCO-CTRL-001 项目隔离、状态机与事务恢复

- **要求**：实现多项目隔离、相关版本 CAS、请求幂等、合法状态转换、产物对象事务外落盘与故障重开后的事务恢复（对应原 `AC-001`、基线 `AT-01/14/15/29` 及 `NFR-01/02/07/08`）。
- **来源**：2026-11-30 v1.0 基线批准，登记于 [controller-v1/spec.md](controller-v1/spec.md) 与 [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#前置-oracle) 中 `AC-001` 与产物对象持久化合同，通过隔离 CLI/daemon/SQLite 回归与性能/备份前置检查；最终需人工验收。

## COCO-CTRL-002 资源配置、并发容量与有界回退

- **要求**：兼容 `orchestrator.json` 旧/新版 schema、低成本 OR 可用性预估与私有资源探测、原子并发名额、启动不确定性保护、批准链内有界技术性 fallback 及显式无损迁移（对应原 `AC-002`、基线 `AT-02–06/13/36/41–44/53–56`）。
- **来源**：2026-11-30 v1.0 基线批准，登记于 [controller-v1/spec.md](controller-v1/spec.md) 与 [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#低成本资源信号采集) 与 `AC-002` Oracle，验证容量隔离、冷却优先、迁移 CAS 与秘密不落盘。

## COCO-CTRL-003 项目规则、规格快照与 Oracle 前置

- **要求**：按路径作用域加载局部规则，从精确本地 Git ref 生成可重放规格快照，强制独立 Test Oracle 前置、独立 Test/Develop PR 及上下文预算控制（对应原 `AC-003`、基线 `AT-45–52/57/59`）。
- **来源**：2026-11-30 v1.0 基线批准，登记于 [controller-v1/spec.md](controller-v1/spec.md) 与 [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#前置-oracle) 中 `AC-003` Oracle 与 `controller/specs.py` 合同测试，拒绝缺 Oracle、旧基线、伪激活声明与冲突变更。

## COCO-CTRL-004 本地服务、双接口、受控进程与恢复

- **要求**：实现独立 `deliveryd` daemon、CLI/MCP 共用内核、受控进程树日志/取消/超时、持续协调与条件性结束 turn，以及 macOS 同 boot / 同机换 boot 受控零成员证明与 `LOST` 恢复（对应原 `AC-004`、基线 `AT-07–12` 与 2026-12-02 同机重启提案）。
- **来源**：2026-11-30 v1.0 基线批准及 2026-12-02 提案 `1fc759213a287c9665f4cb8090e4dd101a5258e839f06b42f2963c06819821c7` 批准，见 [controller-v1/spec.md](controller-v1/spec.md)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#macos-同机重启恢复) 与 `AC-004` Oracle；不含物理重启、休眠或跨设备验收（另行授权）。

## COCO-CTRL-005 GitHub 工程闭环与 Candidate 门禁

- **要求**：实现角色 App 单仓最小权限身份、版本化 CI/Review/checkout 证据、独立 Test/Develop PR 组合验证、受限单仓 Review 触发与最终比较 Candidate 冻结门禁及正式报告（对应原 `AC-005`、基线 `AT-16–23/28/37–39/60/61`）。
- **来源**：2026-11-30 v1.0 基线批准、2026-12-01 Review 兼容方案及 DSH 受控恢复批准，见 [controller-v1/spec.md](controller-v1/spec.md)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#review-兼容方案与批准边界) 与 [候选的最终比较审阅](controller-v1/design.md#候选的最终比较审阅)；模拟门禁不能替代真实 GitHub 平台证明。

## COCO-CTRL-006 验收反馈、同字节发布与便携交接

- **要求**：用户反馈先补回归测试再修复、批准绑定精确 Candidate、正式 Release 与已验收 Candidate 字节一致、未知写入闭合只读对账，以及加密便携交接与只读接管（对应原 `AC-006`、基线 `AT-24–27/30–35/40/58`）。
- **来源**：2026-11-30 v1.0 基线批准，见 [controller-v1/spec.md](controller-v1/spec.md) 与 [2026-12-02 交接证据](../../project/handoff/2026-12-02/README.md)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#前置-oracle) 中 `AC-006` Oracle；真实物理双设备与同字节可下载 Release 仍待最终验收。

## COCO-CTRL-007 双 Desktop 真实微型交付验收

- **要求**：在 Codex Desktop 与 DSH Desktop 独立环境分别完成 `coco-add` 微型软件交付（含独立 Oracle/Tests、steer、wheel 安装烟测与交付报告；DSH 主会话沿用核实的 `qwen3.8flash`；本项历史子 Agent 约束与最新跨宿主模型政策边界见设计决定）。
- **来源**：2026-12-01 用户追加批准，见 [controller-v1/spec.md](controller-v1/spec.md) 与 [controller-v1/design.md](controller-v1/design.md#ac-007-双-desktop-真实微型交付)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：按两端真实会话记录、Controller 时序、独立构建安装烟测与交付报告核验；当前 DSH 待冻 Candidate，Codex PR #2 `UNKNOWN` 待人工批准补偿推送。

## COCO-CTRL-008 同项目策略与 Profile 修订

- **要求**：同一项目暂停且执行与外部写入收束后，按显式人工批准原子采用新的 `policy` 或 `spec_profile` 修订；保留旧绑定，只重查受影响任务及依赖，其他项目继续运行（对应原 `AC-008`）。
- **来源**：2026-12-01 用户确认 `5e2c275` 合同边界，见 [controller-v1/spec.md](controller-v1/spec.md)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#同项目修订策略与-profile) 的 `AC-008` 场景与本地合同测试。

## COCO-CTRL-009 同项目多阶段 Run 切换

- **要求**：同仓库、同项目上一 run 终态并对账收束后，按批准的新阶段标识、受保护 `phase/<version>` 与基准提交另建 `DRAFT` run；旧票据与批准不能授权新阶段（对应原 `AC-009`）。
- **来源**：2026-12-01 用户确认 `5e2c275` 合同边界，见 [controller-v1/spec.md](controller-v1/spec.md)（GitHub Issue 待同步）；状态 `approved / in_progress`。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#同项目在终态后开启下一阶段) 的 `AC-009` 场景，真实远端阶段切换待验收。

## COCO-CTRL-010 结构化 Review Findings 与单轮处置

- **要求**：严格解析固定格式 Review 机器块及可信平台来源/同轮发现；责任人一次反馈、独立复核一次回应后由有权 Leader 依证据裁定；误报留痕于原 PR，非阻断延期须关联开放承接 Issue；触发评论仅含 `@codex review` 与操作标记（对应原 `AC-010`）。
- **来源**：2026-12-01 侧会话 `01a23008-ac05-7a42-9f93-300deca3a6eb` 确认及后续固定 Prompt 纠正，见 [controller-v1/spec.md](controller-v1/spec.md)（GitHub Issue 待同步）；状态 `approved / in_progress`（真实服务结构化输出待验证，继续阻断）。
- **验收**：遵循 [controller-v1/design.md](controller-v1/design.md#结构化-findings-与单轮处置) 的独立验收与探针合同。

## COCO-BETA-R1 私有目录前置检查与启动崩溃窗口恢复不变式

- **要求**：共用私有 `COCO_HOME` 前置检查覆盖 `deliveryd` 启动、`deliveryctl daemon.start`、`doctor`（新增 `authority.home` 项）与正式派发（`subagent.reserve` / `subagent.begin` / `subagent.start` / `Daemon.start`），关联 `COCO-CTRL-001`/`002`/`004`。对缺失的 CoCo 自管目录以显式 `0o700` 创建（不受进程 `umask` 削弱）；对已存在的非私有目录（符号链接、非目录、非当前 UID 或 POSIX 存在组/其他权限位如 `0755`）禁止静默 `chmod`，在创建活动 attempt 或占额前返回 `HOME_NOT_PRIVATE`（含 `actual_mode`、`expected_mode: "0700"`、`recoverable_action`）。底层 `Store` 与 `run_doctor` 保持可对既有 `0755` 目录做只读/诊断检查（`authority.home` 报 `BLOCKED` / `VERIFIED`，不泄露目录内文件名且不短路后续检查），既有交接路径保留 `AUTHORITY_SOURCE_UNVERIFIED`。启动崩溃四窗口（预留前、将要启动、已启动未回报、终止后本地未记账）严格映射三种结果：（1）在串行 `_launch_lock` 下于任何 OS 派发标记（`macos-launch.json`/`runner-dispatch.json`/`receipt.json`/`child.json`）之前失败或取消时，落盘 `exit.json`（`terminal_confirmed: true`、`terminal_proof: "not_started"`）并单次释放名额，不得误置 `SUSPECT`；（2）OS 派发已开始而外部结果未证实（空日志/查无 PID/租约过期均非未启动证明）时维持 `SUSPECT` 占额，暴露 `suspect_diagnostics`（`outcome_class: "UNKNOWN_POSSIBLE_START"`、`missing_evidence`、`remediation_action`、`recheck_condition`），并支持仅 operator 可调用的 `subagent.reconcile_suspect`（需 `isolation_attestation`、`resolution` ∈ `{"confirmed_not_started","confirmed_terminated"}` 与已存储 `evidence_ref`，拒绝非 operator 或仍持活跃本地锁/wrapper 的记录，写入 `subagent.suspect_resolved` 审计事件，禁数据库重置或批量清槽）；（3）已落盘终态证据（`exit.json` 或 Darwin coalition `started == exited`）在重启后单次对账回收，重复取消或迟报幂等。
- **来源**：2026-12-05 M0–M1 内测整改授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R1）；状态 `approved / complete`（候选 `28c4fc0`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m1_r1_home_and_launch_recovery_contract.py](../../../tests/test_m1_r1_home_and_launch_recovery_contract.py)（30 项）与全量 586 项测试（`573 passed, 13 skipped`）已通过，经 Codex `gpt-6-astra (medium, read-only)` 与 Gemini 4 只读 `research` 子代理（因嵌套 `agy -p` 触发 print timeout 按 `validation.md` 降级）双向复核均 `PASS`；最终人工验收仍待确认。

## COCO-BETA-R2 结构化字段级输入错误与按命令契约自省

- **要求**：消除 IPC、`deliveryctl` stderr `{"error": ...}` 与 MCP `ToolError` JSON 中笼统的 `"Invalid request fields"`（关联 `COCO-CTRL-001`/`004`）。鉴权（`AUTH_REQUIRED`/`AUTHORITY_LOST`）与范围授权（`PERMISSION_REQUIRED`）严格先于命令字段校验。`INPUT_INVALID` 响应统一包含 `contract_version: "1.0"`、`command`、`field_path`（JSON Pointer，如 `"/oracle_id"`）、`missing_fields`、`unknown_fields`、`legacy_fields`（含 `field_path` 与 `replacement`）、`type_errors`（含 `field_path`、`expected_type`、`actual_type`）与 `recoverable_action`。隐私/敏感字段（`token`/`key`/`password`/`secret`/`credential`/`raw_message` 等）仅报字段路径与类型，严禁回显原始值；`public_error` 对 `details` 全量脱敏，`cli/client.py` 跨 IPC 完整保留结构化错误字段。新增只读查询 `command.contract`（`{"command": "<name>"}`，无歧义时推导 `scope_id`）返回 `{command, contract_version, required_fields, optional_fields, fields, legacy_fields}`（涵盖 `oracle.register` 含旧别名 `oracle_content_ref`→`content_ref`、`expected_task_revision`→`expected_revision`、`attempt_id`→`author_attempt_id`，未知命令报 `COMMAND_UNSUPPORTED`）。
- **来源**：2026-12-05 M0–M1 内测整改授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R2）；状态 `approved / complete`（候选 `28c4fc0`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m1_r2_structured_input_errors_contract.py](../../../tests/test_m1_r2_structured_input_errors_contract.py)（14 项）覆盖 CLI/MCP 缺字段、多余字段、类型错误、旧版字段、修正后单次重试零重复 Oracle、隐私值不泄露及鉴权先于输入校验；全量测试与双向只读交叉审查（`28c4fc0`）均 `PASS`，最终人工验收仍待确认。

## COCO-BETA-R3 CLI 与 MCP 运维入口收敛

- **要求**：补齐内测暴露的本地服务与协议运维入口（关联 `COCO-CTRL-004`，`coco-github-setup` 交互与 diff 见 [github-baseline.md](github-baseline.md)）：（1）`delivery-mcp --help` / `-h`（及 `python -m mcp_facade --help`）在启动 stdio 服务前解析参数，无客户端/无 `COCO_TOKEN`/无 daemon 时 `< 2s` 退出 `0` 且零文件与 socket 写入；（2）`daemon.health` 省略 `scope_id` 且无歧义时自动推导（operator→`"authority"`，项目凭据→`caller.project_id`），显式空值或越权范围仍拒绝；（3）新增仅 operator 可调用的 `daemon.stop`（`deliveryctl daemon.stop` 与 IPC `daemon.stop`，省略 `scope_id` 默认 `"authority"`）：已停机返回幂等 `{"stopped": true, "already_stopped": true}` 且零写入；运行中立即停止受理新变更/准入（`DAEMON_STOPPING`），保留 SQLite 中 `QUEUED`/`RESERVED`/`WAITING_INPUT`/`RUNNING`/`SUSPECT` 与 `UNKNOWN` 作业，默认（`cancel_running=false`）保持已分离 wrapper 生命周期以便重启后旧写者完整对账，且 `SUSPECT`/`UNKNOWN` 槽位不释放以阻断第二写者（`cancel_running=true` 仅对取得终态证明的 attempt 释放名额），待 socket 与 `daemon.lock` 释放后返回 `{"stopped": true, "already_stopped": false, ...}`。
- **来源**：2026-12-05 M0–M1 内测整改授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R3）；状态 `approved / complete`（候选 `28c4fc0`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m1_r3_ops_entrypoints_contract.py](../../../tests/test_m1_r3_ops_entrypoints_contract.py)（20 项）覆盖 `--help` 有界零写退出、`daemon.health` 双端无歧义推导、`daemon.stop` 空停/热停/重启旧写者对账及 `SUSPECT`/`UNKNOWN` 阻断第二写者；全量测试与双向只读交叉审查（`28c4fc0`）均 `PASS`，最终人工验收仍待确认。

## COCO-BETA-R4 本地独立组合验证与本地结单终点（Tier 1 `completed_local`）

- **要求**：在无远端与无 GitHub App 的本地环境下提供可信组合验证终点（关联 `COCO-CTRL-003`/`004`/`006`）。任务输入 schema 扩展可选字段 `deliver_to`（`"local"` | `"pr"` | `"release"`，对 `kind == "change"` 默认 `"pr"` 以兼容既有语义）、`accepts_local_dependencies`（`bool`）与 `minimum_dependency_tier`（`"local"` | `"remote"`）。新增受控命令 `verification.local`（`operator`/`leader`/非委托 `integrate` 在项目 scope 调用，按 `request_id` 与稳定操作键幂等）：必填 `scope_id`、`request_id`、`test_task_id`（`role == "test"`）、`develop_task_id`（`role == "develop"`、`kind == "change"`），可选 `run_id`、`expected_test_commit`、`expected_develop_commit`、`required_cases`（`list[str]`）、`test_targets`（`list[str]`）、`wall_seconds`。执行前前置校验（直接抛 `DeliveryError`）：SHA 过期报 `EVIDENCE_STALE`，任务未处于 `OUTPUT_READY`/`DONE` 或缺少已确认 `SUCCEEDED` 当前 attempt / `git_commit` 输出报 `DEPENDENCY_UNSATISFIED`，`owned_paths` 重叠报 `WRITE_SCOPE_CONFLICT`，缺少已审 Oracle 报 `SPEC_ORACLE_NOT_READY` / `ORACLE_NOT_READY`。执行期在 SQLite 事务外创建临时 detached worktree（派生自共同 `base_commit`，主工作区、用户索引与 `main` 零改动），按固定顺序 `["test", "develop"]` 组合为 `combined_tree`（冲突落盘并回报 `status: "FAILED"`、`failure_class: "COMBINATION_CONFLICT"`、`delivery_outcome: "evidence_incomplete"`），在剥离所有凭据/令牌与隔离 `TMPDIR`/`pytest-cache` 的环境运行 `[sys.executable, "-m", "pytest", "-q", ...]` 并采集 `--junitxml` 逐用例结果，核对运行前后 `combined_tree` 与 `git status` 未被篡改（`VERIFICATION_TREE_MUTATED`）。严禁仅凭退出码 `0`、固定数量或实现者 `summary` 结单：`exit_code != 0` 或存在失败/错误用例报 `VERIFICATION_TESTS_FAILED`；`passed_cases` 为空报 `VERIFICATION_ZERO_TESTS`；任何 `required_cases`（显式传入或从测试提交变更文件解析出的 `test_*` 函数）缺失于 `passed_cases` 或出现在 `skipped_cases` 报 `VERIFICATION_REQUIRED_CASES_MISSING`。验证结果持久化为 `(scope, "local_verification", verification_id)` 与不可变 `evidence_ref`（含 `base_commit`/`test_commit`/`develop_commit`/`input_order`/`combined_tree`/`oracle_id`/`oracle_object_ref`/`effective_specs_digest`/`command`/`tool_versions`/`exit_code`/`passed_cases`/`failed_cases`/`skipped_cases`/`required_cases`/`missing_required_cases`/`isolation_mode`/`closed_task_ids`）。当 `status == "PASSED"` 时：仅 `deliver_to == "local"` 任务转入 `state = "DONE"`、`completion_tier = "local"`、`delivery_outcome = "completed_local"`、`completion_review_ref = evidence_ref`、`verified_output_ref = task["output_manifest_ref"]`；`deliver_to in {"pr", "release"}` 任务保持 `OUTPUT_READY` 并记 `delivery_outcome = "local_verified_remote_target_pending"`（不静默降级）。下游任务仅在 `minimum_dependency_tier != "remote"` 且（`accepts_local_dependencies is True` 或省略且自身 `deliver_to == "local"`）时才可被 `completion_tier == "local"` 上游解锁并满足 `_eligibility`/`context_dependencies`；`candidate.freeze`（`github_flow.py:_task_current`）拒绝 `completion_tier == "local"` 任务，杜绝本地结单冒充远端合入或正式 Release。
- **来源**：2026-12-05 M2 本地端到端交付授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R4、`02-delivery-and-interfaces.md`）；状态 `approved / complete`（候选 `41cc259`，待人工试用与 `verified`）。
- **验收**：独立契约测试 [test_m2_r4_local_verification_contract.py](../../../tests/test_m2_r4_local_verification_contract.py)（16 项）与全量 644 项测试（`631 passed, 13 skipped, 52 subtests passed`）、离线/实机 Mac `textproc` 端到端试用（`examples/textproc/run_local_demo.py --codex`，`76.11s`，`26/26`，`completed_local`）及 Codex `gpt-6-astra (medium, read-only)` + Gemini 4 只读 `research` 双向复核均 `PASS`；最终人工试用与 `verified` 仍待确认。

## COCO-BETA-R5 共享已审 Oracle 归属与 `oracle_object_ref` 双端透传

- **要求**：将独立 Oracle 明确归属于需求/规格修订与工作包任务组，显式区分拟定、审阅与冻结状态（关联 `COCO-CTRL-003`）。新增 `oracle.draft`（必填 `scope_id`、`request_id`、`task_id`、`expected_revision`、`author_attempt_id`、`content_ref`、`oracle_id`，可选 `run_id`、`target_task_ids`）记录 `state: "draft"`、`blocking_reasons: ["LEADER_REVIEW_REQUIRED"]` 并将 `oracle_ref` 绑定至 `task_ids`（`unique([task_id, *target_task_ids])`）；新增 `oracle.review`（仅非委托 `operator`/`leader`，必填 `scope_id`、`request_id`、`oracle_id`、`expected_revision`、`review_ref`、`outcome` ∈ `{"accepted","rejected"}`，可选 `run_id`、`target_task_ids`），`accepted` 时写入 `oracle-review:<oracle_id>` 决定、清空 `blocking_reasons`、转 `state: "frozen"` 并触发 `oracle.ready`；`oracle.register` 保持 R2 全部必填/旧别名字段与 `reject_unknown=True` 不变，新增可选字段 `target_task_ids`（`array`）以在单步审阅登记时同时绑定 `test` 执行任务与 `develop` 实现任务（`state: "frozen"`）。`task_context` 对已审冻结的 `oracle_ref` 同时向 `test` 与 `develop` 任务冻结上下文注入相同的 `inputs["oracle_object_ref"]`、`inputs["oracle_id"]` 与 `inputs["oracle_revision"]`。未审 `draft` 或 `rejected` Oracle 在 `subagent.reserve` 阶段阻断 `develop`（`kind == "change"`）并报 `SPEC_ORACLE_NOT_READY`（零新增 attempt）；通过 `change.apply` 修改验收标准或规格后旧 Oracle 自动失效（`EVIDENCE_STALE` / `ORACLE_NOT_READY`）直至重审；验证者/测试上下文严禁接收实现者 `summary` 或主观 `"PASS"` 文本。
- **来源**：2026-12-05 M2 授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R5、`02-delivery-and-interfaces.md`）；状态 `approved / complete`（候选 `41cc259`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m2_r5_oracle_passthrough_contract.py](../../../tests/test_m2_r5_oracle_passthrough_contract.py)（7 项）与全量 644 项回归、双向只读交叉审查（`41cc259`）均 `PASS`；最终人工验收仍待确认。

## COCO-BETA-R6 macOS Seatbelt 受控代提交（`runner_commit` / `worktree_changes`）

- **要求**：在保留既有 `worker_commit`（`{"kind": "git_commit", "ref": "<sha>"}`）核验路径的前提下，允许工作树可写但受沙箱限制无法写 `.git/worktrees/.../index.lock` 的 Worker（如 macOS Seatbelt 下的 `codex exec`）仅修改任务工作树文件并提交 `{"kind": "worktree_changes", "ref": "worktree"}` 输出，由 Controller/Runner 在 Worker 确定终结且该任务无其他打开写者（否则报 `STATE_CONFLICT`）后执行受限代提交 `commit_worktree_output`（关联 `COCO-CTRL-004`/`006`）。代提交须先执行崩溃恢复只读对账：若 `(scope, "runner_commit", attempt_id)` 回执或任务分支 `HEAD` 已存在匹配 `base_commit` 与 `CoCo-Attempt-Id` / `CoCo-Commit-Mode: runner_commit` 的干净提交，直接采纳原提交而不产生第二份不同提交。否则严格检查并拒收（全程保留工作树与用户文件不动）：`HEAD != base_commit` 报 `WORKSPACE_HEAD_CHANGED`；索引已有暂存变更报 `RESULT_GIT_INDEX_DIRTY`；工作树无有效改动报 `RESULT_GIT_EMPTY`；任意修改/新增/删除/重命名两端/未跟踪路径越出 `task["owned_paths"]` 报 `PR_PATH_SCOPE_VIOLATION`；任意符号链接/子模块/嵌套 `.git`/非常规文件报 `PR_TREE_MODE_UNSUPPORTED`。通过隔离临时 `GIT_INDEX_FILE` 构造确定 tree 后再次全量复核工作树文件哈希与 `git status`（并发篡改报 `RESULT_GIT_CONCURRENT_MODIFICATION`），以区分 Worker 作者（`CoCo Worker (<harness>:<model>) <worker+<attempt_id>@coco.local>`）与 Runner 提交者（`CoCo Runner <runner@coco.local>`）身份创建提交并原子更新任务分支 ref，在 `git_commit` 输出回执记录 `commit_mode: "runner_commit"`、`producer_attempt_id`、`author`、`committer`、`signature_status`（默认 `"unsigned"`）。
- **来源**：2026-12-05 M2 授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R6、`02-delivery-and-interfaces.md`）；状态 `approved / complete`（候选 `41cc259`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m2_r6_runner_commit_contract.py](../../../tests/test_m2_r6_runner_commit_contract.py)（15 项）、UTF-16 `.gitattributes` 与外置 clean filter 阻断复验、真机 `codex exec` `runner_commit` 回执（`893eb61c`）及双向只读交叉审查均 `PASS`；最终人工验收仍待确认。

## COCO-BETA-R7 内置 `codex_exec` / `dsh_headless` / `stdio_file` 适配器与能力自检

- **要求**：保留通用执行内核，在 `adapters/cli_harnesses.py` 提供随包交付的内置 CLI 适配器与能力自检，消除首次使用 Codex、DSH 或通用 CLI 时手写 Python wrapper 的门槛（关联 `COCO-CTRL-004`）。新增只读/operator 命令 `harness.probe`（`scope_id: "authority"`、`harness`，可选 `binary`、`family`），以 `< 3s` 有界本地 `--version`/`--help`（零联网、零付费调用）返回 `{harness, family, binary_path, found, version, adapter, version_status, observed_capabilities, missing_receipts, allowed_deliver_to}`：已验证版本返回 `version_status: "verified"`，未知版本（如非 `0.2.2-rc.5` 的 DSH）返回 `version_status: "unverified_version"`、`missing_receipts: ["verified_terminal_event_schema"]` 与 `allowed_deliver_to: ["local"]`，缺失二进制返回 `version_status: "missing"` 与 `allowed_deliver_to: []`。`subagent.reserve` 在 `invocation.mode == "cli"` 支持声明 `"adapter": "codex_exec" | "dsh_headless" | "stdio_file"` 自动合成内置驱动 `argv`（同时 100% 保留原有直接 `dsh 0.2.2-rc.5` 协议兼容）：驱动向子工具环境剥离 `COCO_TOKEN`，存在 `oracle_object_ref` 时经受控 IPC 读取已审 Oracle 注入任务输入；识别 headless 鉴权/授权/限流阻断并分类为 `RESOURCE_AUTH` / `RESOURCE_TRANSIENT` / `PERMISSION_BLOCKED`；即使子进程退出 `0` 仍强验事件与产出（`codex_exec` 须观测 `turn.completed` 且有可验证 `git_commit`、`worktree_changes` 或非空 `object` 产出），零有效产出或缺失终态事件时一律失败关闭（`FAILED` / `RESULT_INVALID`）。`verification.local`、`oracle.draft`、`oracle.review`、`harness.probe` 均纳入 `command.contract` 自省清单。
- **来源**：2026-12-05 M2 授权（`CoCo-Neon-Design/01-beta-to-delivery.md` R7、`09-harness-capabilities.md`）；状态 `approved / complete`（候选 `41cc259`，待人工 `verified`）。
- **验收**：独立契约测试 [test_m2_r7_harness_adapters_contract.py](../../../tests/test_m2_r7_harness_adapters_contract.py)（20 项）、真机 `harness.probe("codex")`（`0.174.0` `verified`）+ `codex_exec` 实测（`gpt-6-astra medium`，`76.11s`）及双向只读交叉审查均 `PASS`；最终人工验收仍待确认。

## COCO-BETA-R8 意图派发与零轮询事件等待（`task.dispatch` / `project.wait`）

- **要求**：将多步派发仪式收敛为单一幂等意图操作，并提供零模型轮询的事件等待入口（关联 `COCO-CTRL-002`/`004`）。新增写命令 `task.dispatch`（非委托 `operator`/`leader`，项目 scope，`reject_unknown=True`）：必填 `scope_id`、`request_id`、`task_id`、`expected_revision`、`config_groups`；可选 `run_id`、`workspace_prepare`（`{branch, base_commit}`）、`ordered_option_ids`、`constraints`、`allow_cross_group`、`selection_reason`、`max_attempts_per_candidate`、`max_total_attempts`、`invocation`。按 `(caller, request_id)` 幂等重放且严格维持单写者不变式（任务已有未终结 attempt 时报 `STATE_CONFLICT`，禁止同任务同时启动 native 与外部写者）；按需前置准备/校验工作树、按 `resources.candidates` 建链（空候选报 `RESOURCE_UNAVAILABLE`）、省略 `invocation` 时依 `entry.harness` 自动映射内置 CLI 适配器（`codex`/`codex_exec`、`dsh`/`dsh_headless`、`stdio`/`stdio_file`）或原生 `invoke_subagent`，原子预留并按状态返回 `{dispatch_id, task_id, chain_id, attempt_id, dispatch_state, attempt, workspace, host_action}`：满额入队返 `dispatch_state: "QUEUED"`；CLI 获槽在 `deliveryd` 中自动 `subagent.start` 启动 Runner 返 `"STARTED"`（进程内无 daemon 返 `"STARTING"`）；原生获槽返 `"AWAITING_HOST_LAUNCH"` 与可直接用于 `subagent.begin`/`subagent.bind` 的结构化 `host_action`。新增读/等命令 `project.wait`（非委托 `operator`/`leader` 于项目 scope，或 `operator` 于 `"authority"` scope，`reject_unknown=True`）：必填 `scope_id`，可选 `after_cursor`（`>= 0`）、`session_id`、`timeout_seconds`（`0..300`，默认 `30.0`）、`limit`（`1..500`，默认 `100`）、`event_types`、`task_ids`、`attempt_ids`、`include_authority`（仅 `operator`）、`ack_consumed`。游标超界或缺口时立即返回 `gap_detected: true, snapshot_required: true`；有新事件立即返回，否则在 `deliveryd` 内通过 `asyncio.Condition` 阻塞等待事件/作业/对账/资源更新或 `daemon.stop`（`stopped: true`）唤醒，纯等待零轮询；`ack_consumed=true` 且绑定 `session_id` 时同步推进 `consumed_cursor`。`task.dispatch` 与 `project.wait` 纳入 `command.contract`，并在 `mcp_facade.py` 暴露 `delivery_task_dispatch` 与 `delivery_project_wait`。
- **来源**：2026-12-05 M3 意图接口与资源工作台授权（`CoCo-Neon-Design/02-delivery-and-interfaces.md`、`03-resource-control.md`）；状态 `approved / complete`（候选 `fa105b5`，待人工试用与 `verified`）。
- **验收**：独立契约测试 [test_m3_r8_dispatch_and_wait_contract.py](../../../tests/test_m3_r8_dispatch_and_wait_contract.py)（16 项）与全量 702 项测试（`689 passed, 13 skipped, 52 subtests passed`）、`workspace_prepare` 崩溃重放实测（`WP_REPLAY_PASS`）及 Gemini 4 只读 `research` 异家复核（`9b3642a` / `fa105b5`）均 `PASS`；最终人工试用与 `verified` 仍待确认。

## COCO-BETA-R9 项目交付简报与跨家审查来源绑定（`project.brief` / `review.record_local` / `review.evaluate_local`）

- **要求**：提供面向人类决策与机器展开的只读交付简报，以及绑定作者家族、会话与候选 SHA 的本地异家交叉审查账本（关联 `COCO-CTRL-003`/`005`/`006`）。新增 `review.record_local`（写命令，非委托 `operator`/`leader`，`reject_unknown=True`）：必填 `scope_id`、`request_id`、`review_id`、`target_sha`（40/64 位十六进制）、`scope_label`、`author_families`（非空，取值 `Gemini`/`Claude`/`GPT`）、`author_sessions`、`reviewer_family`、`reviewer_model`、`reviewer_effort`、`reviewer_session`、`independent_readonly`、`outcome`（`PASS`/`PASS_WITH_MINOR_NOTES`/`CHANGES_REQUESTED`）、`evidence_ref`（须为已存储对象），可选 `run_id`、`task_ids`、`invocation_source`。硬门禁（违者报 `CROSS_REVIEW_VIOLATION`）：`independent_readonly` 须为 `true`；`reviewer_session` 不得出现在 `author_sessions`；单作者范围禁止同家族自审（切 effort 或换会话亦拒收），并强制 `Gemini→GPT`、`GPT→Gemini`、`Claude→GPT|Gemini`。记录 `(scope, "local_review", review_id)` 并纳入 `recovery.py` 与 `stages.py` 便携归档。新增读命令 `review.evaluate_local`（`scope_id`、`target_sha`、可选 `contributions`）仅采纳精确匹配 `target_sha` 的通过回执（混合范围如 `{"Claude": [...], "GPT": [...]}` 须双向覆盖，换 SHA 自动回到 `review_pending`）。新增读命令 `project.brief`（`scope_id`、可选 `include_details`、`target_sha`、`contributions`，并在 `mcp_facade.py` 暴露 `delivery_project_brief`）严格从账本生成结构化字段（`project_summary`/`oracles`/`task_counts`/`tasks`/`verified_evidence`/`evidence_gaps`/`pending_decisions`/`resource_summary`/`cross_review_summary`/`details`）与中文 `markdown`：严格分离技术性 `evidence_gaps`（`DRAFT_ORACLE_UNREVIEWED`/`TASK_AWAITING_VERIFICATION`/`LOCAL_VERIFIED_REMOTE_PENDING`/`TASK_BLOCKED`/`ATTEMPT_SUSPECT`/`OUTBOX_OPERATION_UNKNOWN`/`CROSS_REVIEW_PENDING`）与人类决策 `pending_decisions`（`BASELINE_CONFIRMATION_REQUIRED`/`ORACLE_LEADER_REVIEW_REQUIRED`/`CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED`/`RELEASE_APPROVAL_REQUIRED`/`SUSPECT_OPERATOR_RECONCILIATION_REQUIRED`/`UNKNOWN_REMOTE_RECONCILIATION_REQUIRED`）；`resource_summary` 如实标注 `quota_source`（无实测记 `"unknown"`）且零凭据泄露。
- **来源**：2026-12-05 M3 授权（`CoCo-Neon-Design/02-delivery-and-interfaces.md`、`04-leader-partnership.md`、`06-model-policy.md`）；状态 `approved / complete`（候选 `fa105b5`，待人工试用与 `verified`）。
- **验收**：独立契约测试 [test_m3_r9_brief_and_cross_review_contract.py](../../../tests/test_m3_r9_brief_and_cross_review_contract.py)（17 项）、全量 702 项回归、端到端 `CHANGES_REQUESTED` 阻断实测及 Gemini 4 只读 `research` 异家复核（`9b3642a` / `fa105b5`）均 `PASS`；最终人工试用与 `verified` 仍待确认。

## 设计决定

- **G0 治理映射与状态冻结**：本维度文件建立于 `docs/adopt-managit` 治理迁移期间，严格保留原 `controller-v1` 的批准来源、受限授权与 `approved / in_progress` 状态，不自动晋升 `official/` 或 `verified`。
- **与产品运行时解耦**：CoCo 自身切换 `managit` 规范与 `controller/specs.py`（`dimension-sdd-v1`）对下游项目的运行时解析分开版本化，本迁移不修改 `controller/specs.py` 或历史夹具。
- **M0–M1 兼容性与安全取舍**：`COCO-BETA-R1` 仅在 daemon 启动与正式派发强制阻断 `0755` `COCO_HOME`，保留 `Store` 与 `run_doctor` 的诊断可读性以避免掩盖故障或破坏历史只读夹具；`COCO-BETA-R2` 坚持鉴权先于 schema 校验以防未授权探测接口字段，并统一通过 `public_error` 脱敏和 `cli/client.py` 透传；`COCO-BETA-R3` 默认 `daemon.stop` 保留受托进程对账契约，严禁在外部结果未知时盲目释槽。
- **M2 兼容性与信任边界取舍**：`COCO-BETA-R4` 默认维持 `kind == "change"` 的 `deliver_to = "pr"` 以零破坏既有 586 项回归，仅显式声明 `deliver_to: "local"` 才走 `completed_local` 且严禁冒充远端 PR/Release；`COCO-BETA-R5` 保留 `oracle.register` 既有必填与旧别名契约，以可选 `target_task_ids` 与 `oracle.draft`/`oracle.review` 补齐多任务共享与草案门禁；`COCO-BETA-R6` 用临时索引和前后哈希校验实现受控 `runner_commit`，明确不扩大 Worker 对 `.git` 共享元数据的权限；`COCO-BETA-R7` 将 Codex/DSH/stdio_file 适配封装进 `adapters/cli_harnesses.py`，对未实测版本保守报告缺证与受限终点。
- **M3 意图接口与审查分离取舍**：`COCO-BETA-R8` 通过组合已有原语与 `asyncio.Condition` 实现 `task.dispatch`/`project.wait`，保持单写者与 `commands` 幂等不变式且不在 `daemon.stop` 时阻塞停机；`COCO-BETA-R9` 将本地跨家审查回执建模为独立 `local_review` 记录并在 `project.brief` 中硬分离技术证据缺口与人类决定项，避免本地审查冒充远端 GitHub 批准；资源工作台与控制台归入独立维度 [resource-workbench.md](resource-workbench.md)（`COCO-BETA-R10`）。
