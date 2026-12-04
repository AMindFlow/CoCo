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

## 设计决定

- **G0 治理映射与状态冻结**：本维度文件建立于 `docs/adopt-managit` 治理迁移期间，严格保留原 `controller-v1` 的批准来源、受限授权与 `approved / in_progress` 状态，不自动晋升 `official/` 或 `verified`。
- **与产品运行时解耦**：CoCo 自身切换 `managit` 规范与 `controller/specs.py`（`dimension-sdd-v1`）对下游项目的运行时解析分开版本化，本迁移不修改 `controller/specs.py` 或历史夹具。
- **M0–M1 兼容性与安全取舍**：`COCO-BETA-R1` 仅在 daemon 启动与正式派发强制阻断 `0755` `COCO_HOME`，保留 `Store` 与 `run_doctor` 的诊断可读性以避免掩盖故障或破坏历史只读夹具；`COCO-BETA-R2` 坚持鉴权先于 schema 校验以防未授权探测接口字段，并统一通过 `public_error` 脱敏和 `cli/client.py` 透传；`COCO-BETA-R3` 默认 `daemon.stop` 保留受托进程对账契约，严禁在外部结果未知时盲目释槽。
