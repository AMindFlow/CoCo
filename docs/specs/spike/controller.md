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

## 设计决定

- **G0 治理映射与状态冻结**：本维度文件建立于 `docs/adopt-managit` 治理迁移期间，严格保留原 `controller-v1` 的批准来源、受限授权与 `approved / in_progress` 状态，不自动晋升 `official/` 或 `verified`。
- **与产品运行时解耦**：CoCo 自身切换 `managit` 规范与 `controller/specs.py`（`dimension-sdd-v1`）对下游项目的运行时解析分开版本化，本迁移不修改 `controller/specs.py` 或历史夹具。
- **既有授权与新方向并存**：2026-12-02 确认的“宿主中立、可拆卸/可扩展 Harness 适配”方向及后续 M0–M4 整改将在开工前通过新的 `spike/` 条目逐项明确验收条件，不以 G0 文档迁移静默扩大原有远程权限或重放已消费批准。
