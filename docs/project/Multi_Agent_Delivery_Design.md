---
summary: 定义 CoCo v1.0 的逻辑架构、状态机、本地 Controller 协议、资源调度、GitHub 闭环、角色规范与 SDD 接入设计。
read_when:
  - 实现或排障 Controller 状态机、资源调度、CLI/MCP 协议或恢复机制
  - 核对 GitHub 工程闭环、Candidate 门禁、角色规范或下游 SDD 接入合同
---

# 多 Agent 软件交付系统设计

版本：1.0｜日期：2026-11-30｜适用基线：[需求规格](Multi_Agent_Delivery_Requirements.md)

本文件为下一实现会话提供完整设计。接口、路径及命令是拟实现契约；外部平台事实以各节来源为依据。v1.0 按用户补充，将资源初筛简化为模型列表、适用凭据存在或 Host 能力任一线索即可预计可用；实际失败交有界 fallback。旧 SDD、模型名和模板按项目参考处理，不构成部署要求；新增资源 schema 版本识别、规范化及显式迁移协议。保留 Leader 持续协调、条件性让出 turn、Test/Develop 独立 PR 和 Leader 完成交付等已确认行为。

## 目录

- A 管理形态、组件与统一状态契约
- B Leader 协调、条件性让出 turn 与交付
- C 本地状态、资源调度、检查点与跨设备恢复
- D 配置、数据结构、MCP/CLI 与适配器契约
- E GitHub 工程闭环、Candidate 晋升与发布
- F 角色规范、权限档位、人工配置与报告模板
- G 实施次序、测试要求和待验证事项
- H 项目 SDD、规格生命周期、局部规则与迁移

## A. 管理形态、组件与统一状态契约

### A.1 选型结论

采用 **Skill + 轻量本地 Controller daemon + MCP/CLI + 调用跟踪/Runner**。Leader 负责任务分工、资源约束、语义判断和交付报告；程序负责资源候选估计与批准链执行、状态正确性、并发上限、结果记录、确定性门禁和恢复。Skill 文件与程序可以放同一发行包，安装目录只保存版本化规则和工具入口，不能成为多个项目共同写入的运行目录。既有 Harness 的原生子任务工具可由 Leader 在取得 ticket 后使用并登记句柄，外部 CLI 可交 Controller Runner 执行。

| 方案 | 能满足的部分 | 主要缺口 | 本方案判断 |
|---|---|---|---|
| 纯 Skill 文本 | 角色规范、工作流程说明 | 状态与重试仍由模型自行维护 | 不满足目标 |
| Skill + 一次性脚本 | 本地记录、简单操作封装 | 独立后台执行、共享调度和事件消费没有稳定所有者 | 作为调试入口可用 |
| Skill + MCP 进程内后台逻辑 | 标准工具接口 | Host 关闭 stdio/MCP 进程时任务可能被一起结束 | 不作为后台存活基础 |
| Skill + 独立 daemon + CLI/MCP | 确定性状态、跨项目名额、后台命令、恢复、统一接口 | 原生子任务的生命周期需要按 Harness 接入 | 推荐 |
| 远端常驻服务 + 上述客户端 | 设备离线后继续、集中跨机配额/写入 | 部署和私有信息管理成本增加 | 后续可选 |

### A.2 逻辑架构

```mermaid
flowchart TD
  H["人类与前台 Leader"] --> S["Skill 按需角色规范"]
  S --> F["MCP 与 CLI"]
  F --> C["本地 Controller"]
  C --> DB["SQLite 与内容对象"]
  C --> R["并发名额与 CLI Runner"]
  C --> G["GitHub 适配器"]
  C --> B["持久事件 Inbox"]
  R --> W["独立 Workers"]
  H --> N["原生 subagents"]
  N -->|"登记句柄与结果"| C
  G --> X["CI Review MQ Release"]
  B -->|"Leader 读取或等待返回"| H
  W --> C
  X --> C
```

模块依赖方向：`domain` 不依赖 MCP、GitHub 或具体 Harness；`application` 执行命令/事件/门禁；`adapters` 处理外部调用；`daemon` 装配生命周期；`cli` 和 `mcp` 调用同一应用服务。避免两个入口各自维护数据库或补偿逻辑。

资源策略和项目规范属于同一内核的独立模块：前者用低成本线索产生 CandidateSet 并处理受约束的 fallback；后者通过已选 profile/template 适配器解析条目与门禁输入。两者都向调度器提供可判定条件，不另建一个负责语义决策的 Leader。Markdown 保留规范正文，程序支持显式规则；历史样例中的模型和模板不自动转换成当前政策。资源 schema 的兼容与迁移见 D.10。

### A.3 技术栈与进程模型

首版选择 Python 3.12+、asyncio、SQLite、官方 MCP Python SDK、显式 JSON Schema/类型校验。选择依据是本地脚本生态、跨平台子进程编排、标准库可实现持久状态和低部署成本。依赖的具体可用版本在实现时测试并锁定，不直接跟踪 latest。

记录 Python 实际链接的 SQLite 版本并检查其官方修复记录，不能仅凭 Python 版本推断数据库库版本；MCP SDK 与 Host 支持的协议版本也要实际协商。

- `deliveryd`：每个 OS 用户一个本地服务，按 project_id 路由；持有 SQLite 的写入口、资源探测缓存与名额分配器、受托 Runner、GitHub polling 和 Inbox。执行 Leader 确定的资源策略与批准链，技术性 fallback 仍须经过当前配置、任务约束和原子名额校验。
- `deliveryctl`：普通 CLI；`--json` 输出稳定结构。`daemon start` 负责显式安装或启动常驻进程。
- `delivery-mcp`：轻量 MCP facade，连接本地服务。多个 Harness 各自启动 facade，也只连接同一 authority。
- POSIX 优先使用受本机文件权限保护的 Unix socket；Windows 使用 named pipe 或受随机凭据保护的 loopback。需要 loopback HTTP 时绑定回环地址，验证 Host/Origin 与本地 session token，默认不暴露公网。
- daemon 随登录启动采用系统已有服务机制；机器休眠或关机不承诺本地任务继续。进程启动/退出与具体平台行为必须有集成测试。
- subprocess 使用明确 argv 数组，持续并发读取 stdout/stderr，日志写盘并限额；长输出不缓存在内存或不断推送进 Leader。

Python 官方 asyncio 提供异步子进程管理接口，可支撑上述 Runner；这是实现基础而非对任意 Harness 的后台能力保证。[D1]

### A.4 状态模型的权威定义

以下枚举和语义是 v1 实现基线。后文的流程图和解释应按本节理解，不能从叙述中另造一套不兼容状态。

| 实体 | 状态或维度 | 终态与含义 |
|---|---|---|
| DeliveryRun | `DRAFT, BASELINED, EXECUTING, CANDIDATE_VERIFYING, AWAITING_ACCEPTANCE, PROMOTING, RELEASED, CANCELLED` | 表示阶段进度；另有 control_status，不丢失暂停前位置 |
| control_status | `RUNNING, PAUSED, BLOCKED, RECOVERY_READ_ONLY` | 阻塞原因、解除条件、责任角色独立记录 |
| Task | `PLANNED, READY, ACTIVE, OUTPUT_READY, VERIFYING, INTEGRATING, DONE, BLOCKED, CANCELLED, SUPERSEDED` | DONE 依据 task kind 的 completion policy，不依据聊天声明 |
| Attempt | `QUEUED, RESERVED, STARTING, RUNNING, WAITING_INPUT, EXITED, SUCCEEDED, FAILED, CANCEL_REQUESTED, CANCELLED, SUSPECT, LOST, SUPERSEDED` | SUCCEEDED 只证明执行及结果格式成功，不证明业务/CI通过 |
| Evidence | `PENDING, RUNNING, PASS, FAIL, ERROR, CANCELLED, STALE, UNKNOWN` | PASS 必须同时通过 subject/version 和来源校验 |
| Candidate | `BUILDING, BUILD_FAILED, BUILT, VERIFIED, AWAITING_ACCEPTANCE, ACCEPTED, REJECTED, SUPERSEDED, PROMOTING, PUBLISHED` | 构建输入固定；BUILT 时一次性封存资产清单，之后改内容生成新 ID |
| ReleaseOperation | `PLANNED, DRAFT, PUBLISHING, PUBLISHED, VERIFIED, FAILED, UNKNOWN` | 已发布后验证失败保留 published 事实，健康结果另记录 |
| ExternalOperation | `PREPARED, DISPATCHED, CONFIRMED, FAILED, UNKNOWN` | 网络超时不能证明 FAILED；先对账 |

阶段与任务状态不能相互替代：Task DONE 不代表阶段可验收；Candidate ACCEPTED 不代表 Release 已发布；Release PUBLISHED 不代表下载/安装验证完成。

一个 DeliveryRun 对应一次阶段交付，可以包含多次修复及 Candidate 验收循环；项目可有多个前后相继或明确隔离的阶段 run。RELEASED 的历史 run 不因下个版本启动而回退，下一阶段另建 run。

### A.5 任务类型、独立 PR 与关联验证

`task.kind` 分为 `analysis`、`document`、`change`、`verification`、`release-operation`。每种类型固定 completion policy：分析任务需完整输出及责任人确认；变更任务需进入指定目标分支并具备证据；验证任务需真实执行证据；发布任务需远端对象与资产对账。不得让早期架构任务等待尚不存在的完整 CI 才能完成。

Test 与 Develop 默认保留独立 commit、分支和 PR，通过 `VerificationSet` 记录关联验证关系：

1. Test 的 Oracle 定义先明确行为约束，其输出及审查是实际实现 subagent 的启动前置条件。是否要求不同 Harness 按当前项目策略检查，不能从旧 SDD 的模型名称推导。之后 Develop 与可执行测试编写可并行。Oracle 作者任务本身不递归依赖另一个 Oracle。
2. 两个任务产生独立输出、独立 PR。新测试可以在实现尚未完成时失败，保留 FAIL 并说明待满足依赖。
3. 必要时在临时验证 ref 测试 target + Test head + Develop head 的组合；记录每个来源 SHA，不把它们改成一个源 PR。
4. 每个 change task 按自身 PR 的门禁和实际集成完成；候选门禁另要求相关实现、测试及证据全部闭合。默认可先合通过自身门禁的实现，再更新测试 PR 验证并合入，见 E.3。

依赖边包含 `artifact_required`、`start_after`、`verify_with`、`integrate_after`。只有必须先完成才能开工的边参与启动 DAG；`verify_with` 表示验证关系，不要求两个 PR 互等对方 DONE，也不强迫同步合并。预期失败不变成 PASS，也不豁免受保护分支的 required checks。

`oracle_definition` 使用 analysis/document completion policy，完成意味着已固定样例、操作、可观察预期、输入基线及责任审查，未必已有可执行测试 PR。H 节的规格状态按条目单独记录，不扩张 DeliveryRun/Task 的枚举。任务读取的是 effective_specs_snapshot，不把整个 spike 目录当已批准输入。

### A.6 核心转换与动作

| 事件/命令 | 前提 | 原子更新 | 事务外副作用 |
|---|---|---|---|
| approve_baseline | 有效用户确认，文档可读取 | baseline revision、run=BASELINED、事件 | 重新计算 READY |
| start_run | DAG 合法，授权存在 | run=EXECUTING、outbox | 显示就绪任务；执行已有 Leader 调用计划 |
| reserve_attempt | LaunchPlan/批准链明确；当前候选、适用规则、Oracle 依赖有效；名额可用，任务 revision 未变 | 名额 reservation、attempt=RESERVED、task=ACTIVE | 返回 ticket；Leader 原生 spawn 或 Runner 执行 argv |
| begin_attempt | ticket/plan/authority 有效；配置、候选证据和任务前置条件复核通过 | 启动意图、attempt=STARTING | 按计划执行实际 spawn；随后绑定句柄 |
| bind_execution | 有效 ticket、实际执行已发起且身份可定位 | execution handle、attempt=RUNNING、reservation 转 active | 观察原生或命令执行 |
| submit_result | attempt/epoch/输入对应 | 输出对象、attempt 状态、task=OUTPUT_READY | 独立 PR 验证，必要时更新 VerificationSet |
| ingest_evidence | 来源与 subject 可证实 | Evidence、新门禁投影 | 触发下一步或归因 |
| record_feedback | 明确 Candidate/需求对象 | Feedback、新 Test 任务；旧候选适当状态 | Test 固化案例，之后才修实现 |
| accept_candidate | 明确主体/对象/digests | Acceptance；默认同时满足该候选发布授权 | 晋升检查 |
| request_pause | 用户有控制权限 | control_status=PAUSED、control revision | 停止新派发，按策略处理现有 attempt |
| request_cancel | 目标/范围明确 | 取消意图与 outbox | 取消进程及可取消外部工作，观察实际终态 |

外部操作成功但写回失败，重启后进入对账；不得重新运行整个发布步骤弥补缺失记录。

交付阶段与暂停/阻塞分开。下面只画阶段主路径，具体任务可并行，暂停不丢失所在阶段：

```mermaid
flowchart TD
  D["DRAFT"] --> B["BASELINED"]
  B --> E["EXECUTING"]
  E --> V["CANDIDATE_VERIFYING"]
  V --> A["AWAITING_ACCEPTANCE"]
  A -->|"缺陷先交 Test"| E
  A -->|"验收与发布授权有效"| P["PROMOTING"]
  P -->|"main 前进，需要新候选"| E
  P -->|"发布及交付验证完成"| R["RELEASED"]
  V -->|"需要修改"| E
```

### A.6.1 异常转换的唯一语义

| 事件 | 状态变化 | 后续行为 |
|---|---|---|
| 测试因明确待实现行为而失败 | Evidence 保留 FAIL，expectation=EXPECTED_PENDING_IMPLEMENTATION；Test Task 留在 VERIFYING，记录 waiting_on | 关联需求、失败用例和实现任务；不修弱断言、不自动标通过；依赖满足后更新并重跑 |
| 当前版本出现非预期 CI/Review 失败 | 相关 Evidence=FAIL；受影响 Task=BLOCKED，记录原步骤与原因 | Leader 归因后派 Test/Integrate/Develop；需要返工时创建新 revision 或修复任务，受影响工作回 READY |
| 外部 CI 基础设施瞬态失败 | Evidence=ERROR，记录 retry budget | 可对同一版本重试执行检查；不能误写为业务测试 FAIL 或直接改源码 |
| Worker 退出 0 但结果 schema/身份/输入不合法 | Attempt `EXITED→FAILED`；Task=BLOCKED | 记录 RESULT_INVALID；允许在预算内以相同输入创建新 attempt，不能将无效输出作为 OUTPUT_READY |
| 需要用户输入或工具批准 | Attempt=WAITING_INPUT，reason 标明 auth/approval/clarification | 未结束的 subagent 仍占名额；可继续 handle 收到输入后回 RUNNING；确认旧执行已结束时才释放并按需新建 attempt |
| Candidate 构建失败 | Candidate=BUILD_FAILED；Run 留在 CANDIDATE_VERIFYING，control_status=BLOCKED | 确认原因后用新 Candidate ID 重试；需要源码修改则回 EXECUTING。构建失败没有可复用的验收 |
| 用户拒绝 Candidate | Candidate=REJECTED；Run 回 EXECUTING | 创建反馈及 Test 任务；完成新候选后再次验收。历史决定保留，新摘要不继承批准 |
| 用户通过但暂不发布 | Candidate=ACCEPTED；Run 留在 AWAITING_ACCEPTANCE，block reason=RELEASE_HOLD | 解除 hold 后重新检查晋升条件；不把 hold 解释为否定验收 |
| 通过后输入或 main 发生不相容变化 | 旧 Candidate=SUPERSEDED；Run 回 EXECUTING | 形成新 C、新 Candidate 和新验收；不删除旧记录 |
| 发布成功但下载或安装验证失败 | ReleaseOperation 保留 PUBLISHED；health=FAIL；Run=PROMOTING 且 BLOCKED | 如实报告“已发布，交付验证失败”，对账/修复；不能回到未发布状态 |
| 正式交付完成 | ReleaseOperation=VERIFIED，全部必需报告及远端记录完成；Run=RELEASED | 可另有非阻断事项，不把它们隐藏为完成 |
| 暂停或取消 | 暂停只改 control_status；取消记录意图并处理有效 attempt/外部操作 | 只有目标作用域的取消条件满足才进入 CANCELLED；已发布事实仍保留 |

Analysis/document/verification 任务依 A.5 的 completion policy 从 OUTPUT_READY/VERIFYING 到 DONE；只有 change 任务必须经过实际集成。重试不抹去旧 attempt，规格或验收改变才增加相应输入 revision。

### A.7 不变量

- 同一 task revision 至多一个有效写 attempt；同一 repository_id/target_ref 至多一个受控集成写者。
- 已确认命令、事件和待执行操作同事务提交；外部调用不放事务内。
- 任何合并/发布门禁都引用具体证据版本，不能用“最近一次通过”。
- Agent 只能提出结果或意图；数据库状态由程序根据规则更新。
- 同项目旧 authority/attempt 的迟到输出不能覆盖新执行，保留为审计材料。
- 不可恢复的本地事实不靠语言推断补全；已存在的远端事实不被本地回退撤销。
- 配额等待与项目暂停不持有全局数据库锁；资源租约与锁是不同概念。
- 用户的自然语言验收经过对象确认后可触发已授权发布，不机械重复要求第二次批准。
- 正常资源列表仅含预估可用项；容量不足与服务不可用分开。配置移除、独立性或固定资源约束不能被 fallback 绕过。
- 资源预估可以只依据适用凭据存在；它不等同于经过验证的真实能力。schemaVersion、配置内容 revision 和程序/数据库版本各自记录，旧模型样例不成为白名单。
- 规格正式生效由 activation_ref 上的固定版本判定；Candidate 后不靠补写 official/superseded 改变已验收源码。

### A.8 设计来源

[D1] [Python asyncio 子进程](https://docs.python.org/3/library/asyncio-subprocess.html)。MCP、Codex、GitHub 和 SQLite 的具体来源附于相关章节。外部资料不保证用户当前部署已具有同样能力，实际探测结果保存为可复用的能力观察记录。

## B. Leader 协调、条件性让出 turn 与交付

版本：1.0。Leader 始终负责推进本次软件交付，包括协调 subagents、判断下一步、拉取和核验 artifact，以及撰写或委托撰写交付报告。程序保存状态并辅助执行，不因任务已经派发就接替 Leader 的全流程协调职责。

同一会话中，Leader 持续一个 turn 并等待 subagents、用户通过 steer 补充信息，或者 Leader 在适当时机回应后继续工作，都可以满足交互目标。只有在 `no_actionable_work` 且存在明确恢复路径时，Leader 才可以结束当前 turn。原会话主动弹出报告、会话桥和自动创建下一 turn 均不属于 v1 必需能力。

### B.1 设计结论与能力边界

采用 Skill + 本地 Controller daemon + MCP/CLI + Harness Adapter。Skill 提供按需加载的角色规范；Controller 保存任务、事件、资源账本和恢复资料，并执行已明确的操作；MCP/CLI 是同一业务服务的调用入口。Leader 负责语义判断和工作推进。

必须分别记录三个生命周期：

- **Leader turn**：当前模型执行过程，可以包含调用工具、原生 wait、接收 steer 和继续处理结果。
- **Worker attempt**：一次 subagent 执行，可能受父会话生命周期约束，也可能由程序独立管理。
- **Delivery run**：一次从需求到交付的持久流程，可能跨多个 turn、会话或设备。

Worker 仍在运行，不代表 Leader 会在当前 turn 结束后自动获得执行机会。Controller 持久化完成事件，也不代表宿主一定会启动新的模型 turn。MCP 通知提供消息传输能力；模型执行何时开始、消息如何显示及用户交互由宿主决定。[B-S1][B-S2]

v1 首先支持已经实际验证的原生 subagent completion/wait 路径。Leader 可以保持当前 turn，等待结果后继续执行 CI、Review、集成、artifact 拉取和报告等后续步骤。独立后台 worker、通知服务、会话桥和后台 Leader Decision Job 都可以作为增强；缺少这些增强不影响上述路径成立。

### B.2 组件与职责

| 组件 | 责任 | 边界 |
|---|---|---|
| Leader | 解释需求，维护目标、DAG 和 Task Brief，选择模型资源，派发、等待和跟进任务，推进门禁，拉取 artifact，撰写或委托报告，协调验收和发布 | 派发结束不代表协调结束；不能把尚未完成的后续工作交给没有语义决策能力的状态程序 |
| MCP/CLI Facade | 接收带身份和项目范围的操作，返回快照、执行句柄、事件和错误 | 与核心服务共用校验逻辑，不另建一套状态机 |
| Controller | 持久状态、资源估计/过滤与批准链执行、依赖校验、资源预约和记账、事件去重、检查点、门禁判定、操作执行与对账 | 不自主决定业务方案；技术性 fallback 不突破 Leader 固定的任务约束和批准链 |
| Harness / Worker Adapter | 按经过校验的执行配置启动或绑定 subagent，观察其生命周期，收集结构化结果，支持实际可用的 wait、cancel 和恢复方式 | 不把 spawn、MCP 响应或者进程 PID 当作后台独立运行已经成立的证明 |
| Inbox / Outbox | 保存待处理事件与外部操作意图，记录读取、处理和投递状态 | 事件通知不等于流程已推进；必须有实际执行者处理下一步 |
| 可选通知或会话桥 | 在宿主支持的情况下通知 Leader，或在符合宿主协议时恢复执行 | 不作为 v1 默认依赖，不擅自并行驱动同一会话 |
| 可选 Background Leader Decision Job | 在明确配置后，用持久快照完成一次有限的 Leader 判断并提交决策 | 默认关闭；不是必需的第二套 Leader，不替代前台 Leader 的最终交付责任 |

程序按支持的 schema 读取 `~/.agent/resources/orchestrator.json`，默认以模型列表包含目标、适用凭据存在或 Host 暴露能力任一线索生成预计可用候选，不要求事先证明账号有效或完成真实推理。正常视图还检查角色/项目约束，诊断保留排除原因。Leader 按任务筛选、必要时重排，形成 ApprovedFallbackChain 和具体调用计划。Controller 校验计划完整性、当前约束与容量并记账；实际资源/调用失败再更新预估并按链回退。容量不足排队，业务失败回工程流程。完整定义见 C/D 节。

### B.3 Leader 等待与有条件让出 turn

#### B.3.1 正常推进循环

1. 绑定明确的 project/run，读取持久状态、待处理事件、必要规范及资源目录。
2. Leader 完成当前需要的判断，选择资源，派发具备开工条件的任务；Controller 持久化任务和执行关联后返回确认。
3. Leader 继续处理现有可执行工作，包括其他任务、用户补充、结果审查、失败分类、文档与报告准备。
4. 如果当前只等待 subagents 或 GitHub 自动化，使用已验证的原生 wait、completion 回调或可观察事件等待。结果到达后，由 Leader 处理并继续下一步。
5. CI、Review、合并和候选构建满足门禁后，Leader 拉取指定候选 artifact，核对 manifest 和摘要，撰写或委托撰写候选报告，向用户提供验收材料。
6. 用户验收通过且发布条件满足后，Leader 协调晋升和发布，核对正式资产，交付正式报告。

派发任务后不能强制结束 turn。worker 完成、artifact 可下载、报告待整理或下一步门禁已经满足时，都可能产生新的可执行工作，Leader 应继续推进。

#### B.3.2 结束 turn 的必要条件

仅当以下条件同时满足，才允许将当前 turn 标记为可结束：

- **`no_actionable_work`**：在当前授权和能力范围内，没有可立即推进的协调工作。READY 任务、尚未处理的结果或失败、可执行的 Review/合并/发布步骤、可拉取的 artifact，以及待完成的交付报告都属于可执行工作。
- **恢复信息已保存**：保存 run/task/attempt 标识、执行句柄、相关 revision、Inbox cursor、等待原因以及明确的 `next_action`。
- **执行生命周期清楚**：如果宣称结束 turn 后 worker 继续运行，必须有实际验证的生命周期依据；否则保持父执行有效，或将任务安全暂停并记录重启方式。
- **恢复路径明确**：采用已验证的宿主自动恢复、已配置的可选服务恢复，或明确说明由下一次用户交互触发 Leader 接续。

`no_actionable_work` 由 Leader 根据完整工作上下文判断，Controller 根据结构化状态补充检查，例如是否仍有未处理结果、可调度任务或待交付 artifact。不能把它实现为不经检查即可绕过推进责任的布尔开关。

| 当前情况 | 应采取的行为 |
|---|---|
| subagent 在运行，当前 Leader 可以 wait | 有其他协调工作则继续；只有等待时可用本轮 wait，满足全部 yield 条件也可结束 turn |
| artifact 或报告已经可以继续处理 | 继续处理，不能以“已通知”代替交付 |
| 缺少用户必须提供的需求判断或验收结论 | 提出具体问题并返回用户；保存等待原因和接续入口 |
| 已验证结束 turn 后的恢复机制，且没有其他可执行工作 | 可以结束 turn；恢复后先对账再执行下一步 |
| worker 可以后台运行，但没有自动恢复 Leader 的能力 | 本轮继续等待；或明确告知下一次用户交互才会接续，不能声称无人值守交付 |
| worker 依附父会话，结束 turn 或关闭会话可能终止它 | 保持受支持的父执行生命周期，或安全暂停；不得假设 detached |

#### B.3.3 同一会话中的用户输入

用户在工作期间继续发送消息，不必开启侧边会话。具体行为由 harness 的实际能力决定：可以实时 steer，也可以排队到当前等待结束后处理。系统必须记录并说明实际行为，不能把“稍后回应”误报为“无法继续同一会话”。

| 输入 | Leader 行为 |
|---|---|
| 进度询问、解释性问题 | 读取当前状态后回答；不修改任务基线 |
| 新需求或约束 | 判断影响范围，更新受影响的 requirements/specs/task revision，并处理旧结果的有效性 |
| 暂停、取消、停止发布 | 优先处理控制指令，保存控制状态并按能力中止后续操作 |
| 对正在执行任务的补充 | 在支持 steer 时传递；否则记录待处理输入，由 Leader 决定等待、取消重开或下一步应用 |
| 候选版本验收通过 | 绑定明确 candidate ID、artifact manifest/digest 和验收范围；不以模糊的“最新版本”作为发布依据 |

收到用户的新问题并不自动替代原交付目标。除非用户明确取消或变更目标，Leader 回应后仍负责继续推进原流程。

### B.4 同一会话中的协调与并发

原生 completion/wait/steer 是有效的主路径。Inbox 作为可靠记录，保证重复通知、断线或重新进入会话后能够对账。下图中的 wait 留在当前 Leader 执行内，不表示必须结束 turn。

```mermaid
sequenceDiagram
    participant U as 用户
    participant L as Leader
    participant C as Controller
    participant W as Workers / GitHub
    U->>L: 需求与项目
    L->>C: 建立计划并提交资源选择
    C->>W: 启动或绑定执行
    C-->>L: 句柄与持久状态
    loop 推进直到需要验收
        L->>C: 读取结果与当前可执行工作
        C-->>L: 状态与事件
        L->>L: 判断并执行下一步
        opt 当前仅需等待
            L->>W: 原生 wait 或观察执行
            U->>L: 同会话补充或询问
            W-->>C: 完成事件与结果引用
            W-->>L: completion 或 wait 返回
        end
    end
    L->>C: 拉取候选及校验信息
    C-->>L: artifact 与 manifest
    L-->>U: 候选产物、报告与验收指引
```

#### B.4.1 相关 revision 校验

前台输入和执行结果可能并发到达。提交决定时校验其真正依赖的 `plan_revision`、`baseline_revision`、`control_revision`、`task_revision` 等，不使用每次日志、心跳或事件 cursor 更新都会变化的全局 revision 来否定所有决定。

关键操作采用 compare-and-swap 或等价的事务校验。等待模型、用户、worker 或网络期间，不持有项目写锁和数据库事务。资源 lease 约束 Controller 已承诺的容量；在旧 worker 是否退出尚不确定时，不能简单释放容量并继续启动，导致账面与实际并发失真。

迟到结果保留审计记录，并按对应 attempt 与基线判断能否采用。旧任务结果不能覆盖已经更新的控制指令。soft-first 权限模式下，Controller 拒绝旧请求不等于已经撤销 worker 手中的外部凭据，不能据此宣称具有硬隔离能力。

#### B.4.2 单一会话执行所有权

同一 Leader thread 不允许被两个执行器同时 resume 或创建相互竞争的 turn。原生 steer 属于 harness 支持的当前 turn 操作；可选会话桥只有在宿主确认空闲并取得执行所有权后，才可以启动新 turn。

可选 Background Leader Decision Job 是 Leader 角色的一次独立执行，使用独立快照和 execution ID；其决定仍须通过相关 revision 校验。它不能直接修改前台模型的上下文，也不能与前台并行恢复同一 thread。默认实现不启用此能力，不要求配置第二套 Leader 模型资源。

### B.5 事件投递与去重

事件至少包含 `event_id`、`project_id`、`run_id`、可选 task/attempt 标识、`authority_epoch`、项目内 `sequence`、发生和接收时间、来源、结果引用及 `schema_version`。原始工具输出和日志作为数据保存，不自动获得修改需求、批准发布或更改权限的资格。

采用至少一次投递与幂等消费：

1. 外部来源有稳定事件 ID 时使用它去重；没有时用来源、操作 ID、事件类型和内容摘要构造去重键。
2. 状态更新与 Inbox 事件落库在同一短事务中完成。
3. 读到事件、向用户显示事件、完成业务处理分别记录，不能用一个 `seen` 同时代表三者。
4. 重复 completion、重复 webhook 或重新读取 cursor 不重复派发任务、创建 PR 或发布资产。
5. 无法匹配当前 attempt 或来自旧 authority epoch 的结果进入对账路径；保留记录，不自动升级为当前结果。

外部写操作先记录 Outbox 意图和稳定 `operation_id`，再执行并记录结果。网络超时或进程崩溃造成结果未知时，先按远端状态对账，再决定是否重试；不承诺跨本地数据库与 GitHub 的 exactly-once 事务。

### B.6 Worker 生命周期与等待契约

| 执行方式 | 适用条件 | v1 处理 |
|---|---|---|
| 原生 subagent | harness 提供 spawn 和可靠的 completion/wait；生命周期已验证 | 有效的 v1 路径，Leader 在受支持生命周期内等待并推进 |
| 程序管理的 worker | 可用的进程或 RPC 接口支持结果观察、取消和项目绑定 | Controller 记录执行句柄；Leader 通过原生等待或事件观察跟进 |
| 可选 detached worker | 父 turn 结束或前台关闭后仍可运行已经验证 | 允许后台执行；Leader 自动接续能力须单独验证 |

原生 subagent 依附父会话不是缺陷，只要 Leader 在该生命周期内等待即可。`spawn` 成功只证明执行已启动，不能证明它会在父 turn、会话或设备结束后存活。

Attempt 枚举统一采用核心状态机：`QUEUED`、`RESERVED`、`STARTING`、`RUNNING`、`WAITING_INPUT`、`EXITED`、`SUCCEEDED`、`FAILED`、`CANCEL_REQUESTED`、`CANCELLED`、`SUSPECT`、`LOST`、`SUPERSEDED`。

- `EXITED` 表示执行已经结束，尚待解析或核验结果。
- `SUCCEEDED` 表示执行和约定结果校验成功，不表示产品已经通过测试、人工验收或发布门禁。
- 身份认证、工具授权、人工选择等统一使用 `WAITING_INPUT`，以 `reason`、请求引用和解除条件区分；不得通过关闭 sandbox 或权限检查处理等待。
- 心跳失联先进入 `SUSPECT` 并调查，不立即把未知 worker 当成已停止；确认执行不可恢复后记录 `LOST`，由 Leader 决定新 attempt。

执行句柄使用 harness 提供的稳定原生 ID；进程型 adapter 记录 PID 与出生标识，避免 PID 复用造成误判。恢复时使用明确 thread/session ID，不使用全局 `latest`。用户配置中的 `[cmd]agy` 是供 Leader 理解的调用提示；Leader 根据真实工具形成明确 argv，程序不直接执行原始文本，也不要求先注册 alias。

### B.7 M0 能力探测与运行策略

M0 验证真实可用的等待、输入和生命周期能力，并据此选择运行策略。它不要求实现会话桥、主动弹出报告或自动新 turn；不以这些增强是否存在判断整个 v1 是否可用。

| Probe | 要验证的问题 | 验收方式 |
|---|---|---|
| `native_completion_or_wait` | Leader 能否可靠等待并获得 subagent 结果？ | 至少一条实际执行路径通过：结果到达后 Leader 能继续下一步 |
| `user_input_during_wait` | 等待期间输入是实时 steer、排队、打断还是稍后处理？ | 记录实际行为；同一会话稍后回应可以通过，不要求实时并行生成 |
| `subagent_lifecycle` | turn 结束、会话关闭、Controller 重启分别有什么影响？ | 明确生存边界，防止把父会话内任务误标为 detached |
| `structured_result` | 如何知道执行完成并获得可校验的输出？ | 终止状态、输出引用、错误与用户输入请求可区分 |
| `explicit_session_resume` | 能否恢复指定执行？不支持时如何接续？ | 支持明确 session ID，或明确通过 checkpoint 建立新 attempt |
| `cancel` | 如何请求取消和确认退出？ | 区分已请求、已退出与结果未知，不提前虚假释放容量 |
| `input_request` | 认证或授权请求如何到达人类？ | 能记录 WAITING_INPUT 并给出真实解除路径 |
| `workspace_isolation` | 任务使用哪个 worktree/workspace，修改范围如何约束？ | 与声明的 soft-first 或强隔离等级一致，不夸大保证 |
| `model_resolution` | 配置中的 model/effort/harness 是否实际可用？ | 验证 Leader 所选配置；失败时返回错误或候选项，由 Leader 决定 |
| `detached_execution` | 结束前台生命周期后是否继续？ | 仅启用后台执行模式时必须验证 |
| `yield_resume` | 当前 turn 结束后谁会恢复 Leader、何时恢复？ | 仅声称自动接续时必须验证；否则采用本轮等待或明确用户触发 |
| `session_notify_or_wake` | 通知仅显示、仅入 Inbox，还是可启动模型？ | 可选增强逐项记录，不能把三者合并成一个“支持通知”标记 |

| 已验证的能力 | 可采用的策略 |
|---|---|
| 原生 wait/completion | Leader 保持本轮，等待并持续推进 |
| 服务能够观察 worker，当前 Leader 能等待事件 | 由服务记录结果，Leader 在本轮接收并继续推进 |
| 另有可靠的 yield/resume | 满足 no_actionable_work 后可选择结束 turn，再按验证过的路径恢复 |
| 结束 turn 后只能由用户再次发言恢复 | 优先本轮等待；若确需结束，明确说明下次用户交互接续，不声称无人值守 |

`dsh`、`agy` 和旧材料的模型名称均为示例，实际值来自当前资源文件。可按用户配置的 dsh `/models` 接口或适用 API key/鉴权配置存在性做初筛；不由此推断后台存活等运行时能力。启动方式仍由明确 LaunchPlan 表达，生命周期能力另按 M0 验证。候选可用估计无需先完成复杂 ProbePlan；可选诊断仅在实际需要时运行。

### B.8 Codex 与 MCP 的适配依据

Codex app-server 文档提供 thread 启动/恢复、turn 启动/steer/interrupt，以及 turn 完成等协议能力；非交互执行文档提供结构化运行和指定 session 恢复入口。[B-S3][B-S4] 实现优先使用已安装程序的 JSONL 或 app-server JSON-RPC adapter，避免核心服务依赖 TypeScript SDK。SDK 文档可作为协议行为与集成方式的补充依据。[B-S5]

这些资料不能直接证明任意现有 Codex 桌面或 IDE 会话都允许外部程序注入消息。v1 原生等待路径不需要这个结论。只有未来选择会话桥时，才针对具体宿主版本验证会话识别、输入投递、空闲检测、启动 turn 和用户控制权。

实际能力以 M0 输出的 Harness 版本、probe 证据及策略为准。

MCP Tasks 扩展提供异步任务相关协议，但需要客户端和服务端协商支持；协议任务不替代本产品的持久 DeliveryRun/Task/Attempt 状态，也不能把传输连接或任务结果保留期作为项目检查点的唯一保存位置。[B-S2][B-S6]

当前 turn 内可以使用原生 wait、事件等待或有边界的状态检查。等待期间不持有数据库写事务。后台通知只作为观察途径之一，不把 MCP Sampling、通知或长连接直接解释为“宿主一定会创建下一轮 Leader 执行”。

### B.9 运行边界与用户配置

设备关机、休眠或网络切换后，位于该设备上的进程可能停止或失去连接。恢复时先对账 worker、远端操作和控制状态，再根据 checkpoint 接续；不能因为状态文件仍存在就认定原执行仍在运行。

v1 用户需要安装并认证实际使用的 harness，提供模型资源配置，授予明确的项目范围和必要外部权限，并完成该 harness 所要求的人工登录或授权。Leader 使用当前 turn 原生等待时，不要求另行配置后台 Leader 资源、会话桥或自动新 turn 服务。

如用户选择可选通知、独立后台执行或后台 Leader Decision Job，再逐项配置相应服务、凭据、启动方式和恢复入口，并说明哪些能力已经验证。缺少可选配置时返回已验证的本轮等待路径，或者明确使用下一次用户交互接续，不以未配置的后台能力作出交付承诺。

### B.10 必须通过的验收场景

| ID | 场景 | 通过条件 |
|---|---|---|
| RT-01 | 派发部分任务后仍有可执行工作 | Leader 继续协调，不因派发成功而强制结束 turn |
| RT-02 | 当前只等待原生 subagents | Leader 使用已验证 wait/completion；结果返回后执行后续步骤 |
| RT-03 | 等待期间用户继续同一会话输入 | 按真实 steer/排队/稍后回应能力处理，保留原任务目标，不要求侧边会话 |
| RT-04 | 候选构建完成，artifact 和报告待交付 | Leader 拉取并核对 artifact，撰写或委托报告，再向用户交付 |
| RT-05 | 已验证自动恢复且当前无工作 | 结束 turn 前保存恢复信息；恢复后先对账再推进 |
| RT-06 | 没有自动恢复 Leader 的能力 | 本轮等待，或明确说明下一次用户交互接续；不能显示无人值守自动交付承诺 |
| RT-07 | worker 依附父会话 | 保持受支持父生命周期或安全暂停，不误标为后台存活 |
| RT-08 | 用户修改基线或仅产生日志 | 相关基线变更使旧决定重新校验；无关日志不使所有决定失效 |
| RT-09 | 重复或迟到完成事件 | 结果只采用一次；旧 attempt 不能覆盖新状态 |
| RT-10 | 外部操作成功后本地进程崩溃 | 根据 operation ID 和远端证据对账，不盲目重复操作 |
| RT-11 | worker 请求认证或人工授权 | 进入 WAITING_INPUT，记录原因和解除路径，不绕过权限 |
| RT-12 | 多项目同时等待或执行 | 不持有跨项目长锁；容量账本与实际执行一致 |
| RT-13 | Leader 选定资源不可用 | Controller 明确返回等待/拒绝及可用信息，不静默选择另一模型 |
| RT-14 | 没有后台 Leader pool 或会话桥 | 仍可通过当前 Leader turn 与原生 wait 完成 v1 流程 |
| RT-15 | 用户选择启用后台 Leader 判断 | 使用独立执行和快照校验，不并行恢复前台 thread |
| RT-16 | 从多个会话或检查点恢复 | 使用明确项目、run 和 session ID，不依赖全局 latest |

### B.11 参考来源

外部协议资料核验日期：2026-11-30。上文的职责划分、结束 turn 条件与 v1 范围是本方案约定；产品事实和协议能力依据以下官方资料，具体 harness 仍需 M0 验证。

- [B-S1] MCP Architecture：<https://modelcontextprotocol.io/specification/2026-07-28/architecture>
- [B-S2] MCP Tasks extension：<https://tasks.extensions.modelcontextprotocol.io/specification/2026-07-28/tasks>
- [B-S3] Codex app-server：<https://learn.chatgpt.com/docs/app-server>
- [B-S4] Codex non-interactive mode：<https://learn.chatgpt.com/docs/non-interactive-mode>
- [B-S5] Codex SDK：<https://learn.chatgpt.com/docs/codex-sdk>
- [B-S6] MCP Transports：<https://modelcontextprotocol.io/specification/2026-07-28/basic/transports>

## C. 本地状态、资源调度、检查点与跨设备恢复

方案采用 Python 3.12、asyncio 和本机单实例 Controller；CLI 与 MCP 均调用同一套应用服务。以下接口和字段是拟实施契约，不代表现有程序已经提供这些能力。配置与资源对象的独立 Schema 以总设计 D.10 为准。

### C.1 必须保持的约束

1. 项目运行状态、配置快照、可用性观察、机器路径和凭据引用由程序管理；Agent 不直接编辑状态数据库。程序读取调度配置并估计资源可用性，Leader 根据任务提出筛选条件与选择依据；程序返回预计可用的有序候选并执行约束，不要求用户维护全量模型目录。
2. 同一台机器、同一操作系统用户启动一个 Controller，服务多个项目和多个 Harness 会话。项目彼此隔离，只竞争已明确声明的共享资源。
3. 同一项目仅有一个有效调度 authority。前台 Leader 会话的结束、等待或让出 turn，不等于停止项目。
4. 单次 Agent 执行结束不等于任务完成，任务完成不等于整个阶段验收通过。Task、执行尝试、PR、VerificationSet、验证证据和 Candidate 分别记录；一个任务可以产生多个提交；同角色同目的任务可按需要共用 PR，Test/Develop 默认保持各自独立 PR。
5. 外部副作用至少有可恢复的操作记录。重启后先查询实际结果，不能根据本地旧状态盲目重放。
6. 允许放弃缺少可靠检查点的局部工作；不得把恢复成旧检查点解释成撤销已发生的远端合并、已发布 Release 或有效用户确认。
7. 本地 epoch 只能约束会检查它的本地组件。它不能让另一台机器上的 GitHub token 失效，也不能提供跨设备强 fencing。

### C.2 本地状态布局与权威来源

#### C.2.1 存放位置

| 路径或记录 | 内容 | 是否默认进入项目 Git |
|---|---|---|
| `~/.agent/resources/orchestrator.json` | 模型/effort/调用方式候选及各配置组并行 subagent 上限；程序原格式读取、热加载与估计可用性 | 否 |
| `~/.agent/delivery/config.json` | 本机 Controller、执行权限、可选更严格容量限制及隐私策略 | 否 |
| `~/.agent/delivery/state.sqlite` | 所有项目的结构化状态，按 `project_id` 分区 | 否 |
| `~/.agent/delivery/projects/<project_id>/` | 日志、上下文包、私有报告、中间输出、检查点清单 | 否 |
| 操作系统安全存储 | GitHub App 私钥、token、API key 等凭据 | 否 |
| 项目仓库中的需求与设计文档 | 经确认可共享的 Requirements、Specs、Contracts、设计决策 | 是 |
| GitHub 的 PR、Actions、Review、Release | 远端操作是否真实存在、当前提交及检查结果 | 已位于 GitHub |
| GitHub Projects | 进度视图；修改可作为 Controller 的输入事件 | 不作为额外运行状态真源 |

项目注册使用稳定 `project_id`，本机工作路径存入单独的 `workspace_binding`，从旧机器导入时重新绑定；项目目录名、仓库重命名或本机绝对路径不能成为唯一项目身份。同仓库中的多个项目如共享目标分支，还需共用 `(repository_id, target_branch)` 集成资源锁。

默认不上云的数据包括：`orchestrator.json` 的完整内容、机器路径、原始聊天记录、原始运行日志、未选择同步的私有需求、凭据与本地环境指纹。写到 GitHub 的需求、报告、Issue 内容按照项目同步策略执行。项目配置应说明哪些文档可以共享，不能让“自动更新 GitHub”隐含上传全部本地状态。

#### C.2.2 SQLite 使用边界

第一版使用一份 SQLite 数据库，保证任务认领、共享资源分配和操作 outbox 的原子提交。开启 WAL、外键约束和有界 busy timeout；数据库文件放本地磁盘。SQLite WAL 允许读写并行，但同一时刻仍只有一个 writer，且 WAL 不适合跨主机共享网络文件系统。因此不可把这个数据库直接放到网络共享目录实现多设备同时写入。[S1]

数据库事务只包含读取、比较版本、更新状态和插入 outbox。模型调用、Git 操作、HTTP 请求、等待 CI、等待用户均在事务外执行。所有 Agent 和 CLI 通过 Controller 使用数据库，避免每个客户端自己实现迁移和抢锁。

建议把一次状态变更组织为：验证命令和权限 → 短事务检查版本及租约 → 更新记录并插入事件/outbox → 提交 → 异步执行外部操作。单个项目的长任务不保持数据库锁。仅做轻量健康查询的命令不应等待某个项目任务结束。

### C.3 状态模型

#### C.3.1 不把所有过程塞进一个状态枚举

实体与状态枚举以 A.4 为准；异常转换以 A.6.1 为准。`control_status` 与阶段独立，不能把 PAUSED/BLOCKED 混入阶段枚举。Task 的 DONE 由任务类型的 completion policy 决定；资源不足采用 Attempt=QUEUED，不与需求歧义混为一类。

#### C.3.2 Task 的关键转换

| 转换 | 前置条件 | 程序动作 |
|---|---|---|
| `PLANNED → READY` | 必要依赖已满足；Task Brief 及适用基线可读取 | 固定输入引用，生成调度候选 |
| `READY → ACTIVE` | Leader 已提交 LaunchPlan；获得任务执行权与并发预留 | 原子创建 ticket/attempt，按计划启动并绑定执行句柄 |
| `ACTIVE → OUTPUT_READY` | 提交可定位输出及执行记录 | 保存输出；仅在确认 subagent 已结束时释放其并发名额 |
| `OUTPUT_READY → VERIFYING` | 输出可读取，适用检查与责任人明确 | 执行本任务完成策略需要的检查，或关联共享 VerificationSet |
| `VERIFYING → INTEGRATING` | change 任务自身 PR 的门禁满足 | 按依赖申请正常集成，不要求与 Test/Develop 另一 PR 绑定合并 |
| `INTEGRATING → DONE` | change 的关联 PR 已实际合入且 completion policy 满足 | 记录合并与证据；阶段 Candidate 另等相关测试/实现齐全 |
| `VERIFYING → DONE` | 非 change 任务满足自身 completion policy | 记录完成依据并求值下游；不让分析任务等待尚不存在的 PR |
| PR 进入集成 | 该 PR 关联的必需 VerificationSet、CI 与 Review 有效通过 | 按 PR 依赖入队，记录实际集成结果；阶段 Gate 另检查必需 PR 是否已合入 |
| 任意非终态 `→ BLOCKED` | 缺少凭据、契约争议、环境不可用或重试耗尽 | 停止本任务新 attempt，保持其他任务可运行 |
| 任务返工 | 输入改变或验证失败需要修复 | 创建新 attempt / revision，失效相关证据，不抹掉历史 |

上表中的 INTEGRATING 路径适用于 change 任务；analysis/document/verification 按 A.5 与 A.6.1 的完成策略执行。任务不能仅因为 Worker 输出“已完成”进入 `DONE`。也不能因为进程退出码为 0 就把 CI、Review 或阶段验收设为通过。新需求或受控契约变更更新基线 revision，只使受影响任务及其后继失效；不影响的分支继续工作。

#### C.3.3 最小数据契约

项目记录具有 `id`、`project_id`、`schema_version`、`created_at`、`updated_at`、`record_version`；配置和容量等 authority 级记录使用对应 scope，不虚构 project_id。更新命令带目标对象的预期版本，冲突返回当前版本，不静默覆盖。

| 对象 | 必需业务字段 |
|---|---|
| Project | 仓库身份、工作区绑定、当前 phase、有效基线、authority mode、隐私同步策略、预算、默认配置组 |
| Task | 目标、role、Task Brief 引用、依赖、输入基线、owned paths、完成条件、输出及关联 PR/VerificationSet、workflow state、阻塞原因、下一步 |
| ProbeObservation / HostSnapshot | 观察范围、简单 basis、checked_at、可选缓存到期及诊断引用；不强制置信等级或账号/健康/effort 验证 |
| ProbePlan（可选） | 额外诊断或主动试调用的检查目标、明确参数、预算与权限；不是预计可用的前置条件 |
| CandidateSet | 筛选条件、允许查询的配置组、有序预计可用项及每项 option_id/config_group、configuration/policy/probe revision、排除原因引用与可选缓存到期 |
| ApprovedFallbackChain | Task/revision、ordered_option_ids、各项不可变组绑定、模型/effort 边界、故障类别、跨组授权、重试/成本上限及来源 CandidateSet |
| LaunchPlan | 已认可链/候选引用、Leader 的选择依据、原始条目快照、具体 native 参数或 CLI argv、执行者、上下文引用、授权范围 |
| ExecutionAttempt | task ID、attempt number、LaunchPlan 摘要、requested model/effort、运行时实际报告值或 UNKNOWN、配置快照、ticket、authority epoch、执行句柄、工作区和结果 |
| PR / VerificationSet | 涉及的 Task 输出/提交、范围、基线、检查集合、证据引用、Review 与集成结果；分别有版本 |
| Evidence | 类型、来源、subject SHA/digest、关联 PR head、base/merge-group 关系、run ID/attempt、检查状态、原始结果位置、有效性判定依据 |
| Checkpoint | 输入基线、代码及产物引用、依赖闭合快照、外部操作游标、持久性等级、恢复前提、资源需求、不可携带项 |
| ExternalOperation | idempotency key、操作类型、确定目标、预期远端版本、准备内容摘要、请求/响应 ID、最后观测结果、重试策略 |
| Decision / Acceptance | 决策内容、范围、主体、权限依据、关联基线或 Candidate digest、时间、撤回/替代关系 |

PR head、CI 实际测试提交、merge-group SHA 和最终合并 SHA 需要分别记录关系；不要用一个 `commit_sha` 承担全部含义。证据有效性取决于它覆盖的输入和当前目标是否相符，不能简单使用“最新一次绿灯”。

### C.4 外部操作、事件和重试

#### C.4.1 Outbox 和对账

例如创建 Review 请求：事务中写入 `operation=PREPARED`，操作目标包含仓库、PR、head SHA、review policy revision。执行后保存评论或请求 ID。若请求已经发送但返回值未落库，恢复时查询该 PR 上与操作标识相符的请求，再把 operation 置为 `CONFIRMED`；不能再次无条件评论。

对于无法查询到确定结果的操作，设为 `UNKNOWN` 并对账。发布、合并、删除等不可轻易重放的操作不得把网络超时直接当成失败。只重试已经证明未发生，或者具有服务端幂等语义的操作。

幂等键应表达逻辑动作，例如 `(project_id, operation_type, subject_id, input_revision)`。同一次动作的网络重试沿用原键；在新 SHA 上重新 Review 使用新键。操作记录与 UI 通知的“已读”状态分开，不能因通知已经显示就认为操作已经完成。

#### C.4.2 事件投递

事件采用至少一次投递，消费者按 event ID 去重。事件只携带引用、摘要和版本，不把完整日志注入 Leader 上下文。每个项目有自己的事件游标和 mailbox；一个项目等待人类验收不应阻塞其他项目消费事件。

推荐事件：`task.ready`、`attempt.completed`、`ci.completed`、`review.completed`、`integration.completed`、`candidate.ready`、`acceptance.recorded`、`operation.unknown`、`resource.changed`、`authority.lost`。

### C.5 兼容 orchestrator.json 的资源配置

#### C.5.1 先固定 legacy 格式的解释

用户原来的 JSON 结构完整保留。它是格式示例，原文 14 个列表项保留为兼容性夹具，其中任何模型名称都不表示目标设备已部署、账号已开通或必须支持。运行时始终读取用户当前文件，不内置该 14 项作为能力清单。程序采用宽松、低成本的可用性预估，再向 Leader 返回预计可用候选。顶层 `codex`、`dsh` 是配置组，不自动等同于模型供应商、计费账号或固定执行器；规范字段与校验边界见 D.10。

| legacy 内容 | 内部解释 |
|---|---|
| 顶层 `codex` | `config_group=codex`；当前 Leader 选择该组时使用其角色候选及上限 |
| `codex.maxConcurrent=8` | 同一 Controller 管理的所有项目和会话中，该配置组已启动且尚未结束的 subagent 总数最多 8 |
| `dsh.maxConcurrent=5` | 相同语义，总数最多 5；不是每个项目各有 5 |
| `pool.test / develop / integrate` | 相应角色的候选输入；列表顺序为默认优先级，程序保留全部原项并记录筛选结果 |
| `harness="codex subagent"` | Leader 可读的原生调用提示；由 Leader 选择当前真实可用的 spawn 工具和参数 |
| `harness="[cmd]agy"` | Leader 可读的命令调用提示；由 Leader 根据实际工具用法产生具体 argv |
| `harness="dsh"` | Leader 根据当前环境理解的调用提示，不要求先登记同名 adapter 才能使用 |
| `model`、`effort` | 用户提供的选择信息；程序保留原值，Leader 将选择落为真实调用参数 |

同一配置组下使用 native 或命令方式都计入该组上限。例如从 codex 组选择 `[cmd]agy` 仍计入 codex 的 8 个名额。每个 option_id 固定绑定原文件中的 config_group，不能为了腾出容量把同一项改称另一组。组上限用于限制并行 subagent 数量、保护执行环境并使工作可跟踪；它不是模型推理请求速率、token 预算或每个项目各自的独立配额。不同组是否共享同一 oMLX 服务或其他物理资源不能根据名字推断；已明确共享的端点使用同一个附加限制，并与各项所属组的额度一起检查。

程序不得直接 eval、拼接 shell 或执行原始 `harness` 字符串。模型与 effort 按当前配置原样保存，不要求内建别名或全量目录。只要条目启用且结构合法，目标模型出现在已知列表、存在适用鉴权信息/API key、Host 暴露对应执行能力三者任一成立，即可预计可用；没有近期明确负面条件时，不增加账号有效性、健康、effort 支持或真实成功等先验门槛。

#### C.5.2 宽松的低成本可用性预估

默认规则采用 OR，不要求多种证据同时满足；legacy 没有启用字段时按启用处理：

```text
结构合法且启用
AND 没有仍适用的近期明确负面结果或 cooldown
AND (MODEL_LISTED OR CREDENTIAL_PRESENT OR HOST_EXPOSED)
=> EXPECTED_AVAILABLE
```

| 任一正面信号 | 默认判断 |
|---|---|
| dsh 所用端点的 `/models` 或已知模型列表包含目标 | 预计可用；不再验证模型是否已加载、effort、健康或一次真实调用 |
| 找到适用于该执行路径的鉴权信息/API key | 预计可用；不先联网验证有效期、账号权限、余额或模型访问权 |
| 当前 Host 暴露对应 native/工具能力 | 预计可用；不要求程序掌握完整模型目录或先完成一次真实执行 |

凭据存在不等于凭据有效，模型列出不等于调用必然成功；这里接受这种预测误差，真实错误交给已有的有界 fallback 流程处理。检查只记录适用凭据存在及其配置引用，不输出凭据值；无关服务的 key 不作为该路径的依据。结构合法只指配置可读取、字段满足 D.10、调用提示可作为计划输入，不等于 Leader 已准备好可执行 native 参数或 argv。

`/models` 没列出目标、该低成本查询暂时不可达或没有独立健康证明，都不会否定 OR 中其他正面信号；存在适用 key 或 Host 暴露时仍可预计可用。实际认证或模型调用明确报告资源类故障时才按相应负面处理，不能把一次模型列表读取失败扩成严格健康门禁。

`ProbeAdapter` 保留为轻量检查扩展点：查询已知模型列表、检查凭据配置存在、接收 Host 暴露信息、读取近期调用失败即可。它不需要验证账号、健康、effort 或完整能力矩阵。Host/Leader 可通过 `resources.observe_host` 提交简单的来源、适用范围和 checked_at；不要求先制作严格能力证明。未知 CLI 也不必先完成复杂 ProbePlan：只要有上述任一依据即可进入预计可用列表，具体 argv 由 Leader 在 LaunchPlan 阶段形成。原始 harness 字符串始终不直接执行。

最小输出为 `availability`、`basis`、`checked_at`；basis 例如 MODEL_LISTED、CREDENTIAL_PRESENT、HOST_EXPOSED。可选 expires_at 或缓存 TTL 用于减少重复读取，不强制置信等级、精确成功概率、认证验证结果或健康证明。没有这三类依据且也无明确失败时为 UNKNOWN；正常视图仍只输出 EXPECTED_AVAILABLE，诊断保留其他项及原因。

| 状态 | 语义与恢复 |
|---|---|
| `EXPECTED_AVAILABLE` | 满足一个低成本正面信号；允许出现预测误差 |
| `UNKNOWN` | 没有足够的简单依据；可补充模型列表、凭据存在或 Host 信息，不强制真实探针 |
| `UNAVAILABLE` | 禁用、无效条目，或仍适用的近期明确资源/调用类失败；诊断给出重新检查/配置变更路径 |
| `COOLDOWN` | 近期临时失败/限流，退避期内不再自动选择；记录 retry_at |

近期明确负面和未结束的 cooldown 优先于泛化正面信号。例如同一凭据刚返回拒绝，不能因 key 仍存在马上重新设为预计可用。负面作用域绑定相应条目/执行路径与凭据配置版本，按凭据或相关配置改变、明确重新检查/重试请求或退避到期解除，再应用宽松 OR 规则。普通重复读取“key 还在”不能立即清除刚产生的失败；对暂时失败可在退避到期后重新预计可用，不额外要求真实调用证明。重试仍受链的总次数和预算约束。

默认检查只进行低成本读取，使用短超时、简单缓存和同路径请求合并。`resources.probe` / ProbePlan 降为可选诊断，不是正常候选前置步骤。主动推理探针默认关闭；若单独启用，仍须有预算、有并发上限并占适用准入容量，不能额外压垮 oMLX。第一版无需为了预估准确性构建复杂探针平台。

#### C.5.3 原生 subagent 与独立 Worker

每次计划需说明生命周期是 `SESSION_BOUND` 还是 `DAEMON_MANAGED`。前者的生命周期受 Harness 控制，只有已有接口说明或实际能力验证确认其能在父 turn 结束后继续运行并取回结果，才能承诺“Leader 交出 turn，任务继续”。否则清楚标记会话依赖，或由 Leader 改选已授权的独立 Worker 调用。该能力检查针对父子会话生命周期，不要求建立模型目录。

原生 subagent 的句柄不能跨设备携带为可恢复进程。迁移时保存其可定位输出和检查点；新设备重新创建 attempt。只有 adapter 明确提供可验证的远端恢复能力，才允许复用原执行。

#### C.5.4 有序 CandidateSet 与 LaunchPlan

Leader 提出任务相关条件，例如 role、配置组、需要的生命周期/工具能力、允许的执行位置和明确的模型/effort 选择约束。默认只查询一组；明确资源策略允许跨组时，可查询获准组集合并按组报告容量。程序热读当前 pool，按上述宽松 OR 规则估计，只在正常视图输出 EXPECTED_AVAILABLE 项；被排除项在诊断中保留原因。模型/effort 选择约束用于任务匹配，不额外要求预先证明后端支持它们。容量已满单独报告为等待条件，不把资源误标成不可用。

默认顺序沿用 role pool。程序先形成符合当前任务筛选条件且 EXPECTED_AVAILABLE 的有序 `CandidateSet`，保存筛选条件、候选快照、`configuration_revision`、`policy_revision`、`probe_revision`，可选择缓存到期时间。policy revision 跟踪筛选/授权/fallback 规则，不意味着默认使用严格组合证据。Leader 再针对具体 Task 筛选子集、说明重排依据，通过 `launch.plan_chain` 固定 task-bound `ApprovedFallbackChain`。这一步使用已有项目委派授权，不额外要求每次人工批准。该链的模型、effort、顺序及重试边界是本次执行允许的范围，程序只能在其中 fallback。

probe revision 绑定本次候选相关观察，避免无关项目的一次读取使全部候选无意义失效。资源项统一使用 option_id，链使用 ordered_option_ids；归一化身份完全遵循 D.10，不以 source pointer、原文件 hash 或包装格式定义身份。legacy 升级包络只改变路径时 option_id 不变，排序移动也不变。source schemaVersion、配置内容 revision 和归一化语义摘要分别记录。后来新增到 pool 的模型、改变的 effort 或新的排序不能静默扩展/重排已认可链；需要 Leader 固定新链，程序不得为提高测试通过率扩大模型等级范围。

调度协议为：

1. `resources.candidates` 读取当前配置、复用或刷新观察、返回有序预计可用候选、容量和可用的 fallback policy。Leader 可用 `resources.diagnose` 查询排除原因；没有预计可用候选时返回明确等待/诊断信息，不偷偷把 UNKNOWN 放回正常列表。
2. Leader 固定 ApprovedFallbackChain，然后为下一项提交不可变 `LaunchPlan`，包含链/候选引用、project/task/revision、原条目快照、选择依据、具体 native 参数或 CLI argv、上下文及授权。必要时为后续候选预先提交调用计划。程序不会仅凭可读 harness 提示自动生成陌生命令。
3. Controller 在 `launch.prepare` 及紧邻实际启动的 `launch.begin` 重新检查当前配置、候选估计有效性、链的授权边界、任务/权限及并发。版本改变时重新计算资格并记录复核结果；候选已移除或不满足当前约束则拒绝新启动。可用但没容量时排队，不能用 fallback 绕过上限。
4. native 仍由 Leader 实际 spawn 后 `launch.bind`；CLI 可由 Runner 按具体 argv 启动。只有已确认结束才归还 subagent 名额。程序保存请求模型/effort 和实际参数；运行时未报告实际值时记录 UNKNOWN。
5. 失败分类后由程序决定是否满足已授权 fallback 条件，并返回下一步。每次实际替代均形成新的 LaunchPlan / attempt；如果缺少新候选的具体调用参数，交回 Leader 完成计划，不假装 Controller 可以直接调用所有 native 工具。

所有受控启动都经过 ticket。native 的实际 spawn 仍由 Harness 执行，保证边界是遵守协议的调用。`launch.begin` 是启动决定的线性化点；在此之后才加载的新配置不能撤销已经开始的启动，但必须影响下一次启动和下一次 fallback。

候选预计可用与 LaunchPlan 可执行资格分开：前者可以只依据模型列表、凭据存在或 Host 暴露；后者才检查 Leader 是否提供具体合法调用参数、操作权限、任务版本、authority 和容量。缺少具体 argv 时返回待补计划，不把该资源自动改成不可用；资源真实认证失败则保存负面并按链处理。

#### C.5.5 有界 fallback 与失败分类

ApprovedFallbackChain 的 policy 明确允许的故障类别、最大总尝试数、同候选重试次数、退避和截止时间。默认最多依次尝试链内每个候选一次；任何额外重试需受同一预算约束。`launch.next_fallback` 只在前次结果和终止依据确定后返回链内下一项，重新核验当前三个 revision 并记录跳过项的原因。已失败候选按错误范围进入 UNAVAILABLE 或 COOLDOWN，同一端点故障可以作用于该端点相关项，但不能无依据影响所有模型。

| 失败类型 | 是否可以自动推进已授权的下一候选 |
|---|---|
| 明确未创建执行的启动失败、模型/effort 不支持、资源登录过期、端点不可达、限流/临时服务错误 | 可以，先更新可用性与退避；不得尝试绕过被拒绝的项目授权 |
| 达到配置组并发上限、额外端点并发上限 | 不是资源故障，正常排队；不能仅因容量不足进入下一组或把同项改名到另一组 |
| 业务代码测试失败、Oracle 失败、验收失败、Review 发现业务缺陷 | 不属于资源 fallback；交 Test/Develop/Leader 原职责处理 |
| 命令非零退出但原因不明、工具超时但可能已启动 | 不直接 fallback；先诊断，若存在执行则先确认结束并保存可复用输出 |
| 权限策略拒绝、任务版本或输入基线变化、用户取消 | 停止该链，重新决策；不能通过换模型规避 |

自动 fallback 不得循环更换模型直到测试 PASS。对于资源中断留下的部分代码，先保存结果并明确继续/重做的输入，再开始新 attempt，不能两次执行同时修改同一工作区。任意启动结果不确定时，先查证旧 job 已结束或已确定从未启动，再开始下一项；超时本身不是释放名额的依据。

默认链为单组且 `allow_cross_group=false`。资源策略明确允许相应组组合、Leader 又在 ApprovedFallbackChain 中认可具体跨组顺序时，可表达 agy → dsh 等调用方式的优先链；实际 option_id 与模型取自用户当前配置，不以示例模型或固定数组位置推断部署缺口。每项必须存在于原组的相应角色 pool，固定合法 config_group；不可凭空复制条目、改变归属或扩额度。只有前项发生已确认资源/调用类故障，且旧执行已结束或确定未启动时，才允许按认可顺序进入下一组。

跨组每一跳按目标项真实组和所有适用共享端点限制原子预留，仍检查 task/authority/预算。组或端点容量已满只排队，不能作为进入下一组的理由；即使已获跨组授权也一样。跨组 policy、绑定或原 pool 项被移除后，下一跳必须停止或重规划。链耗尽时返回失败/等待摘要，不扩展到未授权模型或 UNKNOWN 项。UNKNOWN 试调用仍是显式诊断动作，受探针预算和并发限制，不是默认链末项。

跨组决策记录必须引用已确认资源/调用故障及原执行终止依据。列表项被过滤、证据过期为 UNKNOWN、配置移除或容量不足，本身都不能充当这一故障依据；没有依据时等待、刷新或让 Leader 重新规划。

### C.6 多项目公平调度与资源租约

#### C.6.1 分层约束

默认约束为本次 option_id 所属配置组的 `maxConcurrent`；跨组链每次实际启动使用目标项不可变的原组绑定。operator 可增加项目上限、端点上限等更严格限制；已知跨组共享端点要使用相同限制 ID。工作区和集成写入的独占条件单独校验。所有适用条件通过后在一个短事务中一次性预留，避免先占一部分再等待另一部分。没有配置的账号池或模型池不应成为启动前提；对未声明的共享关系也不能声称已做全端点总量保证。

建议第一版使用“项目轮询 + 项目内优先级”：从已经提交有效 LaunchPlan 的队列中选择，项目内优先关键依赖和等待较久的请求。Controller 决定哪个合格请求先获名额，并在 ApprovedFallbackChain 与故障规则内提出下一候选；不另行创造模型/effort 选择。允许空闲额度被其他项目使用；后来项目加入后对新启动恢复公平分配，不强行中断已有 subagent。等待时间应有 aging，暂不能满足额外端点条件的队首请求不阻塞其他可运行请求。

容量报告分别给出确认活跃数、未知但可能仍活跃数、预留数和队列长度。准入公式为 `available = maxConcurrent - confirmed_active - unknown_active - reserved`，下限为零。队列长度不扣名额；预留包括启动预留和明确的真实探针预留，在真正 spawn 前防止多个 Leader 同时抢到最后一个名额，不应展示成已经启动的 subagent。

Native 启动在实际 spawn 之前必须以 ticket 调用 `launch.begin`，写入启动意图和关联 ID；spawn 返回后执行 `launch.bind`。尚未开始执行且可以确认未被使用的预留可以超时释放；已经开始 dispatch、但缺少绑定结果的 ticket 不能仅凭超时释放，应作为可能活跃执行对账。若 Harness 无法查证该执行是否创建，则保留未知占用，等待 Leader/operator 查证或关闭原执行。CLI Runner 同样在启动前落启动记录，恢复时对账实际进程，避免启动后尚未保存 PID 就再次启动。

#### C.6.2 哪些等待仍占 subagent 名额

| 状态 | 是否计入该配置组的 subagent 上限 |
|---|---|
| 已启动，正在生成代码或诊断 | 是 |
| 已启动，等待输入、权限或登录 | 是；`WAITING_INPUT` 不是结束 |
| 已暂停、挂起、空闲，但没有确认关闭 | 是 |
| 已提交结果，但原生句柄/执行进程仍存活 | 是 |
| 心跳丢失或运行结果未知，仍可能活跃 | 是，单独显示未知占用 |
| 仅入队，尚未预留或启动 | 否 |
| 启动预留已获得，尚未启动 | 不算已启动数，但暂占准入容量 |
| Controller 独立等待 CI、Review Bot、MQ 或用户验收 | 否；这些后台 job 本身不是 subagent |
| 一个 subagent 保持存活并自行轮询 CI | 是；建议结束该 subagent，由 Controller 接管等待 |
| 运行已被确认结束、失败或取消完成 | 否；发出取消请求但未结束仍计入 |
| 读取状态或从已有数据生成机器报告 | 否 |

项目进入等待或暂停状态不会自动释放存活 subagent 的名额。要让等待 CI 或验收不占名额，应在保存输出后真正结束对应执行。前台人类 Leader 会话本身不是被创建的 subagent；后台 Leader 决策 job 是可选增强，不是使用原始配置的必需角色。若启用它且通过创建 subagent 实现，同样需要明确选择配置组、申请 ticket 并计入该组上限，不获得隐形无限额度。

判断结束依据 Harness 的真实生命周期语义。若当前运行已进入终态且不会自行继续，保留历史会话 ID 或以后可再次 follow-up 并不单独占名额；重新激活一次执行需要新的有效 ticket。仅挂起、等输入或仍可自行继续的执行不能借“已保存会话”名义释放名额。

“租约过期”不等于“原进程已经退出”。心跳丢失先标记 `SUSPECT` 生命周期状况，由进程管理或 Harness 能力对账并取消/回收。资源持有记录可以跨执行期存在，数据库锁仅在创建、续期、回收时短暂存在；不能等待 Agent 或 CI 时持有数据库锁。

#### C.6.3 配置热更新

文件 watcher 用于及时提示变化；每次候选查询、`launch.prepare`、`launch.begin` 和下一次 fallback 都执行配置刷新屏障，以实际文件摘要校验当前版本，不能只依赖 watcher 没漏事件。读取时使用原子读取/稳定文件校验，验证 JSON 结构、角色字段及正整数上限；成功后原子替换活动 snapshot，失败保留 last-good 并报告失败来源与时间。没有任何有效快照时禁止调度；已有 last-good 时按其运行并清楚标记配置未采纳，避免半写文件让全部项目停摆。校验不要求每个模型先在目录中注册。

新条目进入下一轮估计，删除或内容变化使对应旧候选禁止后续启动。仅调整数组顺序改变下一次 CandidateSet 的默认顺序，不重复生成同内容的模型身份。每次启动和 fallback 都核对 configuration/policy/probe revision；旧集合重估后生成新 CandidateSet，但既有 ApprovedFallbackChain 只重验其原子集，不能静默扩展或重排。新增候选或变更模型/effort 需 Leader 固定新链并提供明确计划。运行中的 attempt 保留原快照和计划，默认允许结束，不在中途换模型或 effort。

降低上限时冻结新启动；未 begin 的旧预留重新检查，必要时撤销为排队，不能凭旧 ticket 穿透新上限。已 begin 的启动属于在途执行，按其真实/未知生命周期继续计数；既有 Worker 默认不被杀死，等数量自然降低。紧急停止单独授权处理。配置解析失败不是某个候选不可用，不应因此展开模型 fallback。

保证范围是同一 Controller 内遵守 ticket 协议的调用。绕开 Controller 的原生调用、外部自行运行的进程和断网的其他设备不在严格计数范围内。多设备共享同一 oMLX 服务或账号时，第一版可由 operator 预先给设备分配保守额度；动态的全设备共享限制需要可选协调服务。不同设备可以并行处理不同项目，但两个各设 8 的 Controller 不能声称合计仍不超过 8。同一项目的 active-active 执行不在第一版支持范围内。

### C.7 检查点与恢复策略

#### C.7.1 检查点种类

| 类型 | 保存内容 | 可承诺的恢复范围 |
|---|---|---|
| 任务 WIP | 分支提交或完整 patch、输入基线、输出摘要、下一步 | 任务局部恢复；需重新验证 |
| 基线检查点 | 已确认需求、Specs、Contracts、任务 DAG | 重新开展实现 |
| 集成检查点 | phase 提交、已集成任务、有效证据及外部操作记录 | 从可靠集成源码继续 |
| Candidate 检查点 | 代码来源、安装包 digest、构建与验收记录 | 原产物仍可取回时继续验收或晋升 |
| Release 检查点 | Tag、Release ID、资产摘要、发布结果 | 发布事实对账及报告补全 |

每个检查点标记可用性：`LOCAL_ONLY`、`EXPORTED_PRIVATE`、`REMOTE_RECONSTRUCTIBLE`。在本机存在不意味着新设备可以获取。

一个可用于恢复的检查点必须依赖闭合：它依赖的文档 revision、代码提交、必要数据和产物可以取得，或者有明确可重建步骤。不能只找时间最新的一条 `DONE`；它可能依赖已经遗失的本地契约或私有测试数据。

#### C.7.2 选择恢复点

恢复程序先盘点当前可用信息，再求可恢复的 DAG frontier：保留有独立证据支持的已完成任务及全部必要前置依赖；对缺失引用、输入版本不明或副作用不确定的任务撤销“可复用”资格，必要时连同受影响下游重新执行。

默认采用保守恢复：优先使用已验证、依赖闭合的集成检查点；如果只缺个别独立分支的局部工作，可以保留其他分支的成果。输出恢复报告，列出保留、重新执行、隔离和无法恢复的工作及原因。

“丢弃”是退出当前执行计划、隔离不可靠的本地残留及不把旧推理上下文注入新 Agent。旧 attempt 日志和可取回产物保留供审计；不要自动删除远端 PR 或重写已合并历史。新任务在干净工作区中从选定提交开始。

#### C.7.3 三种恢复方式

**同设备恢复。** 读取 SQLite 和检查点，对账本机进程及 GitHub；没有丢失且仍可验证的执行可以重新关联。未知执行先隔离，不能重复启动。

**计划跨设备交接。** 停止该项目新调度 → 等待或取消 Worker → 保存任务输出 → 对账未完成外部操作 → 生成一致性导出 → 旧 authority 进入 `RELINQUISHED` → 新设备导入、重绑路径与资源、对账远端 → 获取新 authority 后继续。只暂停正在交接的项目，其他项目继续。

**旧设备失联，只有 GitHub。** 从仓库文档、PR、Actions、Candidate/Release 清单重建可证实事实。私有模型配置、机器路径、尚未上传的代码和本地验收记录不能凭空恢复。选择可用检查点并声明损失；旧 authority 尚未被可靠停止/隔离时，新环境只做读取、恢复规划和隔离本地工作，不向同一项目执行远端写操作。

#### C.7.4 私有迁移包

迁移包是用户主动选择传输的本地加密文件，不自动上传 GitHub。默认包含选定项目的状态快照、必要文档与代码对象或 patch、检查点清单、操作记录、上下文摘要、资源配置的可选副本和文件摘要。默认不包含凭据、原始完整聊天记录、其他项目数据和可再生缓存。

导出需要生成一致性快照。SQLite 提供 Online Backup API / `VACUUM INTO` 等方式创建活动数据库的一致副本，不应直接复制仍在写入的数据库主文件。[S2] 若导出单个项目，应通过固定读快照导出对应记录及内容哈希，防止把其他项目数据一并带走。

导入先检查 schema、内容摘要和路径清单，再写入目标命名空间。旧设备绝对路径只作提示，不能直接执行。资源配置可供比较，由 Leader 根据新环境重新判断调用方案；程序检查实际执行接口、权限、路径及容量。无需把所有模型重新登记到目录；实际执行不支持原请求时明确记录失败并重新选择。

加密密钥由用户通过独立渠道传递或从目标设备可访问的安全存储取得。工具不能把密钥写进迁移包本身，也不能在报告中输出密钥。

### C.8 Authority 与跨设备双主边界

#### C.8.1 第一版的真实保证

第一版支持本机强制单活调度与计划交接；跨设备首先采用协作单活。`authority_id`、`epoch`、本地 lease 能防止旧会话继续调用同一 daemon，不能强制阻止另一台机器持有的旧 token 直接操作 GitHub。

因此，迁移前需要确认旧 Worker 已停止，旧 Controller 不再调度或提交项目操作。若所有写操作都经旧 Controller 代理且它已确认交接，可沿用既有 GitHub App 安装；若原始 token 曾下发给 Worker，要处理仍有效的凭据和运行中的进程。仅等待本地租约过期不能证明远端写能力已经消失。

失联强制接管必须先取得可验证的独占写条件，例如恢复并停用旧执行器，或完成相应凭据撤销/轮换、确认旧端无法继续签发写 token，并对账所有在途操作。程序可协助这些动作；如果无法验证，保持 `RECOVERY_READ_ONLY`，不要自动把“旧端很久没有心跳”当成安全接管。

#### C.8.2 可选 GitHub 协作所有权记录

若允许极少量调度元数据上云，可以在独立控制分支记录 `project_id`、`authority_id`、epoch、handoff 状态及过期时间，不包含模型配置、机器绝对路径或秘密。更新使用带预期 head 的原子操作，例如 GitHub GraphQL `createCommitOnBranch` 的 `expectedHeadOid`，而不是先 GET 后无条件 PATCH。[S3]

该记录能够检测正常的双重接管与协调交接。它不是所有 GitHub API 的事务锁：检查所有权之后，旧进程仍可能在新 owner 获得权利时发送合并或 Release 请求。GitHub 的这些请求不会统一验证自定义 epoch。不要宣称一个远端 lease 文件已经提供强 fencing。

后续如需在旧设备失联时全自动强制接管，可引入持有所有写凭据的常在线 broker。所有外部写操作先由 broker 验证 authority，再串行处理接管屏障和在途请求；Agent 与旧设备不保留可绕过 broker 的写凭据。该 broker 可位于用户自管设备或服务中，不是第一版必须依赖的公网云服务。

### C.9 提供给 Leader 的恢复上下文

程序生成短的 `Resume Brief`，包含：当前目标与基线、有效决策、任务 DAG 的可运行边界、已验证成果引用、当前阻塞、预算余量、选择的恢复点、丢弃/隔离清单及下一步允许的动作。

原始日志、历史失败推理和旧会话全文只作为按需引用，不默认重新灌入 Leader。恢复后新建干净执行上下文，保留可验证事实和必要决策。这实现用户要求的“宁可从可靠检查点重做部分工作，也不要继承无法确认的烂摊子”。

### C.10 必须覆盖的验收场景

| 编号 | 场景 | 通过条件 |
|---|---|---|
| SR-01 | 两个项目同时从 codex 组提交 12 个 LaunchPlan | 受控活跃 subagent 合计不超过 8；两个项目都获得推进机会 |
| SR-02 | codex 组中选择 `[cmd]agy` | 占该组一个名额；只有 operator 明确配置附加端点上限时再检查它 |
| SR-03 | 项目 A 的 subagent 均已结束并等待人工验收，项目 B 有可执行计划 | A 不占 subagent 名额；B 正常推进 |
| SR-04 | 两个 Leader 会话同时认领同一任务 | 只有一个获得有效 attempt；另一个返回版本或租约冲突 |
| SR-05 | 一个计划需同时满足配置组与可选端点上限 | 一次性全获或全不获，不出现永久 hold-and-wait |
| SR-06 | Worker 失联但进程仍活跃 | 不直接回收并重复发起；先对账或隔离 |
| SR-07 | 程序没有模型别名目录，但 Host 暴露对应调用能力 | 仅凭该信号即可 EXPECTED_AVAILABLE，不强制补全目录或真实调用证明 |
| SR-08 | 原生 subagent 不支持脱离父 turn | 能力检查拒绝后台承诺；使用可用 adapter 或明确等待 |
| SR-09 | 减小配置并发上限 | 不静默取消运行任务，新任务按新上限等待 |
| SR-10 | orchestrator.json 热更新为非法格式 | 保留上一有效 snapshot，报告校验错误 |
| SR-11 | Review 评论已发出，Controller 在落库前崩溃 | 恢复查询原请求，不重复触发 |
| SR-12 | Release 已发布，Controller 本地仍显示 DISPATCHED | 对账补记事实，不再次发布或回滚 Release |
| SR-13 | 新提交出现但旧 CI / Review 仍是 PASS | 旧证据不能让新版本通过门禁 |
| SR-14 | 任务看似完成，但其本地契约丢失 | 恢复器检测依赖不闭合，回退或重新建立任务输入 |
| SR-15 | 计划迁移项目 A，项目 B 仍运行 | 只暂停 A；B 的调度、进程和状态不受影响 |
| SR-16 | 导出时其他项目正在写数据库 | 导出项目快照一致且不含其他项目内容 |
| SR-17 | 新设备路径、调用能力与旧设备不同 | Leader 重定调用方案，程序重绑并检查执行条件；不直接执行旧绝对路径 |
| SR-18 | 旧设备失联且可能仍有有效写 token | 新端进入 RECOVERY_READ_ONLY；不声称本地 epoch 已完成隔离 |
| SR-19 | 从 GitHub 重建，只剩已集成源码，WIP 丢失 | 保留真实合并，从可用检查点重做缺失任务，并给出损失报告 |
| SR-20 | 同一仓库两个项目共享 phase/main 目标 | 集成操作使用共享目标锁，避免互相覆盖 |
| SR-21 | 两个设备同时消费同一账号且未配置跨机配额 | 明确标记没有全设备总量保证，不把两个本地上限当全局保证 |
| SR-22 | 仅迁移包中有用户验收，GitHub 没有 | 有可验证授权记录时复用；记录缺失则重新验收，不猜测通过 |
| SR-23 | subagent 进入 WAITING_INPUT、挂起或项目暂停 | 未确认结束前持续计数，不能因非推理状态释放名额 |
| SR-24 | 两个 Leader 争取最后一个名额，胜者在 native spawn 后 bind 前失联 | 仅一张有效预留；未知执行保守占用并对账，不能自动超时再 spawn |
| SR-25 | 真正调用返回模型或 effort 不支持 | 保存原始请求与错误，更新该候选可用性；仅在已授权有序链内选择下一项并生成新计划，不伪造实际模型 |
| SR-26 | 原配置只有 test/develop/integrate，没有后台 Leader 资源 | 前台 Leader 及确定性后台推进正常运行，不要求为可选后台 Leader 另建强制目录 |
| SR-27 | Controller 只等待 CI，但另有 subagent 存活轮询 CI | 前者不计，后者仍计；按真实执行生命周期而非任务展示状态计数 |
| SR-28 | dsh 的 `/models` 列出目标模型，无健康/认证/effort 验证 | 条目合法启用且无近期负面时，直接 EXPECTED_AVAILABLE，basis 为 MODEL_LISTED |
| SR-29 | 部分候选为 UNKNOWN/UNAVAILABLE/COOLDOWN | 正常视图只返回 EXPECTED_AVAILABLE；诊断展示全部排除原因与复查/退避条件 |
| SR-30 | 凭据配置改变或负面退避期结束 | 按新配置/重新检查清除相应负面，再按宽松 OR 规则估计，不强制账号验证 |
| SR-31 | 多项目同时查询，要求对同一端点执行真实调用探针 | 合并重复检查；主动探针受单独预算和准入容量限制，不额外无界占用 oMLX |
| SR-32 | 第一个预计可用候选明确发生资源故障并已结束 | 按授权顺序和重试上限推进下一项；新 attempt 可追溯旧失败及三个 revision |
| SR-33 | 业务 test/Oracle 失败而模型调用正常完成 | 按 Test/Develop/Leader 责任返工，不循环换模型直到 PASS |
| SR-34 | 候选已预留，但在 begin 前被有效配置移除 | 旧 ticket 不能启动该项；重算候选链并保留原因 |
| SR-35 | pool 顺序变化、新增项或降低 maxConcurrent | 下一次查询/启动/fallback 使用当前有效 revision；不扩大授权，降限冻结新发而不杀现有 Worker |
| SR-36 | codex 组已满，其他组有容量，链已显式允许跨组 | 容量不足仍不触发跨组 fallback；按当前项组绑定与共享限制排队 |
| SR-37 | 原生 spawn 超时，尚不确定是否启动，下一候选可用 | 先查证旧执行终止或从未启动；不立即 fallback 形成双执行 |
| SR-38 | CandidateSet 已无预计可用项，仍有 UNKNOWN 项 | 返回诊断/等待；只有显式受控试调用才可测试 UNKNOWN，不当默认链末项 |
| SR-39 | 首次使用陌生 CLI，已找到适用 API key，尚未完成 argv | 正常候选视图预计可用；Leader 在 LaunchPlan 阶段补 argv，不以复杂 ProbePlan 为前置 |
| SR-40 | 禁用真实推理探针，只有任一低成本正面信号 | 返回 EXPECTED_AVAILABLE 及 basis/checked_at，不要求组合证据或置信等级 |
| SR-41 | Leader 已认可任务链，pool 随后新增模型或改变 effort/顺序 | 新候选视图反映变化；既有链不静默扩大等级或重排，须 Leader 明确固定新链 |
| SR-42 | 明确资源策略及任务链允许 agy → dsh，agy 发生已确认资源故障 | 旧执行结束后按链进入 dsh 项，验证其仍在原角色 pool，按真实组与共享端点限额预留 |
| SR-43 | 资源策略或任务链任一未授权跨组，或者同项被改称另一组 | 拒绝跨组启动/改名，默认 allow_cross_group=false 生效 |
| SR-44 | 同一 oMLX 端点被两个组引用，已配置共同端点限制 | 两组总启动同时受同一端点限制，fallback 不获得第二份端点额度 |
| SR-45 | pool 重排、两个组出现同显示模型、legacy 升级包络 | option_id 按 D.10 归一化语义保持身份；仅改 source pointer/包装不换身份，组绑定可追溯 |
| SR-46 | API key 存在但实际已失效，执行时认证失败 | 预估允许出现该误差；记录近期负面，再按有界资源 fallback 处理，不把 key 存在当有效认证 |
| SR-47 | 同一 key 刚失败，下一次读取仍发现该 key | 负面/cooldown 压过 CREDENTIAL_PRESENT；普通重复读取不能立刻重置失败 |
| SR-48 | effort 未预先验证，实际调用返回不支持 | 预估不因此提前阻塞；真实失败更新负面并按允许链处理，不静默换档 |
| SR-49 | 用原文 14 项运行格式兼容测试，但机器未部署这些模型 | 14 项只验证结构兼容，不生成“已安装”结论，也不据此宣称真实角色池有硬缺口 |
| SR-50 | `/models` 暂时不可达或未列目标，但找到适用 key | 不加健康门槛，仍可 CREDENTIAL_PRESENT → EXPECTED_AVAILABLE；近期真实调用负面除外 |

### C.11 来源与实现边界

S1. SQLite 官方 WAL 文档：同机共享、读写并行、单 writer、网络文件系统限制。https://www.sqlite.org/wal.html （核查日期：2026-11-30）

S2. SQLite 官方 Backup API：在线一致性快照，以及 `VACUUM INTO` 等选择。https://www.sqlite.org/backup.html （核查日期：2026-11-30）

S3. GitHub 官方 GraphQL Commits：`CreateCommitOnBranchInput.expectedHeadOid` 指定提交前的预期 branch head。https://docs.github.com/en/graphql/reference/commits （核查日期：2026-11-30）

S4. GitHub REST Git refs：`force` 控制是否允许非 fast-forward；文档未提供一个适用于全部 GitHub 副作用的自定义 authority epoch 条件。https://docs.github.com/en/rest/git/refs （核查日期：2026-11-30）。跨设备 fencing 边界是基于该 API 能力和执行时序得出的系统设计结论。

## D. 配置、数据结构与接口契约

### D.1 文件与发布布局

| 位置 | 所有者与用途 |
|---|---|
| Skill 安装目录 | 发行包只读内容：入口、common、roles、procedures、模板、CLI shim；不写项目状态 |
| `~/.agent/resources/orchestrator.json` | 用户原有资源文件，兼容读取；升级必须显式预览和备份 |
| `~/.agent/delivery/config.json` | 本机 Controller/adapter/权限/隐私/资源映射 |
| `~/.agent/delivery/state.sqlite` | 本机多项目状态、资源池及 outbox |
| `~/.agent/delivery/projects/<project_id>/objects/` | 以摘要命名的不可变上下文/结果/报告/检查点内容 |
| `~/.agent/delivery/projects/<project_id>/worktrees/` | 任务隔离 checkout；也可由本机绑定指向用户选择位置 |
| `~/.agent/delivery/projects/<project_id>/logs/` | 滚动日志；证据引用不能指向会被清理的唯一副本 |
| `~/.agent/delivery/exports/` | 用户主动创建的加密迁移包 |
| 项目仓库 `.delivery/project.json` | 非敏感 project/repo 身份及文档索引；可选不上传模式用其他可恢复引用 |
| 项目仓库 `docs/delivery/` | 按项目同步策略保存交付证据、契约和报告；已有文档路径可复用 |
| 项目仓库 `docs/specs/{spike,official,superseded}/` | 参考 profile 的规格布局；实际项目可选择路径和模板适配器 |
| 项目仓库的局部 AGENTS、SDD、模板 | 适用路径、格式/适配器版本与内容修订进入 Task Brief；旧附件路径仅作参考，见 H |

单个项目导出不能携带其他项目的数据。发布产物不是 Controller 的一般缓存，清理前检查 Candidate/Release 引用及保留期。

### D.2 原配置、可用性估计与热加载（v1.0）

`~/.agent/resources/orchestrator.json` 原格式直接作为输入。程序用宽松、低成本的规则初筛，正常接口返回预计可用项；Leader 结合任务筛选和排序，再固定执行链。独立配置 Schema、归一化及版本兼容以 D.10 为准，本节只定义行为。

用户给出的模型名称和原文 14 个列表项全部是格式示例，保留为兼容夹具，不表示真实部署、已购买能力或必须存在的角色资源。运行时读取用户当前文件，不把示例清单写成后端能力事实，也不根据示例与其他文档的模型差异判定部署硬缺口。

| 原字段 | 第一版含义 |
|---|---|
| 顶层 `codex/dsh` | 配置组；不自动等同于模型供应商、执行器或计费账号 |
| `codex.maxConcurrent: 8` | 同一 Controller 所有项目和会话中，该组已启动且尚未结束的 subagent 合计上限为 8 |
| `dsh.maxConcurrent: 5` | 相同语义，上限为 5；不是每个项目各有 5 |
| `pool.test/develop/integrate` | 各角色候选输入；原列表顺序为默认优先级 |
| `model` / `effort` | 用户给定的语义选择信息，保留原值；具体调用参数由 Leader 根据真实工具确定 |
| `harness: "codex subagent"` | native 调用提示，Leader/Host 关联当前真实 spawn 工具和能力观察 |
| `harness: "[cmd]agy"` 或 `"dsh"` | 执行路径提示，不能 eval 或当 shell 字符串执行；程序不猜未知 CLI 的参数 |

同组 native 与命令方式都计入该组上限。例如 codex 组选出的 agy 命令仍消耗 codex 名额。每个 option_id 固定绑定原文件中所属 config_group，不能为了容量改名归到另一组。默认不要求额外账号池；operator 可增加 oMLX 端点等更严格限制。已知跨组共享端点使用同一个限制 ID。忙、排队和剩余并发为零单列，不等于模型不可用；即使明确允许跨组链，满额也不能作为跨组 fallback 原因。

#### 默认宽松 OR 规则

在条目启用且结构符合 D.10 的前提下，任一简单正面信号即可 EXPECTED_AVAILABLE；legacy 无启用开关时按启用处理：

```text
MODEL_LISTED OR CREDENTIAL_PRESENT OR HOST_EXPOSED
```

| 正面信号 | 足以产生的预计 |
|---|---|
| dsh 使用的 `/models` 或已知列表包含目标模型 | 预计可用，不再检查模型是否加载、健康、effort 或真实成功 |
| 发现适用于该执行路径的鉴权信息/API key | 默认预计可用，不先验证账号、有效期、余额或模型授权 |
| Host 暴露对应 native/工具能力 | 预计可用，不要求程序有全量目录或真实调用记录 |

凭据存在不等于有效，用户接受该预测误差，真实失败交由有界 fallback 处理。只记录凭据存在与配置引用，不输出秘密；无关服务的 key 不能用于该路径。`/models` 未列出目标、查询暂时不可达或没有额外健康证明，不妨碍继续用适用 key 存在或 Host 暴露作为 OR 中的另一项。

候选可用性与 LaunchPlan 可执行资格分开。条目结构合法只表示配置可读取且调用提示可作计划输入，不要求已有完整 argv。陌生 CLI 若存在适用 key，可以先出现在候选中；Leader 在后续 LaunchPlan 阶段形成真实 native 参数/argv。不能将补完复杂 ProbePlan、验证账号或 effort 变成预计可用的前置条件。原始 harness 始终不 eval。

`ProbeAdapter` 只需收集上述廉价信号与近期失败；`resources.observe_host` 接收简单来源、适用范围和时间即可。最小输出是 availability、basis、checked_at，basis 例如 MODEL_LISTED/CREDENTIAL_PRESENT/HOST_EXPOSED；expires_at/缓存 TTL、诊断详情可选，不强制置信等级或组合证据。

| 状态 | 语义 |
|---|---|
| `EXPECTED_AVAILABLE` | 任一正面信号成立，且没有仍适用的近期负面/cooldown |
| `UNKNOWN` | 三种简单依据均缺失；诊断可见，不强制真实探针 |
| `UNAVAILABLE` | 明确禁用/无效项，或仍适用的近期实际资源/调用类失败 |
| `COOLDOWN` | 近期临时失败或限流处于退避期，记录 retry_at |

近期明确的实际认证/调用失败、未结束的 cooldown 优先于泛化正面信号。同一个 key 刚失败，不能因它还存在而马上重试。负面按条目/路径和凭据配置版本记录；凭据或相关配置变化、明确重新检查/重试请求或退避到期后解除，再运行 OR 规则。普通重复读取 key 不清除刚发生的失败；退避到期后可重新预计可用，不要求先证明真实成功。整个过程仍受 chain 的次数和预算约束。

#### 可选诊断

普通预估只做低成本读取，使用短超时、简单缓存和同路径请求合并。ProbePlan / `resources.probe` 保留为额外诊断，不是默认流程的必要环节。主动推理探针默认关闭；若显式启用，仍需预算、并发上限和正常准入容量，不能额外压垮 oMLX。预估不准确可以由真实失败反馈修正，不为准确率构建复杂探针平台。

最小补充配置示意：

```json
{
  "schemaVersion": 1,
  "resources": {
    "source": "~/.agent/resources/orchestrator.json",
    "concurrencyScope": "controller_config_group",
    "defaultView": "expected_available_only",
    "additionalLimits": [],
    "probePolicy": {
      "passiveRefresh": true,
      "activeProbe": {"enabled": false, "maxConcurrent": 1}
    }
  },
  "backgroundLeader": {"enabled": false},
  "permissions": {"mode": "identity"},
  "recovery": {"defaultPolicy": "last_verified_checkpoint"},
  "release": {"approvalMode": "acceptance_implies_release"}
}
```

示意未配置主动探针预算，不能仅打开 enabled 就无限试调用。后台 Leader 为可选增强；原文件没有 leader pool 不妨碍前台 Leader、subagent 与确定性后台推进。若后台 Leader 实际创建 subagent，也走同一计数协议。`permissions.mode` 的取值及首版支持范围见 F.7.1。

#### 热加载与保证范围

watcher 负责及时通知；每次候选查询、prepare、begin、下一 fallback 都执行文件读取/摘要刷新屏障，不能仅依赖 watcher。合法变化原子替换快照；半写或非法 JSON 保留 last-good，报告未采纳版本及错误。没有 last-good 时不调度。结构校验不要求模型预注册。

新增项进入下次估计；移除或内容变化禁止旧项后续启动。运行中 Worker 默认正常结束，不因 pool 修改被杀。降并发冻结新启动；未 begin 的预留重新检查，可转回排队，不能持旧 ticket 穿透新上限。`launch.begin` 是启动决定的线性化点，其后才采纳的变化影响后续启动，不假装可撤销已发出的 spawn。

保证仅覆盖同 Controller 内遵守协议的调用。绕开 Controller 的调用与断网其他设备不在严格计数内；跨设备可预分保守额度或使用可选协调服务。maxConcurrent 不是当前推理请求数、token 速率或全账号全球上限。

### D.3 CandidateSet、ApprovedFallbackChain 与启动协议（v1.0）

#### 程序输出 CandidateSet

`resources.candidates` 接收 role、配置组范围和 Leader 提出的任务相关约束，读取当前配置并按宽松 OR 规则预估。默认仅一组；显式资源策略允许时可查询获准组集合。正常输出仅含符合任务筛选条件且 EXPECTED_AVAILABLE 的条目，组内默认沿用 pool 顺序，容量按组单列。它是可选范围，不等于本任务已认可的自动执行链。Schema、归一化身份及版本迁移见 D.10。

```json
{
  "candidate_set_id": "cs-001",
  "config_groups": ["codex"],
  "role": "test",
  "configuration_revision": "resource-rev-2",
  "policy_revision": "resource-policy-1",
  "probe_revision": "probe-snapshot-9",
  "capacity_by_group": {
    "codex": {
      "maxConcurrent": 8,
      "confirmed_active": 3,
      "unknown_active": 1,
      "reserved": 1,
      "queued": 2,
      "available_for_admission": 3
    }
  },
  "candidates": [
    {
      "option_id": "option-a",
      "config_group": "codex",
      "source_pointer": "/codex/pool/test/0",
      "entry": {"model": "GPT-6 Astra", "effort": "medium", "harness": "codex subagent"},
      "availability": "EXPECTED_AVAILABLE",
      "basis": "HOST_EXPOSED",
      "checked_at": "2026-11-30T10:00:00Z"
    },
    {
      "option_id": "option-b",
      "config_group": "codex",
      "source_pointer": "/codex/pool/test/1",
      "entry": {"model": "GPT-6.2 Sol", "effort": "high", "harness": "codex subagent"},
      "availability": "EXPECTED_AVAILABLE",
      "basis": "CREDENTIAL_PRESENT",
      "checked_at": "2026-11-30T10:00:00Z"
    }
  ],
  "exclusions": {"count": 1, "diagnostic_ref": "resource-diagnostic-02"}
}
```

这是格式示意，所有模型名来自兼容夹具，不是当前部署或能力事实。具体任务约束由 Leader 对真实运行配置提出，不能依据本例宣布角色池与另一份文档存在硬缺口。资源项统一用 option_id，归一化身份完全遵循 D.10；source pointer、原文件包装或原始文件 hash 不充当身份。legacy 升级包络只移动路径时 option_id 不变，排序移动也不变。source schemaVersion、配置内容 revision 和归一化语义摘要分别记录，不相互替代。被排除原项保留于 `resources.diagnose`。

每组分别计算 `available_for_admission = max(0, maxConcurrent - confirmed_active - unknown_active - reserved)`，附加共享端点限制另行检查。queued 不扣名额。reserved 包含启动前或主动探针的明确预留，与已活跃数分开报告。容量为零时仍可返回预计可用候选并报告等待原因，不改成 UNAVAILABLE。

#### Leader 固定本任务允许的链

Leader 根据 Task Brief 筛选 CandidateSet 子集并说明重排依据，通过 `launch.plan_chain` 固定 task-bound `ApprovedFallbackChain`。这使用已有项目委派权，不要求每条链再找人类审批。

```json
{
  "chain_id": "chain-task-auth-01-r3",
  "project_id": "proj-example",
  "task_id": "task-auth-tests",
  "task_revision": 3,
  "source_candidate_set_id": "cs-001",
  "allowed_config_groups": ["codex"],
  "ordered_option_ids": ["option-a", "option-b"],
  "selection_reason": "示例：保留本次任务认可条目的 pool 顺序",
  "model_effort_boundary": "exact_selected_entries",
  "fallback_policy": {
    "allowed_failure_classes": ["RESOURCE_AUTH", "RESOURCE_UNSUPPORTED", "RESOURCE_TRANSIENT", "START_NOT_CREATED"],
    "max_total_attempts": 2,
    "max_attempts_per_candidate": 1,
    "allow_cross_group": false,
    "require_previous_execution_terminal": true
  },
  "authorization_ref": "project-delegation-01"
}
```

链还保存每项不可变 config_group、条目副本、三个 revision、适用期限和已有任务预算，不能只引用会被覆盖的数组下标。fallback 服从精确模型/effort、顺序、次数、预算和截止时间，Leader 可只认可一个候选。pool 后续新增模型、改变 effort 或调整顺序不能静默扩展/重排原链；需要 Leader 固定新链。

默认 allow_cross_group=false。若资源策略明确允许对应组组合，Leader 可以认可 agy → dsh 等调用方式的优先链；实际 ordered_option_ids 取自用户当前配置，每项必须存在于其原组的对应角色 pool 并预计可用。示例模型名与固定数组下标不作为运行时选择或资源缺口判定依据。链保存 allow_cross_group=true、allowed_config_groups、跨组授权引用及顺序。只有上一项发生已确认资源/调用故障、原执行已结束或确认未创建时才进入下一组；容量满不触发这一跳。

#### LaunchPlan 与 ticket

每次实际执行提交链内候选的不可变 LaunchPlan。候选仅凭模型列表、key 存在或 Host 暴露即可预计可用；此阶段才检查调用结构、具体工具参数、任务/权限和容量。缺少 argv 是待补计划，不是把已预计可用的资源变成 UNKNOWN 的理由。工具名和参数由 Leader 按真实 Harness schema 填写，以下占位符不代表固定 native API：

```json
{
  "schema_version": 1,
  "project_id": "proj-example",
  "task_id": "task-auth-tests",
  "task_revision": 3,
  "chain_id": "chain-task-auth-01-r3",
  "option_id": "option-a",
  "requested_model": "GPT-6 Astra",
  "requested_effort": "medium",
  "context_ref": "local-object:sha256:<task-context-digest>",
  "execution_owner": "leader-session-01",
  "invocation": {
    "kind": "native",
    "lifecycle": "SESSION_BOUND",
    "tool_name": "<current-harness-spawn-tool>",
    "arguments": {
      "<actual-model-field>": "<value-selected-by-Leader>",
      "<actual-effort-field>": "<value-selected-by-Leader>",
      "<actual-task-input-field>": "<prepared-task-input>"
    }
  },
  "authorization_ref": "project-delegation-01",
  "idempotency_key": "proj-example:task-auth-tests:r3:launch-01"
}
```

命令方式用 `kind: command`、非空 argv 数组、授权 cwd、环境引用和 DAEMON_MANAGED 生命周期；argv 来自真实工具用法，不直接执行 `[cmd]agy`。程序从 option_id 的已固定原始记录读取 config_group，不接受 LaunchPlan 自报另一组覆盖。native 由 Leader/Host 调真实 spawn，CLI 可由 Controller Runner 执行。请求显示名、实际参数、运行时回报分开存；未报告实际模型/effort 时为 null/UNKNOWN。

| 应用接口 | 责任与结果 |
|---|---|
| `resources.candidates(constraints)` | 热读配置、复用/刷新观察，返回有序预计可用候选、容量与三个 revision |
| `resources.diagnose(scope)` | 显示排除项、UNKNOWN 原因、过期证据、解除条件和 cooldown |
| `resources.observe_host(snapshot)` | 接收简单的 Host/Leader 暴露信息及来源/时间，可作为 OR 规则的一项 |
| `resources.probe(probe_plan)` | 可选额外诊断；不是候选前置要求，真实调用仍需预算并占准入容量 |
| `resources.reload()` | 显式刷新入口；自动刷新仍在查询/启动/fallback 执行 |
| `launch.plan_chain(selection, task_revision)` | 校验 Leader 委派权、Task、option_id 原组/角色 pool 和跨组资源策略，固定 ApprovedFallbackChain |
| `launch.prepare(plan, expected_task_version)` | 复核三个 revision、链边界、权限和真实组/共享端点容量；保存 plan 并排队或原子分配 ticket |
| `launch.begin(ticket_id, plan_digest)` | 紧邻 spawn 再检查当前资格，落启动意图；一个 ticket 只允许一个执行者开始 |
| Native spawn / CLI Runner | native 由 Leader/Host 实际启动；CLI 由 Runner 按计划启动 |
| `launch.bind(ticket_id, runtime_handle)` | 绑定返回句柄；Runner 为 CLI 完成同等动作 |
| `launch.report_start_failure(...)` | 保存真实错误和类别；确认未启动才归还预留 |
| `launch.next_fallback(chain_id, failed_attempt_id)` | 按可核验故障、终止证据和当前 revision，返回链内下一项或等待/终止原因 |

统一鉴权使用真实调用身份、project/authority 和幂等校验，不接受请求体自称角色。prepare/begin/fallback 都核对当前有效 configuration、policy、相关 probe revision、option_id 原组及角色 pool 成员关系；失效则重估或等待。跨组链还检查资源策略和任务链两层明确授权。条目被移除后，即使旧集合有效期未结束也不能新启动；新集合不得扩大已认可链。

ticket 保存项目/任务/attempt、plan 摘要、计数组、附加限制、authority/epoch、owner、预留时间、启动意图、绑定和所用 revision。未 begin 且确定未用的预留可超时释放；begin 后未知是否 spawn 或 bind 丢失必须对账。旧 job 可能运行时不能回收再 fallback。CLI 也先保存启动关联记录，恢复时查实际进程，不能只凭 PID 未落库重跑。

#### fallback 与生命周期边界

fallback 只处理链允许的资源/调用故障，例如资源认证过期、模型/effort 不支持、限流/临时服务错误、确定未创建 job 的启动失败。每次替代形成独立 attempt，记录错误、顺序、当前 revision 和预算。项目权限拒绝、用户取消、任务基线变化和未分类非零退出不能借 fallback 绕过。

业务测试、Oracle、验收和业务 Review 失败仍走 Test/Develop/Leader 修复流程，不自动换模型直到 PASS。超时或网络错误若可能在 spawn 后发生，先确认旧 job 从未创建或已结束；部分业务输出先保存并确定下一次输入，避免两个执行同写工作区。

下一项若被移除、重估后为 UNKNOWN/UNAVAILABLE 或处于 cooldown，记录原因并按链政策等待或跳过；没有合格项则返回诊断，不加入 UNKNOWN 或未认可模型。默认单组；只有资源策略及任务链都明确授权时可按顺序跨组。每次实际启动按目标 option_id 的真实组及全部适用共享端点限制原子预留；满额只排队，不能作为跨组 fallback 理由，也不能改名或复制原项获取另一份额度。未声明的跨组共享关系不伪称已受全端点总量控制。缺少下一项具体调用参数时返回 Leader 补充 LaunchPlan，不假装 Controller 可直接调用所有 native 工具。

跨组跳转必须另有可引用的已确认资源/调用故障与原执行终止依据；过滤列表项、UNKNOWN、配置移除或容量不足不能替代这一条件。没有故障依据就等待、刷新或交 Leader 重规划。

WAITING_INPUT、挂起、仍能自行继续的空闲运行、结果已交但运行未结束、未知是否结束的 subagent 继续计数。独立 CI/Review/MQ/人工验收等待不计；subagent 存活轮询 CI 则仍计。取消请求、阶段等待或任务输出完成不是运行终态。

Harness 确认当前运行已终止且不会自行继续时可释放名额，即使保留日后可 follow-up 的历史 session ID；重新激活需新 ticket。资源计数绑定 attempt 生命周期，Task 按 task kind/completion policy 完成，PR 与 VerificationSet 独立关联输出。

### D.4 Task Brief

```yaml
schema_version: 1
project_id: proj-example
task_id: task-auth-01
task_revision: 3
kind: change
role: develop
goal: 按已确认契约实现登录状态更新
inputs:
  requirements: {ref: docs/project/requirements.md, revision: req-rev-4}
  specs: {ref: docs/specs/spike/auth.md, revision: spec-rev-3}
  architecture: {ref: docs/architecture.md, revision: arch-rev-2}
  contracts: [{ref: contracts/auth.json, revision: contract-rev-2}]
spec_workflow_profile: {profile_id: dimension-sdd-v1, revision: sdd-policy-2}
applicable_instruction_refs:
  - {path: docs/workflow/sdd.md, scope: project_workflow, revision: sdd-doc-2}
  - {path: docs/specs/AGENTS.md, scope: docs/specs/, revision: specs-rules-1}
  - {path: docs/templates/spec.md, scope: spec_template, revision: template-1}
effective_specs_snapshot:
  official_ref: {activation_ref: refs/heads/main, commit: <immutable-sha>, path: docs/specs/official}
  approved_change_set_refs: [spec-change-auth-3]
  digest: <effective-specs-digest>
spec_entry_refs: [{dimension_id: auth, item_id: AUTH-001, revision_id: spec-entry-3}]
oracle_ref: oracle-auth-001
dependencies:
  artifact_required: [oracle-auth-definition]
  start_after: []
  verify_with: [task-auth-tests]
  integrate_after: []
verification_set_id: verify-auth-01
owned_paths: [src/auth/, tests/unit/auth/, docs/specs/spike/auth.md, docs/specs/official/auth.md, docs/specs/superseded/auth.md]
protected_inputs: [tests/acceptance/, contracts/]
acceptance_criteria: [REQ-AUTH-01, REQ-AUTH-02]
completion_policy: change_integrated
required_capabilities: [workspace_isolation, structured_result]
resource_policy:
  config_group: codex
  allowed_roles: [develop]
  constraints_owner: leader
  candidate_set_id: <candidate-set-id>
  approved_fallback_chain_id: <task-bound-chain-id>
  fallback: ordered_resource_failures_only
target_branch: phase/v1.2.0
issue_ref: <confirmed-github-issue-url>
budget: {max_attempts: 3, max_execution_wall_minutes: 90}
outputs: [source_changes, self_test_evidence, affected_docs, result_manifest]
```

示例 revision 为说明用标识。实现中的 ref resolver 必须把它解析为可定位对象摘要或不可变 commit，不允许把这个字符串当成“相信模型记得哪个版本”。修复任务增加 `feedback_id`、`regression_case_refs` 和旧 Candidate 复现证据。

`applicable_instruction_refs` 记录实际适用的规则；上例任务负责修改规格，所以包含 `docs/specs/AGENTS.md`。只改业务代码的任务不能据此把局部规则扩张到全仓库。共有根/上层规则由 resolver 补入真实文件及范围，不假定附件已包含根规则。`effective_specs_snapshot` 的条目投影、Oracle 独立性和批准语义见 H；任务不可把尚未批准的整个 spike 目录当成输入基线。

`max_execution_wall_minutes` 按实际 attempt 执行计时，CI/MQ/人工验收等待不消耗这项预算；需要任务截止时间时另设 `deadline_at`。外部检查有独立 timeout，不能因正常用户验收等待而销毁 Candidate。

### D.5 Worker Result 与证据

```json
{
  "schema_version": 1,
  "project_id": "proj-example",
  "task_id": "task-auth-01",
  "task_revision": 3,
  "task_brief_digest": "<brief-digest>",
  "attempt_id": "attempt-02",
  "resource_snapshot_id": "<resource-snapshot>",
  "authority_epoch": 5,
  "outcome": "OUTPUT_READY",
  "summary": "实现提交完成，等待独立 CI 与审阅",
  "outputs": [{"kind": "git_commit", "ref": "<source-sha>"}],
  "self_checks": [{"command_ref": "unit-auth", "result": "PASS", "evidence_ref": "<log-object>"}],
  "open_findings": [],
  "checkpoint_ref": "<checkpoint-object>",
  "next_action": "verify_independent_pr"
}
```

Controller 验证 schema、主体、epoch、Task Brief 摘要、可读取输出与变更范围。`self_checks` 是 worker 声明的证据入口，不能直接写可信 CI PASS。代码差异范围检查应跟随 rename、删除、符号链接和 submodule 路径，不只匹配字符串前缀；soft 档将违反记录为阻断发现，brokered 档在代理写入前拒绝。

Evidence 最小字段：`type/source/source_actor_id/subject/input_revision/pr_head_sha/base_sha/tested_sha/merge_group_sha/workflow_run_id/run_attempt/check_name/result/raw_ref/validated_at/policy_revision`。非适用字段为空。产品文件证据用 per-file SHA256；外层 Actions artifact 压缩包摘要不能替代安装文件摘要。

预期失败另记 `expectation/reason/requirement_refs/failing_case_refs/waiting_on_task_or_pr`；它不覆盖原始 `result=FAIL`。只有预先界定且能解释到具体未实现行为的失败才可归为 EXPECTED_PENDING_IMPLEMENTATION，额外失败仍正常归因。

### D.6 Checkpoint、恢复计划与授权

Checkpoint 包含：`checkpoint_id/type/durability/project_id/phase_id/baselines/task_frontier/object_refs/source_commits/evidence_refs/operation_cursor/acceptance_refs/required_private_inputs/rebuild_recipe/manifest_digest`。`baselines/object_refs` 还保存适用规则快照、SpecWorkflowProfile、effective_specs_snapshot 和 Oracle 输入/输出闭包。运行中 PID、未结束的 lease、OS keychain 内秘密不作为可迁移权利。资源配置可随私有包携带，但新设备必须重建探测证据和容量，不继承“可用”结论。

ResumePlan 包含：`selected_checkpoint/keep_tasks/rebuild_tasks/quarantined_attempts/missing_inputs/remote_facts/required_reauth/authority_status/estimated_rework/next_actions`。用户已选择 `last_verified_checkpoint` 策略时，普通缺失派生工作可按策略自动放弃；不能因此自动删除远端资产或突破新账户权限。

Acceptance 包含：`decision_id/actor_id/authentication_source/candidate_id/digest_set_hash/specs_revision/decision/hold_release/raw_message_ref/time/scope`。接收实际用户会话输入并记录授权上下文；普通 worker 无权创建人类验收。跨设备复用时验证记录完整性及可追溯来源，无法验证时显示缺失决定，不伪造已通过。

### D.7 应用接口

所有写命令带 `request_id`、显式 `scope_type/scope_id` 和对应的预期版本。项目创建使用预先生成的稳定 project_id 与 `expected_absent=true`；项目/计划变更使用 plan/control/baseline 等相关对象 revision；任务结果使用 task revision、attempt ID、authority epoch 和固定输入摘要；全局资源 reload/probe 使用 authority scope 与 configuration revision，只有本机 operator/config-admin 可执行。项目内日志、心跳或无关任务完成不使其他任务结果的版本校验失败。

调用者身份与角色从本地连接能力/token 绑定读取，不接受任意声明 role 获得权限。输出包含 `accepted/revisions/operation_id/job_id/events_cursor`。`event_seq` 与 `events_cursor` 只用于增量读取，不用作所有写操作共享的 CAS 版本。只读接口也有项目或 authority 范围，任意 worker 不能通过省略 project_id 获得全局访问。

| CLI（拟定） | MCP 工具（拟定） | 作用 |
|---|---|---|
| `deliveryctl doctor --project ...` | `delivery_doctor` | 环境、权限、Harness 能力与待办 |
| `project register/attach/status` | `delivery_project_register / delivery_project_attach / delivery_project_status` | 绑定项目和会话 |
| `baseline confirm` | `delivery_baseline_confirm` | 固定真实用户已确认的基线与表达引用；可复用已有有效确认 |
| `resources candidates/diagnose/reload` | `delivery_resources_candidates / delivery_resources_diagnose / delivery_resources_reload` | 默认返回预估可用有序候选；诊断给原配置及排除原因；原子热加载 |
| `resources observe-host/probe` | `delivery_resources_observe_host / delivery_resources_probe` | 低成本 Host/model-list/credential-presence 观察；任一适用信号即可预计可用；复杂诊断可选 |
| `resources inspect-schema/validate`、`resources migrate --dry-run/--apply` | `delivery_resources_inspect_schema / delivery_resources_validate / delivery_resources_migrate_plan / delivery_resources_migrate` | 按 schema 校验；生成差异与备份计划；在已有授权和内容 CAS 下显式迁移，见 D.10 |
| `subagent plan-chain/next-fallback` | `delivery_subagent_plan_chain / delivery_subagent_next_fallback` | 固定任务范围的批准链；在错误分类、当前资格及旧执行终态允许时给出下一项 |
| `subagent reserve/begin` | `delivery_subagent_reserve / delivery_subagent_begin` | 对应 launch.prepare/begin，接受 Leader 方案、预留名额并持久记录启动意图 |
| `subagent start/bind/status/report-start-failure` | `delivery_subagent_start / delivery_subagent_bind / delivery_subagent_status / delivery_subagent_report_start_failure` | CLI 受托启动或 native 启动后绑定；查询/失败对账 |
| `plan propose/commit` | `delivery_plan_propose / delivery_plan_commit` | 校验并提交版本化 DAG |
| `specs validate/snapshot` | `delivery_specs_validate / delivery_specs_snapshot` | 校验已支持的规格结构、来源和生命周期；形成当前生效规格加获准变更的输入快照 |
| `oracle register` | `delivery_oracle_register` | 登记 Oracle、输入及执行主体证据，校验后用于实现前置；登记本身不写可信 PASS |
| `decision submit` | `delivery_decision_submit` | Leader 提交有作用域及版本约束的判断/调整提案；可选后台调用复用同接口 |
| `run start/pause/resume/cancel` | `delivery_run_start / delivery_run_pause / delivery_run_resume / delivery_run_cancel` | 异步生命周期 |
| `task get/submit-result/block` | `delivery_task_get / delivery_task_submit_result / delivery_task_block` | 任务结果及阻塞 |
| `events read/ack` | `delivery_events_read / delivery_events_ack` | 有界 Inbox，游标式读取 |
| `change propose/apply` | `delivery_change_propose / delivery_change_apply` | 用户变更及影响分析 |
| `feedback record` | `delivery_feedback_record` | 反馈先进入 Test 流程 |
| `candidate get/accept/reject` | `delivery_candidate_get / delivery_candidate_accept / delivery_candidate_reject` | 真实用户决定绑定具体产物 |
| `artifacts fetch` | `delivery_artifacts_fetch` | 按固定 GitHub run/artifact/Release ID 取回文件并核验摘要，供 Leader 交付 |
| `report submit/validate` | `delivery_report_submit / delivery_report_validate` | Leader 编写/委托报告后登记引用、检查结构和证据绑定 |
| `release request/status` | `delivery_release_request / delivery_release_status` | 门禁核验后的发布，不直接绕门禁上传 |
| `checkpoint create/list` | `delivery_checkpoint_create / delivery_checkpoint_list` | 一致检查点 |
| `handoff prepare/export/import` | `delivery_handoff_prepare / delivery_handoff_export / delivery_handoff_import` | 私有迁移作业 |
| `recover plan/apply` | `delivery_recover_plan / delivery_recover_apply` | 先可审查恢复计划，再应用已有授权策略 |

长 doctor/probe/export 等返回 job_id。普通 status 只返回当前摘要，不同步等待 GitHub 或模型。内部 `evidence.ingest`、`operation.confirm` 仅由可信 adapter/Controller 使用，不暴露为任意 Agent 的写 PASS 工具。无需暴露 SQL、任意 shell 或直接 set_status 工具。

`plan_commit` 必须引用有效 baseline approval，不自行等同于用户批准。确认记录包含原始用户表达引用、主体、授权对象、版本和采集来源。完整会话桥可提供 `bridge_observed` 来源；仅由 Leader 在普通 MCP 中转述的确认为 `leader_attested`，是 identity 模式可接受的可审计软信任，不冒充密码学证明。手工 CLI 确认标记为 `operator_cli`。普通 Test/Develop/Integrate worker 无权记录人类批准；新设备按原记录的实际信任级别恢复。

基础错误码：`STATE_CONFLICT`、`DEPENDENCY_UNSATISFIED`、`SLOT_UNAVAILABLE`、`LAUNCH_PLAN_INVALID`、`CAPABILITY_UNSUPPORTED`、`AUTH_REQUIRED`、`PERMISSION_REQUIRED`、`MODEL_UNSUPPORTED`、`EFFORT_UNSUPPORTED`、`EVIDENCE_STALE`、`OPERATION_UNKNOWN`、`AUTHORITY_LOST`、`RECOVERY_INCOMPLETE`。资源/schema 附加错误以 D.2/D.3/D.10 为准；项目规范附加错误以 H 为准。不能因没有模型映射就判模型不可用；存在适用 key 等低成本线索时可预计可用，缺具体 argv 时单独返回 LaunchPlan 待补全。错误附 `retryability/responsible_role/unblock_condition`；只有瞬态错误自动按有界退避重试。

### D.8 原生调用与受托 Runner 契约

```text
probe(host_context) -> CapabilityReport
observe_resources(host_context, capability_evidence) -> AvailabilityObservations
probe_resources(ProbePlan) -> ProbeJob
resolve_candidates(task_ref, policy_ref) -> CandidateSet
plan_chain(task_ref, candidate_set_id, ordered_option_ids, reasons) -> ApprovedFallbackChain
reserve(LaunchPlan, task_revision) -> LaunchTicket
begin(LaunchTicket, plan_digest) -> StartAcknowledgement
start_cli(LaunchTicket, ContextPackageRef) -> ExecutionHandle
bind_native(LaunchTicket, native_handle, invocation_evidence) -> ExecutionHandle
observe(handle, cursor) -> RuntimeEvents
send_input(handle, request_id, response) -> Acknowledgement
cancel(handle, reason) -> CancellationRequested
inspect(handle) -> RuntimeSnapshot
collect_result(handle) -> WorkerResultRef
reattach(handle, host_context) -> ReattachResult
```

`LaunchPlan` 由 Leader 根据 Task Brief、CandidateSet、获准 fallback 链、Harness 工具及明确命令形成。可用性初筛允许仅依据模型列表或适用凭据存在，不要求先证明具体调用成功；实际 argv/tool arguments 的完整性是独立启动条件。程序不执行原始 harness 字符串，在 reserve/begin 复核当前有效配置、任务前置、明确计划、权限和名额；native 由 Leader 实际调用后 bind，CLI 可由 Runner 执行。`reattach` 不支持时从可靠检查点新建 attempt。接口只强制覆盖受控路径，不能约束可绕过 Controller 的直接调用。

CLI attempt 使用 runner wrapper：先为 attempt 获取本机独占启动锁并原子登记 `attempt_id/pid/process_start_identity/process_group/spool_path`，然后才启动实际 Harness。wrapper 本身尚未登记就崩溃时尚未执行 Harness；登记后才可产生业务副作用。Controller 按 ticket、登记和 spool 对账；重新调用同 ticket 只能查找/接续已有启动，不能创建第二个写者。原生 spawn 成功但 bind 尚未完成时，Leader 通过 Harness 的可用子任务列表/回执对账；无法确认就保留 reservation 为 SUSPECT，不能自动腾出名额重开。需要验证这两类启动窗口。

Leader 可直接使用 Harness 原生 wait/完成事件读取结果，再提交程序；专用 adapter 能观察时可代为收集。缺少自动观察能力时保存来源与可核验程度，不把软信任结果冒充硬证明。

会话桥是可选增强，可实现 `bind/notify/get_turn_status/enqueue_turn/ack`；不要求为它修改已有聊天前端。同一会话只允许一个活动 turn；默认 Leader 在当前 turn 协调和等待，只有满足 B 节条件才结束。可选后台 Leader 不并发 resume 前台 thread，也不作为首版前置资源。

MCP 仅映射上述应用接口；可选 Tasks 扩展按已协商版本适配。程序自身 job ID 和状态存储不受 MCP 请求结束或 task TTL 删除影响。

### D.9 用户原始资源示例与兼容测试夹具

以下仅为用户提供的无版本格式示例，保留 14 个角色候选项以验证 legacy-v0 无损读取。模型、档位、Harness、组名和额度均为实例值，不构成部署清单或内置白名单；运行使用实际文件，资源 schema 的识别与迁移见 D.10。程序按模型列表或鉴权存在等低成本线索初筛，具体调用计划与真实结果分开记录。

```json
{
  "codex": {
    "maxConcurrent": 8,
    "pool": {
      "test": [
        {
          "model": "GPT-6 Astra",
          "effort": "medium",
          "harness": "codex subagent"
        },
        {
          "model": "GPT-6.2 Sol",
          "effort": "high",
          "harness": "codex subagent"
        },
        {
          "model": "Gemini 4 Neon",
          "effort": "xHigh",
          "harness": "[cmd]agy"
        }
      ],
      "develop": [
        {
          "model": "GPT-6.2 Sol",
          "effort": "high",
          "harness": "codex subagent"
        },
        {
          "model": "Gemini 4 Neon",
          "effort": "xHigh",
          "harness": "[cmd]agy"
        },
        {
          "model": "Gemini 4 Hydrogen",
          "effort": "high",
          "harness": "[cmd]agy"
        }
      ],
      "integrate": [
        {
          "model": "GPT-6.2 Sol",
          "effort": "high",
          "harness": "codex subagent"
        },
        {
          "model": "GPT-6 Luna",
          "effort": "high",
          "harness": "codex subagent"
        }
      ]
    }
  },
  "dsh": {
    "maxConcurrent": 5,
    "pool": {
      "test": [
        {
          "model": "GPT-6 Luna",
          "effort": "high",
          "harness": "dsh"
        },
        {
          "model": "Qwen3.8 Flash",
          "effort": "high",
          "harness": "dsh"
        }
      ],
      "develop": [
        {
          "model": "Qwen3.8 27B",
          "effort": "high",
          "harness": "dsh"
        },
        {
          "model": "GPT-6 Luna",
          "effort": "high",
          "harness": "dsh"
        }
      ],
      "integrate": [
        {
          "model": "GPT-6 Luna",
          "effort": "high",
          "harness": "dsh"
        },
        {
          "model": "Qwen3.8 Flash",
          "effort": "high",
          "harness": "dsh"
        }
      ]
    }
  }
}
```

### D.10 资源配置 schema 版本与迁移

本节定义 `~/.agent/resources/orchestrator.json` 的文件格式演进。用户提供的 JSON 是格式示例；组名、角色池内容、model、effort、harness 及并发数均为用户实例值，不是本系统内置的事实目录。格式兼容性与某项资源能否调用分别判断，不因模型名称尚未核实就要求修改配置或建立完整模型目录。

首版读取两种格式：无版本字段的既有组映射形状记为 **legacy-v0**；新增写出格式暂定为 **schemaVersion 1**。这里的 v1 是本设计拟采用的资源文件格式版本，不表示现有用户文件或外部工具已经使用该格式。

#### D.10.1 分清六类版本与观测

| 名称 | 含义 | 变化的影响 |
|---|---|---|
| `schemaVersion` | orchestrator 文件的结构与字段解释版本；新格式为整数 | 选择对应 reader/validator/normalizer；不代表模型或额度发生变化 |
| `configuration_revision` | 完整配置内容的规范化 JSON 摘要；保留数组顺序及未知字段，包含原 schema 信息 | 精确定位一次配置快照；纯包络迁移也可能产生新摘要 |
| `policy_revision` | 项目选择顺序、角色约束、独立 Harness 要求及 fallback 规则的版本 | 按实际受影响的计划重新检查，不能由文件格式升级隐式修改 |
| Probe observations | 带来源、检查时间、设备环境及可选缓存到期时间的低成本可用性线索 | 只说明当时的估计，不是配置版本或永久可用证明 |
| 工具发行版本 | `deliveryctl` / `deliveryd` 的软件版本 | 声明支持哪些资源 schema；软件升级不默认改写用户资源文件 |
| 内部数据库 schema 版本 | Controller 表结构和持久化布局版本 | 走独立的数据库迁移流程，不等同于资源文件格式升级 |

另保存原文件字节摘要 `source_file_digest`，用于内容比较、备份核对和迁移前置校验。它与 `configuration_revision` 分开：空白或对象键格式变化可以改变文件字节，而不必改变规范化配置摘要。数组顺序属于配置语义，不得在计算摘要时排序。

“配置已进入 revision 27”不能表示“它已经是 schemaVersion 1”；同一个 schemaVersion 可以有任意多次配置修订。不同文件家族即使都有 `schemaVersion` 字段，也各自独立解释，不能拿 Controller 设置文件的版本替代 orchestrator 版本。

#### D.10.2 Reader 与规范化边界

读取顺序固定如下：

1. 读取原字节并解析 JSON，保留原文件摘要和可定位的错误。文件未读取完整、JSON 非法或结构不明确时不替换有效快照。
2. 只要存在 `schemaVersion` 字段，就按显式版本处理。类型不合法或版本不受支持时返回明确诊断，禁止删除该字段后尝试 legacy 解释。
3. 没有版本字段、且能明确识别为既有“配置组 → maxConcurrent / pool”形状时，按 legacy-v0 读取。`legacy-v0` 是 reader 的识别结果，不向用户文件补写该字段。形状无法明确识别时报告歧义，不把任意 JSON 当成旧资源配置。
4. 使用对应版本的 validator 检查包络、已知字段类型、角色池数组及并发规则；然后通过该版本的 normalizer 形成统一内部资源描述。
5. 原配置、源 schema、规范化结果及二者的来源映射一起保存。调度、容量和 fallback 使用同一内部契约，不另建两套 legacy/v1 调度逻辑。

validator 不检查示例模型是否真实存在，不依据显示名推断账号、供应商或本地/云端属性，也不擅自改写 effort、harness 字符串。资源是否预估可用沿用 C 节的宽松、低成本检测和调用反馈策略；未知或未核实的信息按该策略呈现，不额外引入“必须先完成全量注册和实际推理认证”的格式门禁。

已知格式中的未知字段必须在原快照中保留，并能从诊断中看到。未支持的字段不获得隐含执行含义；影响调用或约束的未映射字段需要明确处理。normalizer 的内部描述可以只提取已理解字段，但不能据此把内部描述直接覆盖写回原文件，导致未知字段丢失。

**legacy-v0 可以直接运行，不要求先迁移文件。** 读取、正常化、探测、热加载和状态查询都不是写入配置的授权。

#### D.10.3 新写出格式的最小包络

以下仅展示结构。示例名称不是已验证资源，组名也不等于实际执行 Harness。

```json
{
  "schemaVersion": 1,
  "groups": {
    "codex": {
      "maxConcurrent": 8,
      "pool": {
        "test": [
          {
            "model": "example-oracle-model",
            "effort": "high",
            "harness": "example-independent-cli"
          }
        ],
        "develop": [
          {
            "model": "example-develop-model",
            "effort": "high",
            "harness": "example-native-subagent"
          }
        ]
      }
    }
  }
}
```

v1 的已知内层结构沿用既有含义：`groups` 下的键是配置组，`pool` 下的键是角色，角色数组保留用户顺序，每项保留其请求值及来源。上例没有列出的组、角色和资源并非因此禁止；是否可用于某个任务由项目角色策略和执行能力决定。

从 legacy-v0 到 v1 的基本转换只是将可识别的组映射移入 `groups`，并加入整数 `schemaVersion: 1`。不借迁移重新排序候选、删掉暂不可用项、把一个角色的项移到另一个角色，也不自动“纠正”模型、effort 或 harness 名称。

未知字段只有在目标格式能够保留其位置含义且不存在冲突时才原样带入。遇到未知顶层元数据、字段冲突或无法证明无损的映射，迁移计划明确指出未解决项并拒绝写入；不能为了生成合法 v1 而丢弃内容。用户可以明确补充映射或修改配置，工具不猜测新字段语义。

#### D.10.4 显式迁移协议

拟定 CLI 入口如下，复用 D.7 的 authority 范围、配置管理权限和操作记录：

```text
deliveryctl resources inspect-schema --source <path>
deliveryctl resources migrate --source <path> --to 1 --dry-run
deliveryctl resources migrate --source <path> --to 1 --apply --expected-source-digest <sha256>
```

`inspect-schema` 返回识别版本、reader 支持情况、当前配置 revision 及结构诊断。`migrate --dry-run` 返回原/目标格式、内容差异、规范化语义是否等价、未知字段处理及预计影响，不启动模型任务，也不写原文件。

`--apply` 的处理顺序：

1. 核验已有配置修改授权和预期源文件摘要，取得该配置的独占迁移锁。
2. 按已支持的迁移路径生成目标内容，校验目标格式，比较原/目标规范化语义；无法无损转换则返回具体原因。
3. 将原始字节及恢复所需元数据保存到 Controller 私有状态目录的配置备份区，核验备份成功。迁移日志和差异记录也放在状态目录，不追加到用户 JSON 或把资源目录当日志目录。
4. 在提交写入前重新核对源文件摘要。发现源文件已变时拒绝覆盖，返回新的差异基点；不盲目重试覆盖用户修改。
5. 保持所需文件权限，通过同文件系统暂存和原子替换提交目标文件，随后复读校验。结果记录旧/新文件摘要、配置 revision、schema、备份引用和语义变化。
6. 使用正常热加载路径接纳新快照；不得通过迁移绕过资源政策、容量或调用约束。

内容 CAS 与迁移锁覆盖 Controller 的协作写入；不能宣称普通文件替换能够锁住任意不遵守锁的外部编辑器。实现至少必须拒绝已经检测到的并发修改，并保留可核对的备份和操作记录。

用户已授权这次迁移，或已有有效范围内的配置迁移授权时，可以直接执行计划，不额外制造一次人工确认。缺少授权时只生成可审查计划。服务不在后台自动迁移用户文件，也不通过软件启动或升级默认重写原路径。

#### D.10.5 兼容矩阵与热加载

| 输入 | 首版行为 |
|---|---|
| 可识别的无版本 legacy-v0 | 支持读取、校验和只读规范化，可直接用于运行 |
| `schemaVersion: 1` 且结构有效 | 支持读取、校验和规范化 |
| 已知版本，实例名称未核实或当前调用失败 | 文件版本仍有效；按资源检测、诊断及 fallback 策略处理具体项 |
| 显式未来版本，例如 `schemaVersion: 2` | 返回 `RESOURCE_SCHEMA_UNSUPPORTED`；不静默降级或猜成 legacy |
| `schemaVersion` 类型错误、JSON 非法或 legacy 形状不明确 | 返回具体格式错误；不替换有效配置快照 |

每个工具发行版必须显式声明支持的资源 reader 版本和迁移路径。首版最低支持 legacy-v0 和 v1；不预先假定未来 v2 的结构，也不把“移除版本字段”提供为降级办法。

热加载遇到不支持或无效的文件时，保留 last-known-good 快照，并持续显示：源文件诊断、当前实际采用的 revision、最后成功加载时间和拒绝新文件的原因。不能显示“加载成功”。依据有效快照进行的工作继续受原有约束。

如果本设备尚无任何有效快照，只阻止依赖该资源来源的新派发，返回明确解除条件；不清空运行中任务、历史证据或其他使用有效资源来源的项目。若多个项目共同使用同一个无有效快照的来源，它们对应的新派发都会等待，不能虚报相互隔离后仍有可用配置。

资源文件迁移不运行数据库 migration；数据库升级也不隐式修改 orchestrator。两者可在一次软件升级中分别检查，但必须拥有各自的版本、备份和结果。

#### D.10.6 任务绑定、选项身份和恢复

Task/LaunchPlan 引用的资源快照至少能恢复以下内容：源文件 schema（legacy-v0 或整数版本）、`configuration_revision`、不可变原配置引用、规范化结果及摘要、所选 option 引用、项目政策 revision，以及实际使用的观察引用。不能只记录一个“当前 orchestrator 路径”。

首版 option 身份使用规范化 `(config_group, role, model, effort, harness)` 的内容指纹；原字符串值保留，不猜别名或自动转换大小写。相同元组沿用同一 option，重复原项仍在来源列表保留，不凭重复项增加可用额度。未来 schema 若增加明确影响身份的绑定字段，必须由对应 normalizer 声明其身份规则和迁移映射。

schema 包络、原文件摘要和 JSON pointer 只作来源信息，不参与上述身份元组。legacy-v0 的 `codex.pool.test[0]` 移到 v1 的 `groups.codex.pool.test[0]` 时，资源元组未变就保留同一 option。数组索引变化同样不改写身份；顺序变化单独进入选择策略复核。

纯格式迁移会更新来源和配置 revision；程序保存等价关系，并对待启动计划执行常规复核。如果规范化资源、顺序、容量、绑定及政策语义相同，可继续采用原有效选择和证据，不要求重跑所有任务或重新取得用户授权。运行中 attempt 始终保留启动时的原快照，不改写历史。

模型请求、角色归属、顺序、容量、权限或实际调用含义发生变化时，按原有热加载与影响分析处理受影响的待启动计划和后续 fallback。无法证明等价时明确列出差异，不把它包装成纯 schema 升级。

换机恢复可以保留旧配置内容和执行来源，但必须重新绑定本机能力、凭据、可用性观察及容量，不继承旧机器的 Probe 结论、活动预约或名额。新设备无法读取某个源 schema 时报告兼容性缺口，保留远端事实和可读检查点；不通过猜测字段执行任务。

#### D.10.7 最小验收

| ID | 场景 | 通过条件 |
|---|---|---|
| SC-01 | legacy-v0 与对应 v1 包络分别读取 | 两者产生等价内部资源与顺序；旧文件不被改写；源 schema 和配置 revision 可分别追踪 |
| SC-02 | 示例名称、effort 或 harness 尚未核实 | 不因缺少模型目录而拒绝整个格式；按当前低成本资源策略估计、尝试或诊断，不自动改名 |
| SC-03 | 已授权迁移包含未知字段，或源文件在计划后被修改 | 可无损时保留字段并备份后原子写入；无法保留或源摘要不匹配时拒绝写入；不追加重复人工审批 |
| SC-04 | 热加载显式 v2 或非法版本字段 | 不走 legacy 猜测；保留并显示 last-known-good。无有效快照时阻止受影响新派发，运行中任务和其他有效来源不被清空 |
| SC-05 | 仅包络迁移，以及另一次真实资源语义变更 | 前者保留稳定 option 身份并复核沿用；后者只重审受影响待启计划，不改写运行中快照 |
| SC-06 | 软件升级或换机恢复 | 资源 schema、数据库 schema 和政策版本分别处理；旧证据可追踪，新设备重新观测资源，不继承活动容量或静默降级格式 |

## E. GitHub 工程闭环与发布协议

### E.1 从基线到 Candidate

1. Leader 固定需求原文及版本，加载项目工程规范；启用用户 SDD 时按授权登记 Issue、完整需求入口和最终口径来源。组织 Integrate 设计架构/技术栈，形成 Roadmap/Specs，并固定生效规格加获准变更集。
2. Leader/Integrate 固定任务边界及行为契约，Test 定义 Oracle 并记录调用模型/档位和输入输出；当前项目启用不同 Harness 策略时额外校验该约束。程序校验 Oracle 前置后才能启动实际实现 subagent。Oracle 定义完成不要求其可执行测试 PR 已合并，旧 SDD 的模型链不参与此门禁。
3. 可运行任务按 DAG 并行：Test 实现验收测试；Develop 实现业务与自测；Integrate 维护 CI/CD。
4. 各角色清理产物、更新受影响文档，Leader 只复查覆盖与一致性。
5. Test 与 Develop 分别提交独立 commit/PR，保留各自归属、审阅和完成条件。对应规格变化跟随 Develop 的实现 PR，Test PR 引用同一规格快照并提交独立测试。实现尚未到位时，Test PR 可以保持 draft，并记录预期内的 CI 失败；失败仍然是失败，不作为合并通过依据。
6. Develop PR 自身的 pre_review_checks 通过后请求 Codex GitHub Review。需要联合验收时，用 VerificationSet 关联确定版本的 Test head、Develop head、base 和证据，必要时在临时 ref 上验证组合。
7. 默认 Develop PR 在自身门禁、必要组合验证和集成检查通过后，先正常合入 phase；Test 随后基于最新 phase 更新独立 PR，通过其自身 CI、Review 和 MQ/串行集成。
8. 每个任务按自己的完成条件及实际结果记录状态，VerificationSet 不把两个任务捆绑成一个 DONE。阶段 Candidate 必须包含该范围所需的业务实现和独立测试，不能因 Develop 已合入就提前交付。
9. 本阶段必需范围闭合后，整合当前 main，完成会影响源码和安装文件的版本/资源/文档更新并提交，再固定候选源码 C。
10. 最终 C 重新通过集成 CI；同步中产生的冲突解决或新增代码经过 Review，已审过的 main 代码保留有效来源证据。从 C 构建、签名、打包并验证实际安装文件，形成 Candidate。Leader 拉取 GitHub artifact 及验证证据，编写候选报告，也可委托相应角色撰写后汇总确认。程序校验结构化事实及引用，不能把填充模板自动视为完整报告。构建期动态注入的参数进入 input_manifest，不能留下未记录的源码修改。

初始仓库可能还没有受保护分支或 CI。setup 阶段先在授权范围内建立最小可信工作流与分支规则，记录 bootstrap 完成点。后续普通 Integrate PR 的流水线修改经过正常门禁，不能通过修改自身检查把失败变成成功。

启用用户 SDD 时，默认 `activation_ref=main`。phase 中的 official/superseded 是本候选将生效的规格快照；正式有效规格仍读取确定版本的 main。条目移动、撤销记录和设计决定必须在 C 冻结前完成，验收后随同源码晋升，无需再编辑文件。详细生命周期、结构校验与一次性工作例外见 H。需求 Issue/Projects 等副作用使用 outbox 和真实远端 ID；离线时记录待同步，不伪造链接或声称已完成登记。

### E.2 CI 证据和 Review 请求

CI 的必需 check 集合由版本化 policy 指定。PR 的分支更新启动 `pull_request` CI；MQ 使用 `merge_group`。若 CI 在测试合并提交上运行，保存其与 PR head/base 的关系。合并组对应的 source PR 集合、base 和测试 SHA 单独记录，不能拿某个旧 run 的成功结论填当前门禁。

GitHub 归属给 CheckRun 的 SHA 和任务实际检出的提交分别保留。按角色在 `policy.github.pre_review_checkout` 配置获批 `workflow_id`、`workflow_path`、不可变的 `workflow_blob` 、独立汇总作业显示名 `producer_job`，以及首个可能执行受审内容的步骤显示名 `untrusted_step`；合并队列的 workflow 配置也固定同样的 blob。`pr.refresh` 的 `checkout_evidence` 与实际组检查提交都需要 workflow run ID、attempt 及证据 artifact ID。获批工作流应在运行受审代码前记录各必需 job 的 `git rev-parse HEAD`，归档 `coco-checkout.json` 包含 `schema_version: 2`、`workflow_run_id`、`run_attempt`、`producer_check_run_id`，以及以业务作业 `job.check_run_id` 为键的 `jobs`。每项绑定实际检出 SHA、原始记录的 artifact ID 和归档 SHA-256。业务作业先上传记录，再开始依赖安装或运行其他受审内容。汇总作业在独立运行器上等待业务作业结束，仅读取记录并上传 `coco-checkout-<attempt>-<producer CheckRun ID>`。Controller 核对汇总作业成功且归档在其运行期间、晚于所有已记录业务作业结束，再逐个核对当前 CheckRun，读取对应 artifact ID 的原始字节并核对摘要、同一 run 和仓库。GitHub 的记录创建时刻必须早于获批 `untrusted_step` 的开始时刻，同名重建记录不能代用。业务测试失败可保留同轮证据。缺记录的矩阵作业阻塞门禁。CoCo 自身的 `controller-tests` 工作流提供对应实现。`candidate.freeze` 使用 `policy.github.integration_checkout` 的获批定义及 phase push 或 dispatch 的 `checkout_evidence` 核验 C 的实际检出；冻结清单固定该 CI 证据对象。选择测试合并提交时还核对实际父序 `[B, H]`；选择源 head 时仍核对获批 workflow 定义来源，合并组只接受对实际 G 的证据。[GitHub Actions 工作流任务](https://docs.github.com/en/rest/actions/workflow-jobs)

修改获批工作流的 PR 需要独立且未改动的受信验证流程，或由有权用户明确完成引导与验证基线更新。受审 PR 中的策略修改不能授予本 PR 通过门禁的权限。

检查集合必须分层：`pre_review_checks` 仅包含触发审阅前的自动检查；`review_gate` 依赖审阅结果；`integration_checks` 覆盖实际合并组合；`promotion_checks` 验证获批 Candidate 晋升。分支 required checks 可以包含后几类，但不能要求 review_gate 先通过才能请求 Review。若 MQ 要求 review_gate，由 Controller 基于合并组成员 PR 当前有效 Review 证据，在对应 merge_group SHA 上生成聚合门禁，不等待 Codex 自动审临时分支。

Leader 在当前 PR 完整的 `pre_review_checks` 通过后才通过 Controller 发出 Review 请求。尚未实现功能导致 Test PR 的预期失败只是一项归因，不转换为 PASS，不触发通过门禁，也不豁免 required checks。Develop PR 使用预先定义的自身检查集；不能临时删除检查来制造“实现先合”的机会。后续可选 Fast CI 通过后 Full CI 与 Review 并行，但这是显式策略变更，不是首版默认。

Review 请求逻辑标识为 `(repository_id, pr_number, pr_head_sha, review_policy_revision, review_attempt)`。评论可带隐藏操作标识供对账。请求已发送、服务已接收、审阅已完成、结论可解析是四个不同事实。合入前复核当前 PR 的必需 CI 证据及其实际检出与 `H` 或测试组合的关系，独立确认本次针对 `H` 的 CI 后请求已发出。适配器验证可信服务的完成证据绑定同一仓库、PR、完整 `H` 和适用的审阅规则，且全部发现可解析。采纳有效 CI 和 Review 证据不要求审阅与 CI 的执行先后，也不要求完成证据回链到请求评论。最终源码 C 和合并组 G 的独立门禁仍按各自目标验证。

官方支持评论 `@codex review` 并配置自动 Review。正式使用的自动触发设置见 F.8.3。实际角色 App 评论能否触发、无发现时的可观测完成信号，都在 M0 用真实部署身份探测。不能把“评论成功”“有一个 reaction”或“暂时没发现”当完成。[E1]

结果处理：

| 情况 | 处理 |
|---|---|
| 当前必需 CI 通过、CI 后请求已发出、同版本审阅已完成且无有效阻断项 | gate PASS |
| 有有效 P0/P1 | BLOCK，按 Test/Integrate/Develop 归因 |
| 任意等级违反当前需求/契约/验收约束 | BLOCK |
| 非阻断发现 | 后续任务、责任角色、理由，不仅留一个会被关闭的 PR 评论 |
| 格式不稳定但原始结果完整 | 程序解析后可调用受控 LLM 规范化；保留原文及置信标记 |
| 未完成、超时、来源不明、版本不明 | UNKNOWN/BLOCKED，不能用 LLM 猜测完成 |

Review Bot 主要报告 P0/P1 不等于检查了全部验收要求；需求覆盖由 Test/CI/Leader 的独立证据补足。[E1] 误报需要可验证的反证与处理记录；不由被审查 Worker 自行清空。修复产生新提交，旧证据按影响失效；首版可对代码/测试/工作流变更保守重跑全部必需 PR 检查与 Review，优化策略后续再引入。

### E.3 Phase Branch 与合并队列

`feature/<task>` 面向 `phase/<version>`。一个阶段有一个受保护集成目标。MQ 是 target ref 级能力，不是每个 Agent 自有队列；跨项目指向同仓库同目标时共享集成锁。

原生 MQ 可用时交给 GitHub 生成并测试最新组合。它不能修复文本冲突或决定业务语义：Integrate 负责诊断和协调，代码所有者修复，Leader 决定需求取舍。实际 branch/套餐/`merge_group` 支持由 setup 检测。[E2]

`merge_queue.start` 对通过源 PR 门禁的 head 记录入队检查。`merge_queue.advance` 依次入队、核验当前队列首项及其实际 `merge_group` 工作流、对已验证组合签发必需检查，并读取真实 merge commit。`merge_queue.reconcile` 核对已有 GitHub Check、入队条目或合并事实。GitHub 必须为精确目标启用 `MERGE`、`ALLGREEN`，构建并发和合并数量设为一。管理员约束下的必需 gate 固定由 Integrate App 签发，业务 CI 固定各自的检查来源。早期 head 检查用于入队，组检查只签发给由目标当前 base 与该 PR head 组成的实际 GitHub 组 SHA。Candidate 晋升额外验证冻结 B/C、有效批准以及合并组树与 C 一致。[GitHub Merge Queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)

项目 `policy.github.merge_queue` 为 `phase` 和 `promotion` 各绑定 gate 名前缀、GitHub Actions workflow ID 和源码路径。`workflow_id` 使用 GitHub 实际分配的数字，`workflow_path` 使用工作流在仓库内的路径。Controller 在前缀后追加 ` [refs/heads/<target>]`。例如 phase 目标 `phase/current` 应把 `CoCo phase gate [refs/heads/phase/current]` 配为必需检查，main 使用 `CoCo promotion gate [refs/heads/main]`。同一精确目标的 head 检查和组检查使用同名，其他目标使用独立名称。

```yaml
merge_queue:
  phase:
    gate: CoCo phase gate
    workflow_id: 101
    workflow_path: .github/workflows/test.yml
    workflow_blob: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
  promotion:
    gate: CoCo promotion gate
    workflow_id: 101
    workflow_path: .github/workflows/test.yml
    workflow_blob: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

Integrate App 的单仓队列令牌需要 Contents、Pull requests、Checks 和 Merge queues 写权限，以及 Actions 读权限。队列配置固定实际 bot 登录名。Controller 通过生效 rules 和精确 ref 的分支保护字段读取部署证据。入队使用 GitHub GraphQL 的 `enqueuePullRequest`，绑定已验证的 PR node 和完整 head，传递持久请求标记并禁止插队。响应未确认时只读对账；已有 REST 请求 UUID 继续用原查询。是否真实入队以匹配原仓库、队列、PR、head 和 App 作者的条目为准。M0 需确认实际授权安装能读取保护字段、入队及发布 Check，并验证远端重组后旧组的绿色结果无法放行新组。[GitHub 分支保护](https://docs.github.com/en/graphql/reference/branches) [GitHub 入队接口](https://docs.github.com/en/graphql/reference/pulls#enqueuepullrequest) [安装令牌权限](https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app)

不可用时首版用 Controller 串行集成：持有目标分支集成租约 → 获取最新 target → 为候选 PR 形成集成提交并执行检查 → 再次确认 target 没变 → 按保护规则合并 → 对账真实 merge commit。target 已改变就重新构建验证组合；不能只把老 PR 的绿灯直接合入。

串行集成按仓库数字 ID 和目标 ref 在单个 Controller Store 内持有锁，核对 GitHub 实际测试合并提交的两个父提交和受保护检查来源。Controller 可用 `github-protection-app.json` 中的独立安装凭据诊断经典分支保护，令牌按仓库缩小为 `Administration: read`。经典保护可以限制写入 App 身份，共享 App 安装仍可被多个 Controller 使用。GitHub 的直接合并接口只比较 PR 的 head。真实写入必须由可验证的原子 base 检查或原生队列保护；缺此能力时 phase 合并和 main 晋升均阻塞。合并响应不确定时保留操作锁，通过实际远端事实对账。

`pr.refresh` 保留 GitHub 上已经合并的事实。任务完成及 Candidate 冻结还要求该 PR、当前 head、受保护目标、已测试组合和实际 merge commit 共同绑定的工程证据。

每个阶段先按依赖安排入队。依赖 PR 未满足时任务可继续实现，但不能脱离依赖单独通过集成门禁。Test 与 Develop 默认维持独立 PR；不能为了避免等待而强制合成一个 PR，也不能把两个任务的完成状态捆绑。

VerificationSet 是关联验证记录，不是新的 PR、角色或发布单元。它固定 `test_pr + test_head_sha`、`develop_pr + develop_head_sha`、`base_sha`、相关基线/policy 版本和验证证据。若需执行尚未合并的组合，Integrate/程序创建临时验证 ref，记录构造顺序、实际测试 SHA 和结果；源提交及 PR 归属保持不变。临时 ref 不直接进入 main，也不代替任何源 PR 的 CI、Review 或集成门禁。任一 head/base 变化后，组合证据必须重新建立对应关系，不能仅凭旧 VerificationSet 通过就接受新组合。

启用 `policy.github.combined_verification_required` 时，在 `pr_pairs` 为每个 Test 和 Develop 任务配置一个独立配对，用 `verification_checkout` 固定同上所述的工作流与证据配置，用 `verification_checks` 固定必需检查。`verification.prepare` 以 Integrate App 创建只含该组合的独立 `verification/*` ref，默认按 Develop、Test 的顺序构造；已通过受保护集成进入当前基线的 Develop 保留来源引用。`verification.observe` 绑定该 ref 的实际检出及 workflow run、attempt 和 artifact。推送回执未知时用 `verification.reconcile` 核对远端提交，保留实际确认方式。阶段集成引用当时通过的组合证据，Candidate 仍逐个核验两条 PR 自身的合入与 Review。

无循环依赖的默认顺序：

1. Test 根据已确认需求/契约提出独立 draft PR，必要时展示旧实现上的失败复现。
2. Develop 独立实现，在自己的 PR 上通过既定 pre_review_checks，然后完成 Review。
3. 需求或策略要求联合验收时，对确定版本的 Test/Develop 进行 VerificationSet 验证；组合失败交对应角色修复。组合所需的提交尚未准备好时记录依赖等待，不错误分派修复或降低门禁。
4. Develop 满足自身 required checks、Review、必要组合验证及 MQ/串行集成条件后，先正常合入 phase。
5. Test 更新到最新 phase，独立运行 CI、完成 Review，然后经 MQ/串行集成合入。预期失败此时应有实际通过证据；若仍失败，继续诊断，不改变失败状态的含义。
6. 阶段门禁确认实现和必需测试均已集成，并重新检查阶段整体，才允许形成 Candidate。

如果一个任务无法采用实现先合的顺序，Leader 调整依赖或由 Integrate 拆出兼容前置变更，分别通过正常 PR 门禁后继续。默认策略不靠绕过检查或强制将 Test/Develop 合并成一个 PR 解决循环。

### E.4 用户反馈固化协议

1. 保存 Feedback：Candidate、需求编号、用户原文、环境和可观察行为。
2. Leader 分类：已有需求缺陷、新行为要求、Oracle 错误、环境/打包问题、纯疑问。
3. 新需求先确认范围并更新对应 Specs；纯疑问不启动修改。
4. Test 固化验收依据：自动回归案例优先；主观体验或不可控环境用人工步骤/参考标准。
5. 已有缺陷尽量证明案例在旧版本上失败；无法执行时写清缺失条件，不能伪造红灯。
6. Develop/Integrate 在独立 PR 中修复。Test 的验收/回归改动保持独立 PR；需要时通过 VerificationSet 验证修复与测试组合，再按 E.3 的顺序分别集成。Test 验证目标行为与受影响回归。
7. 生成新 Candidate。历史问题、测试及原始报告保留引用，报告只呈现当前有效结论。

这一流程落实用户的 Return 1 含义；不是每次反馈重写整套 Oracle，也不是跳过 Test 直接修改业务代码。

### E.5 Candidate Gate 与清单

必需条件：阶段范围任务及依赖闭合；该范围必需的业务实现 PR 和独立测试 PR 均已集成；需求到验收证据的映射可读取；最终 C 的集成 CI 通过且所有新增变更有有效 Review 覆盖；阻断项清零；所有目标平台安装文件可获取；安装/启动/核心路径验证通过或明确列出由用户完成的验收项；Leader 已编写或组织完成候选报告，并通过程序的事实与引用校验。VerificationSet 的成功不能代替测试 PR 已实际集成，也不自动生成阶段完成结论。

启用 SDD 时，另核验本次条目 change set、Oracle 输入快照与实际实现对应，规格正文结构和来源完整，候选未来 official/superseded 已冻结。程序检查可判定关系，Leader/Test 对语义覆盖留审查证据；不能只通过 Markdown 字段检查就推断所有行为已满足。

候选清单至少记录：

```yaml
schema_version: 1
candidate_id: phase-02-rc3
version: 1.2.0
project_id: proj-example
phase_id: phase-02
source_commit: <C>
source_tree: <tree-C>
main_base_sha: <B>
baseline_refs: {requirements: <req-ref>, specs: <spec-ref>, contracts: <contract-ref>}
spec_policy_ref: <project-sdd-revision>
effective_specs_snapshot: <effective-specs-digest>
candidate_specs_ref: <C>:docs/specs/official/
build:
  workflow_run_id: 12345
  run_attempt: 1
  workflow_revision: <workflow-ref>
  input_manifest: <toolchain-lockfiles-submodules-config-ref>
artifacts:
  - file_name: app.dmg
    size_bytes: 1000000
    artifact_id: 67890
    sha256: <final-file-digest>
    platform: macos-arm64
evidence_refs: [<ci-ref>, <review-ref>, <integration-ref>, <installation-ref>]
candidate_report_ref: <immutable-report-id>
```

版本号、编译进产物的 commit ID、签名和资源都在这里固定。`rc3` 是验收批次标识，可以与应用内部正式版本号不同；正式发布不能再把应用内部 rc 字符串改成 final。构建输入包含 lockfile、子模块、工具链及构建配置；摘要一致只是文件身份，不等于所有机器运行环境相同。

### E.6 main 晋升的严格首版策略

定义：B 为 Candidate 构建时已整合的 main，C 为实际构建的 phase 提交，M 为晋升后 main 合并提交。

1. 固定 C 并冻结本次 Candidate；其他开发可以在别的任务分支继续，不混入待验收候选。
2. 用户批准绑定 Candidate ID、每个文件摘要和规格版本。按项目策略同时取得发布授权，或记录 separate approval/hold。
3. 晋升时必须确认 main 当前仍为 B，或已经重新完成受控同步并生成获批的新 Candidate。首版保守地将未处理的 base 变化视为需要重新同步；不能依靠“看起来无关”自动忽略。
4. 创建/更新 promotion PR，覆盖最终合并结果的检查与批准证据。`base == B` 和预期合并结果树 `== tree(C)` 是晋升的前置门禁。原生 MQ 在实际 promotion merge_group 上检查，避免与其他未包含的变更一并晋升；串行替代要求受保护目标存在有效单写约束和严格的分支新鲜度检查，并在 M0/M3 验证竞争场景。无法满足这些前提就阻塞晋升，不先合并再把事后检查当替代。实际变更源码树应与 C 一致，不能手工修冲突后继续沿用旧安装包。
5. 使用保留历史的 merge 晋升，使 C 成为 main 可达祖先；若配置强制线性历史，应在 setup 选择与该策略相容的方式，不能临时绕过保护。
6. 合并后再验证真实 M 的树与 C 相同，并记录 B/C/M 关系；这是对前置门禁的复核。异常时停止发布并如实记录 main 已发生的变化。identity 模式依赖项目遵守保护规则、已声明单写条件和正常平台行为，不承诺管理员绕过保护后的强隔离。
7. Release Tag 固定指向实际构建提交 C；M 单独记录。不假定 Tag 必须指向 main 最新提交，也不通过重新构建 M 来保持表面 SHA 一致。

普通 merge 可以产生新 SHA，故 C 与 M 不必同值。若后续希望 squash/rebase 晋升，需要单独设计来源映射和历史策略；不纳入首版默认。[E3]

### E.7 发布状态与中断恢复

发布工作流只取回原始已批准资产并校验每个文件 SHA256，不再执行 build/sign/package。可以先建 Draft Release 并放好资产，再发布；可用 Immutable Releases 保护发布后资产和 Tag。[E4]

按以下逻辑操作分别记账：`ensure_tag(C)`、`ensure_draft_release(tag)`、`ensure_assets(candidate_digest_set)`、`publish_release`、`verify_downloaded_assets`、`verify_install_smoke`、`update_project_records`、`finalize_report`。每步固定目标与幂等键，不把它们作为一次无法恢复的长脚本。

发布后安装验证使用项目配置 `policy.github.release_smoke_workflow` 声明的 GitHub Actions workflow ID、仓库内 `.github/workflows/` 路径和各平台的必需 job。项目 workflow 从已发布的 Release 下载资产并实际安装、启动，可在发布时运行或对 Release Tag 手动触发。`release.smoke.observe` 接收 workflow run、attempt 和 receipt artifact ID。归档仅包含 `release-smoke.json`，记录 `schema_version: 1`、`release_id`、`tag`、`source_commit`、`workflow_run_id`、`run_attempt`，以及按文件名索引的 `installations`。每个文件记录 `asset_id`、`sha256`、`size_bytes`、`platform`、GitHub `job_id` 和 `installed`/`launched` 实际结果。workflow 应在失败时也上传回执。Controller 核对发布时间、指定 job、运行版本和下载字节，`release.advance` 消费匹配当前发布和策略的证据。[GitHub Actions 工作流运行与任务](https://docs.github.com/en/rest/actions/workflow-jobs)

若同名 Tag/Release 已存在，先检查 C、版本及资产摘要是否一致；一致则复用实际对象，不一致则阻塞，不能覆盖。若发布 API 返回不确定，按 Tag/Release ID 查询对账后继续。若发布后安装验证失败，保留“已经发布”的事实，健康状态设失败，按已批准策略处理修复版本或撤回；不能伪造未发布或自动删除已发布资产。

Actions artifact 的生命周期应覆盖候选验收和晋升窗口。产物过期且无法从其他可信位置取回时，旧批准不能授权重新构建的不同文件。重新构建产生新 Candidate。Leader 根据 GitHub Release 中的实际产物、下载验证结果和项目记录编写完整发布报告，可委托相关角色整理事实和章节。程序验证每个 Candidate/Release 文件摘要、状态和引用，不以自动填好的模板代替 Leader 的完整交付说明。

### E.8 GitHub 事件、权限与引导

本地服务默认出站轮询，以 ETag/游标/退避减少请求，不要求用户先搭公网 webhook。可配置 webhook 时验证签名和去重，事件只作为提示；关键门禁再次查询当前事实。网络断开不等于测试失败，不能循环修改业务代码。

角色 App 的 installation token 用于对应身份创建/更新 PR。当前 GitHub 的 Actions `GITHUB_TOKEN` 对事件链有抑制及特定 PR 事件需批准的规则；不能依赖它获得无人值守的等价行为，setup 必须验证真实链路。[E5]

权限模式及首版支持范围见 F.7.1。状态和交付报告显示实际模式及写入边界。可信发布和审阅门禁由程序控制与 GitHub 保护规则共同实现。

### E.9 来源

- [E1] [Codex GitHub Review](https://learn.chatgpt.com/docs/third-party/github)
- [E2] [GitHub Merge Queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)
- [E3] [Git merge](https://git-scm.com/docs/git-merge)
- [E4] [Immutable Releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)
- [E5] [GITHUB_TOKEN 事件规则](https://docs.github.com/en/actions/concepts/security/github_token)

## F. 角色规范、权限档位、人工配置与报告模板

本节定义未来 Skill 的规范与配置流程，不表示本轮已安装 Skill、创建 GitHub App 或修改仓库。MUST 表示必须满足的行为；其中明确的结构与门禁由程序校验，语义判断由责任 Agent 完成并留证。程序不宣称能够证明任意自然语言规范都被遵守。SHOULD 表示默认策略。核查日期：2026-11-30。

### F.1 角色包组织与读取规则

保持 Leader、Test、Develop、Integrate 四个推理角色。Controller、GitHub Actions、审阅适配器是程序组件，不增加新的业务 Agent 角色。

Skill 入口只承担项目绑定、角色识别、能力检查和文档导航。角色文件、工作流、故障处理、发布流程、报告模板按需加载；不把四个角色全文和历史执行日志同时注入每个 Worker。

建议未来包内映射如下（仅定义目标布局）：

| 路径 | 何时加载 |
| --- | --- |
| `SKILL.md` | 用户指定“你做 [project] Leader”或 Controller 启动角色任务 |
| `references/common.md` | 每个角色开始新执行实例时 |
| `references/roles/leader.md` | Leader 会话；可选后台决策任务复用同一规则 |
| `references/roles/test.md` | Oracle、验收、回归任务 |
| `references/roles/develop.md` | 实现、自测、业务修复任务 |
| `references/roles/integrate.md` | 架构、契约、CI/CD、集成、晋升任务 |
| `references/procedures/recovery.md` | 接管、恢复、输入证据不可获取时 |
| `references/procedures/release.md` | Candidate 构建、验收与发布晋升 |
| `assets/templates/` | Controller 生成 Task Brief 或报告时读取模板 |

角色定义随软件包版本发布；运行状态、凭据和每项目资源不写回共享 Skill 目录。

项目现有根/局部 AGENTS、SDD 与模板继续留在项目仓库。工作流档案保存实际采用的路径、格式/适配器版本、内容修订和可执行约束；模板可替换。编辑规格时加载适用的局部规则，不扩大它的目录作用域。H 节保留三个旧项目附件作参考；其中模型、固定实现器和模板布局不自动成为新项目政策。

### F.2 所有角色共同规则

1. 从 Controller 获取 `project_id`、`task_id`、角色、执行实例、任务授权和确定版本的 Task Brief。不得仅凭当前工作目录或最近对话猜测所属项目。
2. 输入包含关联需求及 Specs、架构/契约引用、依赖、修改范围、完成条件、目标分支和交付物；引用必须指向版本，不能仅写可变的“最新文档”。
3. 任务准备、状态转移、资源领取、结果提交、阻塞和检查点通过 Controller API/CLI 完成。Agent 不直接编辑运行数据库来宣布完成。
4. 状态无法证明时返回明确的 `BLOCKED` 意图、等待输入的原因或缺失证据，由 Controller 映射到 A.4 的正式状态，不捏造完成结果。
5. 仅修改任务授权范围内的文件。软权限模式下这是一条可审计约束；代理权限模式下另由程序校验。
6. 发生需求、契约、Oracle 或工作流策略变化时记录依据和影响范围；旧证据按影响范围失效。
7. 每个执行实例返回结构化结果：修改摘要、提交/文件引用、验证证据、未解决问题、下一步，以及必要的检查点引用。
8. subagent 未完成、未确认取消或执行状态不明时仍计入并行数量；仅排队未启动不计入活跃数。等待输入或暂停不等于结束；实际终止后由程序释放名额。普通 CI job 不作为另一个 subagent 重复计数。
9. 不自行删除已发布资产、覆写有效远端事实或降低门禁来让任务完成。恢复中的“放弃工作”指放弃不可验证的本地派生状态，远端已发生操作必须先对账。
10. 新建 subagent 必须先按选定配置组取得启动名额。需要再委派时同样登记或交 Leader 协调，不以子层级调用绕过 maxConcurrent；程序只承诺覆盖经过登记的调用。
11. 从程序获取当前有序 CandidateSet 和资源约束。按已确认的任务链回退，记录技术原因；容量不足排队，业务失败按原工程责任处理。不能通过换角色或 Harness 绕过任务前置条件。
12. 按确定版本的生效规格加本次获准变更执行任务；发现规则冲突时指出具体条目。普通风格调整由 AGENTS 管理，新增未支持的程序门禁不得仅凭 Markdown 编辑宣称已强制生效。

### F.3 Leader Rules

#### 职责与决策

1. 接受用户需求，整理需求原文、边界、非目标、优先级和验收要求；只对影响实现选择的真实歧义请求澄清。
2. 委托 Integrate 设计架构、技术栈和共享契约；组织用户要求的方案确认。已有有效确认可复用。
3. 管理 Roadmap、阶段 Specs、任务 DAG、任务优先级和交付预估。预估包含关键依赖、资源条件和不确定性，不以模型固定速度作保证。
4. 通过 Controller 获取预估可用有序候选、证据和容量；根据任务语义确定约束、筛选或有依据重排，形成 ApprovedFallbackChain 与明确 LaunchPlan。程序按链处理资源类 fallback 并重新检查名额；Leader 处理能力取舍和链耗尽，不逐次手工重复技术性判断。
5. 负责跨角色争议、范围变更、无法归因的问题、修复无进展和预算超限决策。已知技术故障交给责任角色处理。
6. 维护需求、计划、决策和交付报告；检查跨文档一致性。开发结束后从 GitHub 拉取实际 artifact，核对版本和摘要，撰写或委托编写报告并复核后交付。各角色维护受影响文档，Leader 不重复改写所有文档。
7. 只根据 Controller 的证据确认阶段完成。普通 LLM 文本“已完成”不是合并或发布授权。
8. 按当前项目工作流登记需求来源、完整需求入口与进度；保证规格编号和验收齐全。对实际开发工作包建立 Oracle 前置边；是否要求独立 Harness 使用当前明确策略，不继承旧范本的固定模型。已有有效实施授权不重复请求批准。
9. 共享维度规格按条目分配所有权；文本冲突可交 Integrate，语义与需求争议由 Leader 裁决。检查 `official@main` 与候选快照的差别，确保晋升无需补改规格文件。

#### 会话行为

1. 分派后继续处理依赖、冲突、CI/Review、文档等可推进事项；有工作可做时保持协调，不以“已经分派”作为结束 turn 的理由。
2. 当前 turn 内可使用 wait/完成事件接续，用户可 steer，Leader 在合适节点回应。只有无可推进工作、只剩等待且任务存活与恢复路径明确时才可结束 turn；不要求自动开启新 turn 或旁路弹出交付物。
3. 用户在同一会话继续讨论时，先判断是解释性问题还是新的执行指令。讨论本身不自动改变已批准基线。
4. 范围变更写成变更请求，由 Controller 标记受影响任务；未受影响工作继续。
5. 返回会话或接管项目时先读取精简的状态摘要和待决事项，再按需查看证据。旧推理过程不作为必须迁移的数据。

#### Review 与交付

1. 当前 PR 的必需 CI 通过后，由程序请求 Codex Review，记录目标 PR head、请求 ID 和结果证据。
2. 有效且未解决的 P0/P1，以及已确认的需求、验收、契约或约束违反，均阻断集成。
3. P2 及以下可延期的前提是不违反当前交付承诺；记录责任人、延期理由和后续任务。
4. 审阅未完成、超时、失败或过期不能视为通过；模型误报要记录处置依据。
5. Candidate 通过阶段门禁后，获取实际安装文件并完成候选报告，再提交给用户。可委托 subagent 写作，Leader 仍负责复核。用户确认绑定 Candidate ID 和文件摘要。
6. 用户反馈先分类；功能缺陷或新行为要求先由 Test 固化可重复的验收/回归案例，再由 Develop 修复。无法自动化的体验要求由 Test 固化人工验收步骤。
7. 发布所需用户授权可与 Candidate 验收一并取得；已明确授权发布后不另加重复确认。仅“看起来不错”等不明确反馈不能被扩张为未授权发布。

### F.4 Tester Rules

1. 依据需求/Specs 和明确的行为契约定义 Oracle，不从当前实现反推“正确答案”。
2. 维护需求到 Oracle、测试案例、人工验收项的映射；区分正常行为、错误路径、状态和权限约束。
3. 先定义 Oracle，再与 Develop 并行实现可执行测试。Oracle 记录调用模型/effort、输入快照和输出引用；启用不同 Harness 策略时额外检查独立性。该 Oracle 完成后才启动实现 subagent。未知实际能力如实注明，不把配置组名当实际 Harness。
4. 功能尚未实现造成的预期红灯记录为关联依赖未完成，不能直接认定为测试缺陷。
5. Test 与 Develop 默认保留独立 commit、分支和 PR。预期红灯关联具体待实现行为与实现任务；不得为让测试 PR 提前变绿而削弱断言或禁用验收。必要的组合验证只建立引用关系或临时验证 ref，不改变源 PR 归属。
6. Oracle 修订必须有需求依据；由 Test 修订，需求解释争议交 Leader 裁决。Develop 可以提出修订建议。
7. 用户反馈被确认后，先产出失败复现/新增验收案例并标注所依据需求版本，再交 Develop 修复；包装和环境问题可以由 Integrate 修复，但验收依据同样先固化。
8. 负责独立验收、回归测试、必要的实际交付物验证和人工验收指引。自测未覆盖的事项直接标明待确认。
9. 输出测试代码引用、执行环境、实际命令/入口、结果、证据链接、未覆盖项。维护测试及验收文档。

### F.5 Developer Rules

1. 按 Task Brief 的有效规格快照、架构和契约实现业务代码，承担模块内部设计与开发自测；所需 Oracle 前置满足后才能启动实际实现。
2. 使用独立工作区/任务分支；共享文件或契约变化先通过协作流程协调，不静默分叉接口语义。
   默认使用独立于 Test 的 commit 和 PR；读取尚未合入的 Oracle/测试引用，必要时参加关联验证，不把测试工作吞并成自己的提交。
3. 可以建议修改 Oracle，但不得自行降低、禁用或重新定义独立验收标准。
4. 修复用户反馈时读取 Test 固化的复现案例或人工验收步骤；修复后证明原问题不再出现，并执行受影响回归。
5. 在最终提交前清理中间产物、更新受影响实现与使用文档、完成自检；随后提交 CI 和 Review。启用用户 SDD 时，对应规格条目和实现放同一 PR，独立 Test PR 不并入；有限设计选择写入所属维度的设计决定，必要的 official/superseded 未来快照在候选前准备完。
6. CI/Review 后发生新提交，通知 Controller 使受影响证据失效。不得复用无版本关联的历史绿灯。
7. 实现受阻时报告最小复现、当前提交、已排查结果和需要哪类输入，避免把完整日志当成交接摘要。
8. 交接前保存 WIP commit 或持久 patch；输出恢复所需的最小上下文。不得把临时进程仍在运行视为持久化完成。

### F.6 Integrator Rules

1. 负责架构、技术栈、共享接口与行为契约、构建环境、CI/CD、技术集成和发布晋升实现。
2. 与 Leader 联合校正 DAG：先提出架构和契约，再确认可并行边界、共享资源和集成顺序。
3. 建立 PR CI、阶段集成验证、Candidate 构建验证和 Release 晋升工作流。CI 运行由确定性程序执行。
4. 诊断环境、依赖、构建、打包、签名和集成故障；业务问题交 Develop，验收定义问题交 Test，争议交 Leader。
5. 维护受保护 phase 分支及依赖感知的合并队列；协调文本冲突，业务语义冲突由 Leader 按需求裁决。
6. 修复基础设施不能通过删除必需检查、改变 Oracle 或放宽门禁完成；策略变更必须独立记录依据和受影响范围。
7. Candidate 构建前整合当前 main 的必要变更，记录实际源码、构建输入及摘要。版本号、签名及影响文件字节的动作在验收前完成。
8. 验收后的 main/phase 变化若引入 Candidate 未包含的内容，停止晋升，整合后形成新 Candidate；复用仍有效证据，重新执行受影响验证。
9. 晋升记录 Candidate 来源与最终 main 的关系。正式 Release 发布已验收的文件，不重新构建或修改文件字节。
10. 维护架构、契约、环境和 CI/CD 文档。产物与发布的实际完成状态从 GitHub/构建系统读取，而不靠日志猜测。
11. 接入项目 SpecWorkflowProfile、模板解析、规格结构检查与 activation_ref 策略；维护实际采用 Harness 的探测适配器、证据和错误分类，不自行修改业务约束或 Oracle 资源偏好。

### F.7 GitHub 身份与权限实现档位

#### F.7.1 首版支持 identity

`permissions.mode: identity`：四个角色各对应一个长期 GitHub App；同一角色的多个 Worker 用 `task_id / agent_instance_id / attempt` 区分。Controller 提供按仓库缩小的短期 token，角色规则、工作区范围检查和分支门禁负责约束。私钥仍由凭据服务保存，避免进入 Agent 对话和任务文件。

本文的「软约束」（`soft`）指 `identity` 模式下的任务范围检查。持有仓库写凭据的 Agent 可以直接向其有权写入的分支提交。CoCo 检查变更范围并阻止有越界改动的 PR 集成，GitHub 分支保护按仓库配置生效。已发放的凭据仍受其授权范围和有效期约束。GitHub 的 Contents 写权限也涵盖创建 Release 所需的权限。[G4][G5]

`permissions.mode: brokered`：Agent 不取得原始写 token，Controller 代理 Git/API 写操作并核对角色、任务、路径、分支、expected SHA 和授权。需要强化门禁来源时，可以给 Controller 增设服务 App；这只是程序身份，不是第五个推理角色。若 Agent 仍能通过同一 OS 用户读取凭据或直接改数据库，这仍不是强安全隔离；强化时另设凭据服务、进程和文件访问边界。

首版遇到 `brokered` 配置时，诊断明确指出该模式尚未支持。Controller 停止为该项目发放新的 GitHub 写凭据，并阻止该项目经 CoCo 发起 GitHub 写入。

#### F.7.2 初始授权轮廓

下表用于生成安装方案，实际 manifest 根据实现使用的 endpoint 精简；本表不是 GitHub 支持目录权限的声明。

| 身份 | 常见所需 GitHub 权限 | Controller 逻辑授权 |
| --- | --- | --- |
| Leader | Contents（文档写入时 write）、Issues write、Pull requests write、Actions read；Projects 按目标项目单独配置 | 需求/计划/报告、任务管理、经门禁的协调动作 |
| Test | Contents write、Pull requests write、Actions read | 测试与验收文档、相关任务 PR |
| Develop | Contents write、Pull requests write、Actions read | 业务实现、自测、受影响模块文档 |
| Integrate | Contents write、Workflows write、Pull requests write、Actions write（需要 dispatch/retry 时）、Checks write（签发原生队列门禁）、Merge queues write（原生队列入队） | 架构/契约/流水线、集成和已授权发布 |
| Controller 服务身份（增强模式可选） | Checks/Commit statuses write，其他仅按实际代理动作授予 | 可信门禁、受控写入；凭据不给 Worker |

运行期角色 App 默认不请求仓库 Administration。仓库保护配置由一次性安装/引导阶段在已有管理员授权下完成。Installation token 当前有效期一小时，可进一步限制仓库和权限子集；程序负责续期，不能硬编码 token 字符长度。[G6]

`branch.push` 由 Controller 用任务角色 App 推送已核验、已结束的尝试产物。首次推送要求绑定的 `feature/` 分支在远端不存在，后续更新要求远端仍位于该任务上次确认的 SHA，且新提交包含该 SHA。推送响应不明确时，`branch.push.reconcile` 只读取该分支的实际 SHA；对账可确认目标提交已落地，无法单独证明远端写入者身份。令牌由 Controller 持有，Git 子进程经环境接收。

### F.8 必须由用户配置、确认或参与的内容

“需要人类确认”指账户归属、信任、认证或产品验收不能由程序自行决定，不代表所有页面都必须由人手填。已有明确授权和有效管理会话时，Agent 可以准备配置、执行 API 或辅助填写浏览器表单。

| 配置项 | Agent / 程序可准备或执行 | 用户必须决定、提供或完成的部分 | 必需性 |
| --- | --- | --- | --- |
| GitHub 账户、组织与目标仓库 | 读取仓库能力、生成配置建议；有授权可创建仓库 | 确认归属、公开/私有与允许访问的仓库范围 | 必需 |
| 四个角色 GitHub App 注册 | 生成 manifest、创建注册页面、处理回调、换取 App ID/密钥并安全保存 | 确认所有者、名称与权限；缺少登录会话时完成登录/MFA；有管理会话并明确授权时可代理填写/点击 | 必需，既有 App 可复用 |
| GitHub App 安装 | 打开预选安装入口、检测 installation ID、验证仓库访问 | 确认安装及仓库范围；组织策略要求时由 owner 审批 | 必需 |
| App 权限扩展 | 生成新旧权限差异并更新配置 | 有权账户批准新增权限；不能由程序把未批准权限当成已生效 | 按需 |
| Harness 与模型账户 | 检测安装版本、读取适配器能力、生成配置并运行小型探针 | 登录 Codex/DSH/agy 等所需账户，完成设备授权/MFA；确认订阅或 API 成本 | 必需 |
| 模型资源与并发预算 | 按 schema 读取/校验/热加载资源文件；用 /models 或鉴权存在性初筛；准备 fallback；可生成显式格式迁移 | 提供实际资源入口、凭据和并发预算；原样例无需全部配置，真实推理探针另受预算约束 | 必需 |
| 项目 SDD、模板与 Oracle 政策 | 读取当前规则、选择或生成 profile/template 适配，记录版本；旧样例仅作参考 | 只裁决已有信息不能确定的实质取舍；不要求确认或补齐旧模型链，不强制使用旧模板 | 按实际项目接入；已有有效授权可复用 |
| Skill/MCP/CLI 接入 | 生成每个 Harness 的安装配置，有文件写权限时自动安装与自检 | 仅当 Harness 要求时确认信任、启用连接或重新连接；不要求重复手改所有配置 | 必需 |
| 本地 daemon 运行 | 安装服务定义、启动、健康检查、卸载 | 系统提示要求时完成授权；随登录启动由用户选择，也可按需启动 | 使用本地状态/后台服务时必需；自动启动可选 |
| CI/分支保护/MQ | 生成并提交工作流，已有 admin 凭据时配置并验证保护规则 | 确认保护策略；无管理权限时由仓库管理员执行或授权 | 必需；原生 MQ 可替换 |
| 原生 MQ 套餐 | 查询仓库归属和能力，选择受控串行合并后备实现 | 若要使用不可用的原生 MQ，是否升级套餐由用户决定 | 可选，无需为 MVP 强制升级 |
| Codex GitHub Review | 生成仓库审阅规则、验证连接和触发路径 | 连接账户和仓库，确认 Review 额度，正式使用前关闭自动 Review，保留 CI 后请求 | 采用 Codex Review 时必需 |
| `@codex review` 触发身份 | 使用计划采用的 App 身份做完整探针，核验请求、完成证据及 SHA | 若服务拒绝 App 身份，用户决定是否授权受限用户身份，或接受明确替代审阅方式 | 必须验证，不默认可用 |
| Actions 运行额度/自托管 Runner | 安装配置、标注资源需求、健康检测 | 费用与机器访问授权；机器离线不能由 Agent 解决 | 按平台必需 |
| 发布签名、平台证书 | 生成签名流程、凭据引用与检查 | 购买/创建所需开发者账户、提供签名身份或完成设备确认 | 产品需要签名时必需 |
| 网络与 Webhook | 默认用出站 API 轮询；可选配置 webhook 接入和验签 | 使用公网入口/隧道时确认暴露范围与网络账户 | Webhook 可选 |
| 设备迁移 | 导出不含密钥的迁移包、恢复已上传证据、执行恢复计划 | 提供迁移包/私有数据，重做新设备账户认证；确认旧设备无法恢复时的放弃范围 | 迁移时 |
| Candidate 验收与发布授权 | 生成具体安装包、验收步骤和待确认项，绑定确认记录 | 验证产品，并确认这一 Candidate 可发布；已明确的一次授权可覆盖随后自动发布 | 每次需要用户验收的版本 |

#### F.8.1 GitHub App 创建可自动化的边界

推荐提供 `setup github-apps` 向导，使用官方 App Manifest flow。程序预置角色权限、事件和回调；账户所有者在 GitHub 注册页面确认 App，随后程序用临时 code 换取配置并存入本地凭据服务。无需要求用户逐项抄写 App ID、webhook secret 和 PEM。[G1]

App 注册与 App 安装是两步。安装时选择账户/组织、仓库范围及权限；某些组织必须由 owner 审批。Repository admin 的安装能力受 App 请求的权限与组织策略限制，不应保证任意仓库管理员都能完成全部安装。[G2][G3]

向导应避免把回调 code、PEM、client secret 输出到聊天、Issue、报告或可迁移的普通配置文件。纯 installation-token 用途不必额外引入用户 OAuth 授权；需要用户身份触发外部服务时才启用相应路径。

#### F.8.2 CI/MQ 的引导验证

1. 检测原生 MQ 可用性：官方当前范围是组织所有的公共仓库，以及 GitHub Enterprise Cloud 组织所有的私有仓库。不可用时选择 Controller 串行合并，不阻塞整个产品实现。[G7]
2. 为实际 phase 目标分支配置保护与队列；经典保护规则使用 `*` 模式不能直接启用 MQ。工作流包含 `pull_request` 和 `merge_group`。[G7]
3. Worker 创建/更新 PR 使用角色 App installation token。当前官方文档说明，由 Actions `GITHUB_TOKEN` 创建/更新的 PR 在特定活动类型下会产生需要批准的 workflow runs；普通 push 链也有抑制规则，不能假设自动触发完全等同于 App token。[G8]
4. 在测试仓库做一次“App push → PR CI → CI 后 Review → 合并队列/串行集成”的能力验证；记录实际的 token 类型和结果。
5. GitHub required checks 可固定预期 App 来源；若启用可信 Controller 门禁，禁止由普通 Worker 写同一来源凭据。[G9]

#### F.8.3 Codex Review 配置与待验证项

官方支持连接仓库后通过 PR 评论 `@codex review` 请求审阅。正式使用前由用户在 [Codex Review 设置](https://chatgpt.com/settings/code-review)关闭适用的仓库 `Review code → Automatic review` 和个人 `Personal preferences → Automatic review`。两处都可能提前触发，实际开关状态由用户确认。[O1]

官方页面并未承诺任意第三方 GitHub App bot 评论都能触发 Codex。必须使用实际部署身份验证，不能用“API 成功发表了评论”代替“Review 已开始并完成”。没有可靠完成证据时进入 `BLOCKED(reason=review_unconfirmed)`，不将超时当作通过。

官方当前说明 GitHub Codex Review 主要报告 P0/P1。系统的 P2 及以下记录也可来自 Test、内部审阅或用户反馈；不得把“没有 Codex P2”解释为“不存在延期问题”。[O1]

### F.9 候选版本交付报告模板

以下保留用户原模板的交付摘要、需求实现、遗留事项、自测报告与人工验收指引，增加版本与证据绑定。状态使用“通过 / 有条件通过 / 未通过 / 待验证 / 不适用”，不使用只有颜色或符号才能理解的表达。

```markdown
# 候选版本交付报告

## 交付摘要

| 版本 | Candidate ID | source commit | 安装与构建 | 结论 |
| --- | --- | --- | --- | --- |
| <version> | <candidate_id> | <完整 SHA 或唯一链接> | <平台、下载链接、安装文件 SHA256> | <结论> |

## 版本与证据

| 项目 | 记录 |
| --- | --- |
| 报告 ID / revision | <不可变报告引用> |
| Requirements / Specs / Contracts | <各自的版本引用> |
| source tree / main base | <SHA> |
| 构建 | <workflow run ID、attempt、构建输入引用> |
| 产物 | <artifact ID、文件名、字节数、每个文件摘要> |
| CI / Review / 集成检查 | <已验证版本及不可变证据引用> |
| 验收范围 | <本次必须确认项、可延期项> |

## 需求实现

| 需求 | 来源 | 状态 | 实际行为 | 假设/选择 |
| --- | --- | --- | --- | --- |
| R1 | <需求原文的版本化链接与位置> | <状态> | <Implementation Summary> | <影响行为的已采纳选择，可空> |

## 遗留事项

| 事项 | 等级 | 结论 | 原因 | 是否阻断 | 责任人/后续任务 |
| --- | --- | --- | --- | --- | --- |
| <事项> | <P0-P4> | <处置> | <依据> | <是/否> | <引用> |

## 自测报告

### Env A

环境：<OS/架构、关键运行依赖、安装方式、测试数据版本>。

| 需求 | 状态 | 预期行为 | 测试结果 | 待确认项 | 证据 |
| --- | --- | --- | --- | --- | --- |
| R1 | <状态> | <Expected Behavior> | <实际结果> | <无法通过自测确定的事项> | <run/log/report> |

## 人工验收指引

### Env A

#### R1

前置条件：<明确输入和初始状态>。

1. <操作>
2. <操作>

| 条件 | 操作 | 预期行为 |
| --- | --- | --- |
| <条件分支> | <操作> | <可观察的预期结果> |

## 验收反馈

验收对象：<candidate_id + artifacts digest>。
反馈需关联需求编号、环境、复现步骤和观察结果。
用户的验收及发布授权由 Controller 独立记录；生成报告不自动产生授权。
```

### F.10 正式版本交付报告模板

```markdown
# 正式版本交付报告

## 参考版本

引用候选版本交付报告：<report_id、revision、不可变链接>。
已验收 Candidate：<candidate_id + artifacts digest>。
验收和发布授权：<decision_id、确认者、时间、授权范围>。

## 发布结论

| 版本 | source commit | main promotion commit | 状态 | 平台 | Release |
| --- | --- | --- | --- | --- | --- |
| <version> | <SHA> | <SHA> | <状态> | <平台> | <发布链接> |

### 产物一致性

| 文件 | Candidate SHA256 | Release SHA256 | 校验结论 | 发布后验证 |
| --- | --- | --- | --- | --- |
| <filename> | <digest> | <digest> | <一致/不一致> | <下载/安装/冒烟检查证据> |

### Release Note

<概述该版本面向用户的变更、兼容性与必要升级说明>。

## 项目管理

### Local Docs

| 文档路径 | 状态 | 摘要 | 已知风险 |
| --- | --- | --- | --- |
| <相对路径与revision> | <状态> | <更新了什么> | <未记入内容及原因，可空> |

### GitHub

| 项目 | 状态 | 摘要 | 已知风险 |
| --- | --- | --- | --- |
| <Issue/PR/Project ID或链接> | <状态> | <实际完成的更新> | <尚未完成的记录及原因，可空> |

## 剩余事项与交接

<保留的非阻断事项、后续任务、支持边界和最近可恢复 checkpoint>。
```

报告由 Leader 根据实际产物与结构化证据编写，或委托 subagent 后由 Leader 复核；程序可提供数据表和模板并检查缺项，但模板填充不等于报告完成。发布文件尚未上传成功时不得写“正式发布完成”；PR 已合并但 Release 尚未完成时分别列状态。原文来源链接固定 commit 和锚点，避免引用漂移。

### F.11 引导与角色验收用例

| ID | 验收场景 | 预期 |
| --- | --- | --- |
| SETUP-01 | 无 GitHub 管理授权 | 可生成配置和待办，不声称安装完成；只阻塞依赖此授权的动作 |
| SETUP-02 | 用户通过 Manifest 注册四个 App | 自动保存必要标识与凭据引用，聊天和报告不含密钥 |
| SETUP-03 | 私有仓库没有原生 MQ | 使用已验证的串行集成策略，不要求套餐升级 |
| SETUP-04 | App 评论成功但 Codex 无完成响应 | 标记 Review 被阻塞，不进入合并 |
| SETUP-05 | 用 App 身份创建/更新 PR | CI 自动启动；若仍需批准则判定此部署不满足无人值守验收 |
| ROLE-01 | 用户报告已承诺功能缺陷 | Test 先固定失败复现，再 Develop 修复，记录需求与测试对应关系 |
| ROLE-02 | 用户报告主观体验问题 | Test 建立人工验收步骤/参考标准，不能伪造自动测试通过 |
| ROLE-03 | Develop 请求修改 Oracle | 转 Test 处理；修订有需求依据及旧证据失效记录 |
| ROLE-04 | P2 违反当前明确验收要求 | 仍阻断；不能仅凭优先级延期 |
| ROLE-05 | `identity` 模式 Worker 可持有短期写凭据 | 状态及交付报告显示 `identity`，并说明凭据作用范围和文件范围检查的边界，见 AT-61 |
| ROLE-06 | Candidate 验收后 main 内容前进 | 按严格首版策略停止旧候选晋升，整合并生成新 Candidate，不能只改报告 |

### F.12 官方资料

- [G1] GitHub App Manifest：<https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest>
- [G2] 安装自有 App：<https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app>
- [G3] 安装权限与组织审批：<https://docs.github.com/en/apps/using-github-apps/installing-a-github-app-from-a-third-party>
- [G4] App 权限：<https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app>
- [G5] Releases API：<https://docs.github.com/en/rest/releases/releases>
- [G6] Installation token：<https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app>
- [G7] Merge Queue：<https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue>
- [G8] GITHUB_TOKEN 触发规则：<https://docs.github.com/en/actions/concepts/security/github_token>
- [G9] Rulesets 与检查来源：<https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets>
- [O1] Codex GitHub Review：<https://learn.chatgpt.com/docs/third-party/github>

## G. 实施次序、测试要求和待验证事项

### G.1 内核表与一致性边界

以下为逻辑表契约，实际 SQL 由实现者按所用 SQLite 版本生成并迁移。项目实体使用 `project_id` 外键；资源池、适配器及全局设置属于本机 authority 命名空间，不虚构某个项目作为其所有者。

| 表/实体组 | 关键内容与约束 |
|---|---|
| `projects / workspace_bindings / authorities` | 稳定项目身份、本机路径绑定、当前 epoch；一个项目一个有效本机 authority |
| `runs / baselines / plan_revisions` | 阶段、控制状态、版本化需求/架构/规格；CAS 更新当前引用 |
| `tasks / task_edges / verification_sets` | 独立任务/PR、role、输入摘要、完成策略；验证集固定各源 PR head 与 base，不改变归属；单独校验启动依赖 DAG |
| `attempts / task_claims` | Attempt 不可变输入、执行 handle；`task_claims` 在有效 task revision 上唯一，取消/失联未对账前不重派 |
| `resource_snapshots / resource_observations / candidate_sets / fallback_chains / launch_plans / subagent_slots` | 原始配置及 schemaVersion/内容 revision/规范化语义摘要、低成本观察、有序候选、批准链、reserved/active 名额；启动前原子预留，终态确认后释放 |
| `spec_profiles / instruction_snapshots / spec_entries / spec_change_sets / oracle_records` | 项目规则与路径作用域、内容修订、获准变更及生效引用、Oracle 输入/执行来源；Markdown 正文为可定位输入，数据库保存可重建投影及批准事件 |
| `objects / object_refs / checkpoints` | 内容寻址元数据、引用关系、可恢复 frontier；引用对象写入完成后才登记 |
| `evidence / findings / gate_evaluations` | 原始结果、来源、版本、处置；门禁求值固定所用证据集合和 policy revision |
| `candidates / candidate_assets / acceptances` | 不可变候选内容、文件摘要、可追溯用户决定；修改内容另建候选 |
| `release_operations / external_operations` | 真实发布事实和逐步副作用；逻辑 idempotency key 唯一；保存远端 ID |
| `commands / events / outbox` | request 去重、项目递增事件序号、可恢复待办；与状态变化同事务写入 |
| `session_bindings / inbox_deliveries` | 会话订阅、每订阅游标、投递/展示确认；与业务完成状态分离 |
| `feedback / change_requests / decisions` | 用户原文引用、分类、适用范围、影响分析与有效决策版本 |

对象文件使用临时文件写完、flush 后原子 rename 到摘要路径，再在短事务登记引用；崩溃留下的无引用文件可延迟清理。不能在数据库已提交后才开始保存唯一的结果正文。大文件按实际平台可用的持久化机制完成落盘；检查点只有在所有必需对象可读取且摘要正确时才有效。

`request_id` 的幂等范围至少为 `(authority_id, caller_identity, request_id)`，同键同内容返回原结果，同键不同内容返回冲突；检查已提交命令的幂等记录先于普通版本冲突判断。事件序号由数据库事务分配，不用系统时钟排序。业务对象 revision 与控制 revision 分开，避免一次无关进度更新使所有前台提案失效；命令注明它依赖哪些对象版本。出现相关版本变化时重新评估，不能宽泛地忽略 CAS 冲突。

MVP 使用有限状态转换表加命令处理器，不要求引入完整通用工作流引擎或所有历史状态均由 event sourcing 回放。事件是审计和通知依据，结构化状态是当前执行依据；恢复需查询远端事实，不能只重放事件。

### G.2 程序模块与发行边界

| 模块 | 内容 |
|---|---|
| `domain/` | 状态枚举、合法转换、任务类型、证据有效性、Candidate/Release 不变量 |
| `application/` | Command handlers、计划/恢复/发布用例、事务与授权检查 |
| `storage/` | SQLite repository、迁移、对象存储、在线快照与保留策略 |
| `scheduler/` | READY 求值、有效批准链的公平排队、名额预留与按错误分类的有界重试/fallback；不突破任务语义约束 |
| `resources/` | 按版本 reader/validator/normalizer、显式 migrator、热加载；models/key/Host 低成本初筛、可选诊断、CandidateSet |
| `specs/` | SpecWorkflowProfile、局部规则引用、模板结构解析、条目变更集、Oracle 前置和生效投影 |
| `runtime/` | Runner supervisor、启动 ticket、进程树、日志 spool、结果收集 |
| `adapters/harness/` | 原生执行句柄登记/观察、通用 CLI Runner；实际采用路径的小型探测适配器，reattach 按能力接入 |
| `adapters/conversation/`（可选） | 有公开能力时增加通知/turn 协调；不要求重做聊天前端 |
| `adapters/github/` | App 凭据引用、PR/CI/Review/MQ/Release 对账 |
| `transport/cli`、`transport/mcp` | 同一服务的两个接口；错误和数据契约一致 |
| `setup/` | doctor、资源导入、App Manifest 向导、部署能力报告 |
| `skill/` | 按角色拆分的规范、流程索引和模板；不保存运行状态 |

先打通 `deliveryctl`，便于不依赖任何模型验证状态和恢复，再暴露 MCP。这仍然是同一个产品的实施次序，最终用户入口保留 Skill + MCP。可把 CLI、daemon、MCP facade 与 Skill 作为同版本发行物；升级时检查 schema/adapter/Skill 兼容性，不能只升级 Prompt 却保留不兼容程序。

### G.3 M0：先验证会决定产品可行性的边界

1. 无损读取 legacy-v0/v1 配置，在实际选用路径用 /models 或适用凭据存在性完成初筛，允许无真实推理和健康检查。Leader 确定计划后验证实际启动、并发记账及故障 fallback。项目确实要求不同 Harness 时才验证相应组合，不因旧示例列出多个模型而要求全部配置。
2. 验证当前 turn 的 wait/完成事件和用户 steer：Leader 能继续协调并在合适节点回应；无需额外原会话主动通知接口。
3. 分别记录结束 turn、MCP 断开、Host 退出时的子任务存活与恢复方式。仅无可推进工作且恢复路径明确时才可 yield；不支持时保持本轮等待，不判整个产品 BLOCKED。
4. 使用计划部署的真实 GitHub App 身份，验证 PR CI 和 `@codex review` 的请求、完成信号、版本归属；探测应使用授权测试仓库。
5. 验证 headless 登录缺失、权限请求、取消、结构化结果以及按明确 session ID 恢复。
6. 生成 `CapabilityReport`：版本、测试方法、证据、通过/不支持/未知、对产品行为的影响。外部服务不可达写 UNKNOWN；不能当成接口不存在或能力通过。
7. 用 H 节的参考 profile 或项目实际模板验证路径作用域、条目解析、Oracle 前置、same-PR 关系及生效 ref。旧 SDD 模型链和模板不是部署要求；实际资源以当前 orchestrator 为准。验证等价 schema 迁移保留 option 身份和任务有效性。

M0 不是额外的人类批准流程。已有环境与授权可立即做探针；缺少真实账户时先完成无账户测试、配置生成和明确的下一步，实际登录/授权保留为依赖项。

### G.4 M1–M4 的实现和验证

| 阶段 | 首要实现 | 退出证据 |
|---|---|---|
| M1 内核 | CLI、状态/对象存储、模拟 Runner、跨项目准入、schema 兼容/迁移、宽松初筛/fallback/热加载、项目 profile 与 Oracle 前置、checkpoint | 两项目并行；不支持版本/无效配置/重复启动/规则版本/崩溃恢复；无真实模型费用 |
| M2 会话 | MCP、当前项目实现和 Oracle 策略所需登记/Runner、按需 Skill、Inbox；通知/后台 Leader 可选 | Leader 持续协调、wait/steer 可用；实际项目约束可执行；符合条件时可结束 turn；事件不丢 |
| M3 Candidate | 角色 App、独立 Oracle 和 Test/Develop PR、规格随实现 PR、预期失败归因、CI→Review→集成、Candidate | Leader 获取安装文件并完成报告；规则和证据绑定正确对象，phase/main 规格生效关系可追踪 |
| M4 发布恢复 | Test 先固化反馈、批准绑定、main 晋升、原产物发布、私有交接包和远端恢复 | 相同字节 Release；发布途中崩溃对账；新设备从可靠 checkpoint 继续 |

测试按风险分层：纯门禁/调度逻辑用模拟器；Runner 用临时子进程；恢复用明确故障注入点；GitHub/Review/原生等待路径用少量真实端到端用例。重点测试重复、乱序、丢回执、状态变化和中断；不为每段角色文字生成与实现同构的形式测试。

用户配置从 setup 逐项验证：检测 → 生成具体方案 → 已授权范围自动执行 → 必需人类动作 → 再验证。某个项目签名证书缺失只阻塞该项目发布，不停止其他项目的状态查询和开发。

### G.5 首版待验证项和已确定的处理方式

| 项目 | 未确定内容 | 已确定的处理 |
|---|---|---|
| 现有聊天 Harness | wait/steer、完成接续、可选 yield 后恢复 | M0 验证持续协调路径；自动新 turn/主动通知可选，不使用私有聊天数据库 |
| 实际 Harness | 可执行入口、调用参数、生命周期和返回协议 | 初筛仅需 models/key/Host 任一线索；实际启动计划另由 Leader 完成，不猜命令或私有 API |
| 用户样例模型和旧 SDD 链 | 均来自参考材料，可能与实际环境完全不同 | 不建立内置模型白名单、不要求部署旧链；加载当前资源文件及项目选择策略 |
| 配置和模板演进 | 后续 schema 或模板布局变化 | 资源使用 D.10 版本化 reader/迁移；模板使用 H 的 profile/adapter 兼容规则，未知版本明确诊断 |
| Codex GitHub Review | 指定 App 身份是否能触发；无发现时如何可靠辨认完成 | 实测且保存证据；不支持时配置阻塞或已授权替代身份 |
| 仓库合并策略 | MQ 可用性、phase 规则、main 晋升保留历史方式 | doctor 检测；有队列用队列，否则串行集成；配置必须与晋升协议相容 |
| 安装产物 | 目标 OS/架构、签名、运行依赖、包类型 | 每项目按 Specs 配置；产物报告不推断不存在的平台支持 |
| 多设备恢复 | 私有输入和旧写权限是否能获得/撤销 | 选择可用闭合 checkpoint；旧 authority 未隔离前只读恢复 |

这些是部署输入或平台能力探针，不是把状态模型、职责和发布协议留给下一会话重新设计。实现者可调整内部模块细节；改变 Leader 选择权、条件性 yield、独立 PR、证据门禁、原产物发布和恢复策略时，必须记录需求影响。

### G.6 文档追踪与维护

实现仓库中的需求、设计、Task Brief、决策、测试和报告按稳定 ID 互相引用。提交后更新的是受影响文档与当前索引，不要求每次重复改写全部文档。

候选前完成会改变源码树或安装文件的文档/元数据更新。正式发布报告若需记入仓库，默认另做后续文档提交或独立记录，明确它不是本次已构建源码 C 的一部分；Release 资产依然对应 C。候选报告自身可置于构建证据对象或项目记录，避免把报告引用写回源码后导致递归重建。

最终实现交付须附：支持平台、等待/steer/可选 yield 的实际行为、权限模式、能力测试结果、未完成的人工配置、验收结果、剩余事项以及从崩溃/换机恢复的操作指引。

## H. 项目规格策略、Oracle 前置条件与规格生效

本节按用户最新澄清使用三份历史项目范本：它们在原项目中的位置分别为 `docs/specs/AGENTS.md`、`docs/workflow/sdd.md`、`docs/templates/spec.md`，完整原文保留在 H.12。已确认的流程原则继续适用，包括 Oracle 先行、独立 Test/Develop PR、批准变更进入有效基线、按 ref 判断规格生效及同字节产物晋升。旧范本中的模型优先链、原生 Codex 实现限制和具体模板布局不构成当前产品的运行要求。

本节定义可选择的项目 profile 和模板适配方式，不自动迁移历史项目配置，不改动输入附件，也不把局部规范复制到仓库根目录。实际运行采用当前项目明确选择的策略、实际资源配置与其冻结版本。

### H.1 项目策略的适用范围和冻结版本

若当前项目确实采用 `docs/specs/AGENTS.md`，该文件的目录规则作用于 `docs/specs/` 及其子目录。它不应被解释为仓库根 `AGENTS.md`，其中“每个维度最多一个文件”的约束不适用于源码、测试目录、所有项目文档或其他仓库。Controller 读取当前项目有效指令并记录其作用域；上传的历史快照不会自动成为新项目指令。项目可以明确选择其中适用的业务流程作为 workflow profile，不依靠扩大局部 `AGENTS.md` 的作用域实现全局调度。

程序应提供 `dimension-sdd-v1` 作为参考 profile，并支持替换 profile 和 template adapter。该参考 profile 支持按维度维护 `spike/official/superseded`，不是所有项目必须使用的固定文档布局。通用 Skill 保留四角色和已确认的共同运行协议；当前项目的 profile 决定目录映射、条目提取、来源要求及可配置政策。改变模板标题、字段排版或路径时选择相应 adapter，不修改通用调度器来兼容每一种 Markdown。

profile 配置存入现有项目配置对象；当前有效规范、模板、资源策略与每次任务实际采用的版本保存为不可变快照。冻结指 Task、Oracle、Candidate 绑定确切版本，不禁止后续修改规范。变更形成新 revision，程序判断受影响任务，旧证据保持可查；不把其他项目一起暂停。

版本含义必须分开：

| 版本 | 含义与变更时机 |
|---|---|
| source compatibility version | 读取某种输入格式所需的兼容版本，例如一种规格模板格式或旧式 orchestrator JSON；字段或布局改变导致解析方式变化时更新 |
| profile semantic version | 项目规则含义的版本，例如是否要求不同 harness、何时生效；规则行为变化时更新 |
| profile content revision | 本次实际选择的规则、adapter 和来源内容的不可变摘要；用于 Task 和证据重现 |
| 数据 schema version | 各文件/接口家族独立定义的结构版本；D.10 只规定 orchestrator 格式，不将它与 Controller 数据库、CLI/MCP 或本 profile 的 schema 版本混用 |

兼容版本相同不表示政策内容相同；内容摘要变化也不必然表示输入格式不兼容。程序按当前选择的 reader/adapter 解析，再保存任务所用内容修订。旧 JSON 没有版本字段时由兼容 reader 标记识别出的格式，不能悄悄重写原配置加字段。

下面仅展示当前参考 profile 的一种可选配置。实际字段形状可以随 schema 版本演进；运行必须能定位采用的 profile、兼容 adapter、来源修订和政策，不要求用户逐项手填所有派生摘要。

```yaml
schema_version: 1
profile_id: dimension-sdd-v1
profile_semantic_version: 1
project_id: proj-example
scope:
  directory_rules: docs/specs
  workflow: project
source_refs:
  directory_rules: "<current project rules snapshot>"
  workflow: "<current project workflow snapshot>"
  template: "<current project template snapshot>"
template_adapter:
  id: markdown-dimension-reference
  source_compatibility_version: 1
paths:
  requirements_index: docs/project/requirements.md
  spike: docs/specs/spike
  official: docs/specs/official
  superseded: docs/specs/superseded
activation_ref: refs/heads/main
issue_link_required_for_implementation: true
oracle_required_before_delegated_implementation: true
oracle_independence: separate_attempt
implementation_executor_policy: configured_resources
resource_policy_ref: "<current project selection policy>"
profile_revision: "sha256:<canonical profile snapshot digest>"
```

接入程序可根据当前仓库和已确认选择生成配置，并复用用户的实施授权。`profile_revision` 由程序计算，不能由 Agent 随意命名来代表“已经冻结”。示例中的尖括号值是待解析占位符，实际运行时必须解析成有效引用。示例的路径、模板适配器及政策值仅对选择它们的项目生效。

采用这份参考布局时，相对链接按实际文件位置解析：`docs/specs/AGENTS.md` 中的 `../templates/spec.md`、`../workflow/sdd.md`，以及 `docs/workflow/sdd.md` 中的 `../project/requirements.md` 均保持原意。其他布局使用其 profile 的路径映射。H.12 保留历史来源供理解和按需采用，不要求新项目自动复制这些文件。

### H.2 维度文件、条目身份与修订

采用 `dimension-sdd-v1` 时，每个规格维度登记一个稳定 `dimension_id` 和一个稳定 `basename`。例如 `preview` 对应 `preview.md`，可以同时存在于三个目录，但在每个目录只能有一份。下面使用参考路径；实际路径由该项目配置确定：

| 文件 | 内容 |
|---|---|
| `docs/specs/spike/preview.md` | 本维度正式提出、尚在讨论、实现或验证的变更条目 |
| `docs/specs/official/preview.md` | 对所查看 ref 而言的规格快照；正式生效判断见 H.6 |
| `docs/specs/superseded/preview.md` | 曾正式提出、后来放弃或替换的历史条目及修订 |

不能通过 `preview-v2.md`、`preview-task-42.md` 或每个 PR 新建同维度文件绕过约束。程序维护维度登记表，按已登记的维度与文件路径校验；维度是否应拆分属于 Leader 的语义判断，程序不通过文件名猜测两个维度是否实际同义。

条目使用稳定编号，例如 `PREVIEW-001`。同一约束的修改沿用编号，修订版本另行标识；完全不同的约束使用新编号，并在替换关系中链接旧编号。旧 `official` 与新 `spike` 可以同时出现同一编号，因为它们是不同修订，不是重复需求。

通用程序需要稳定条目身份、可恢复内容修订及来源/验收语义。具体模板的提取方式由 adapter 负责。`markdown-dimension-reference` 参考 adapter 使用以下规则，选用后按其 compatibility version 固定解析；它们不是所有模板必须满足的排版规则：

1. 当前规格条目从 `## <稳定编号> <条目名称>` 开始，到下一个二级标题之前结束，必须包含 `要求`、`来源`、`验收`。使用 Markdown 结构解析，代码围栏中的标题不作为条目边界。维度说明和 `设计决定` 单独记录；superseded 的补充归档格式见 H.7。
2. `revision_id` 为条目块规范化 UTF-8 文本的 SHA-256：CRLF 转 LF，末尾换行规范为一个 LF，其余字节保留，不忽略 Markdown 的有效空格。维度文件及设计决定另有完整内容摘要。程序保存源 commit、文件路径及条目摘录，不能只存浮动分支链接。
3. 对 `spike`、`official` 分别检查：每一目录内的同一维度当前视图中，同一条目编号最多出现一次。旧 official 与待实施 spike 可以保留同一编号的不同修订。`superseded` 可以有同一编号的多个历史修订，但 `(dimension_id, item_id, revision_id)` 不得重复或互相覆盖。
4. 条目文本改变即产生新内容修订。只改其他无关条目的文件 commit，不自动使本条目的内容修订改变。基线使用的设计决定改变时，由 Leader 标明影响范围；未完成影响判断的相关工作包不能宣称旧证据仍适用。
5. 设计决定仍放在所属维度文件；跨维度约束通过稳定编号及确切修订引用，不把同一约束全文复制到多个维度后分别维护。

这些元数据保存在 Controller 的索引及不可变对象中，无需把 Markdown 模板扩成数据库表。其他 template adapter 可以从表格、不同标题或结构化文档中提取相同的条目语义，不因没有字面上的 `**要求**` 等标签就拒绝项目。首次接入由 Leader 提供必要映射或采用已有 adapter，程序校验当前格式和内容引用；无法解释的模板返回明确的适配缺口，不静默套用历史模板，也不凭自然语言 diff 猜出“这次改动等价于哪个旧要求”。

### H.3 需求入口和既有批准记录

采用本参考流程时，需求提出后进入 GitHub Issue 和项目完整需求入口，包括待设计、待决定和未排期需求。参考路径为 `docs/project/requirements.md`，允许由 profile 映射到当前项目的入口。需求入口保存稳定需求编号、Issue 引用、当前口径的来源、相关规格编号；Projects 维护进度与优先级，避免在两处独立编辑相互冲突的优先级。

讨论改变需求口径时，规格来源链接到确认最终口径的评论。确认发生在 Leader 会话时，先保留确切会话决策摘录与来源，再由已授权的项目同步动作形成可引用的 GitHub 评论；不能伪造尚不存在的评论 URL。网络不可达时可保存待同步需求和 outbox，但显示为“待登记”，不能声称 Issue 和 Projects 已更新。当前项目若启用 `issue_link_required_for_implementation`，实际实现任务在 Issue 来源缺失时等待补齐；不能仅因历史范本包含该要求就自动阻断未选择它的项目。

`approved_spike` 是“本次 delta 已被现有授权覆盖”的程序事实，复用已有 Decision 记录，不建立另一套逐步审批系统：

- 用户明确要求实施，且 spike 对应已确认范围和口径时，Leader 记录该实施指令覆盖本次 delta，直接推进。
- 授权记录必须绑定 `change_set_digest`、批准范围、决策来源和记录者，不能只写“用户同意过”。
- 新增用户可见行为、权限、数据或兼容性方面的实质取舍超出已确认口径时，只澄清该取舍；不能把旧授权解释为允许任意扩大范围。
- Oracle、测试编码、实现、CI、普通修复和已授权范围内的文档更新不各自增加一次用户确认。Candidate 的人工验收和发布授权沿用既有交付协议。

程序能检查批准记录是否存在、是否指向当前 delta、其范围字段是否匹配。实施指令是否在语义上覆盖该 delta，由 Leader 负责解释并保存依据；有未解决争议时交用户确认。程序不能把一个非空字符串当成语义批准已成立的证明。

### H.4 Task 的有效规格基线

涉及规格新增、修改、撤销或替换的实际开发，必须先有获准 spike 变更。只实现或修复已有现行规格时，可以使用空变更集；不为了每次修复制造一条虚假的新规格，所需实施授权、Issue 来源和 Oracle 前置仍保留。Task 的有效规格基线按以下方式形成：

`EffectiveBaseline = official@指定 main commit + 本次已批准 delta + 仍适用的跨维度约束`

每个 delta 显式列出 `add`、`modify`、`retire` 或 `replace`，以及旧、新条目引用。`modify` 使用新修订覆盖所指向的旧修订；`retire` 仅撤销已批准撤销的条目；未修改的现行条目继续适用。多个 delta 修改同一旧修订时，必须先解决先后关系或语义冲突，不能以数组最后一项静默覆盖。

| operation | 必需引用 | 结构约束 |
|---|---|---|
| `add` | `item_id`、`next_revision_id` | pinned official 中没有同编号现行条目，`previous_revision_id` 为空 |
| `modify` | `item_id`、`previous_revision_id`、`next_revision_id` | 新旧修订沿用同编号，旧修订匹配 pinned official |
| `retire` | `item_id`、`previous_revision_id` | 旧修订匹配 pinned official，`next_revision_id` 为空 |
| `replace` | 旧 `item_id/previous_revision_id`、`replacement_item_ref` | 新条目引用含新编号及修订；显式建立旧、新编号的后继关系 |

例如 `official@B` 规定“最多预览 10 项”，用户已批准本次改为 20 项，则该任务 Oracle 应判定 20 项的目标行为，不能因为 `official` 尚未正式生效就继续把“最多 10 项”视为本次实现的要求。其他未改动的失败处理和数据保护要求仍有效。

程序生成不可变的 resolved baseline，包含最终条目引用集合、适用设计决定摘要和输入源。Task Brief 使用 D.4 的 `effective_specs_snapshot.digest`，Oracle 使用 `effective_specs_digest` 引用同一摘要；测试证据和候选清单也引用它。`EffectiveBaseline` 只是该解析结果的概念名称，不是另一套 Roadmap 或规格真相源。

Task Brief 的新增字段与 D.4 一致，全部由现有对象引用或内容摘要组成：

| 字段 | 确定语义 |
|---|---|
| `spec_workflow_profile` | `profile_id` 与不可变 `revision`，对应 H.1 的配置快照 |
| `applicable_instruction_refs` | 每项含 `path`、`scope`、`revision`；保留局部指令作用域 |
| `effective_specs_snapshot` | `official_ref`、`approved_change_set_refs`、`digest` 及解析结果引用 |
| `spec_entry_refs` | 本任务涉及的维度、稳定条目编号及修订引用 |
| `oracle_ref` | 当前有效 Oracle 引用；需要 Oracle 的实现任务启动时不得为空 |

```yaml
schema_version: 1
task_id: task-preview-implementation
spec_workflow_profile:
  profile_id: dimension-sdd-v1
  revision: "sha256:<profile digest>"
applicable_instruction_refs:
  - path: docs/specs/AGENTS.md
    scope: docs/specs
    revision: "sha256:<directory rules digest>"
effective_specs_snapshot:
  official_ref:
    activation_ref: refs/heads/main
    commit: "<B>"
    path: docs/specs/official
  approved_change_set_refs: [object:<approved delta digest>]
  resolved_entries_ref: object:<resolved entries digest>
  design_decision_refs: [object:<relevant design decisions digest>]
  digest: "sha256:<resolved baseline digest>"
spec_entry_refs:
  - dimension_id: preview
    item_id: PREVIEW-001
    revision_id: "sha256:<proposed entry digest>"
oracle_ref: oracle-preview-001
```

`approved_change_set_refs` 指向已有批准记录及本次变更的不可变内容，不直接存一个可随时改变的 spike 分支名。每个被引用的 change set 至少具备下列结构：

```yaml
schema_version: 1
change_set_id: delta-preview-capacity
change_set_digest: "sha256:<approved delta digest>"
profile_revision: "sha256:<profile digest>"
spike_source:
  commit: "<S>"
  path: docs/specs/spike/preview.md
decision_ref: decision-existing-implementation-request
changes:
  - operation: modify
    dimension_id: preview
    item_id: PREVIEW-001
    previous_revision_id: "sha256:<old entry digest>"
    next_revision_id: "sha256:<proposed entry digest>"
```

前置规则：存在的 `previous_revision_id` 必须与 pinned official 中的条目一致；新增或修改后的条目必须可从指定 spike 内容解析得到；`decision_ref` 必须覆盖本 delta。任何必需字段缺失都不能退化为读取“最新规格”继续实现。

摘要计算使用项目统一的 canonical JSON 编码。`change_set_digest` 只计算 `profile_revision`、`spike_source` 与 `changes` 的规范内容，由 Decision 引用它；不把后加的 `decision_ref` 或摘要自身纳入其输入。`profile_revision` 排除自身字段计算。`effective_specs_snapshot.digest` 绑定全部 pinned 输入、批准引用和解析结果，不把摘要自身纳入输入，避免循环引用。

需求或批准 delta 变化后，建立新 Task 输入修订并重新判断 Oracle、实现和测试的适用性。正式候选仍必须按既有 main 同步协议整合变化；本节的 baseline pin 不允许绕过 main 的后续有效修复。

若只有无关条目或基准 commit 变化，程序先比较本任务实际引用的条目、设计决定、契约和政策输入；Leader/Test 可登记可复核的沿用依据，形成绑定新 snapshot 的 Oracle 记录修订，复用原内容和独立作者执行证据。不能直接把旧摘要当成新摘要；相关验收行为变化则必须修订 Oracle 并重做受影响验证。

### H.5 Oracle 先于实际实现，测试代码可独立并行

委派实际开发的工作包在启动实现前，先由 Test 编写并冻结 Oracle，写清样例、操作、可观察预期、失败场景和人工判定部分。保存输入 baseline、产物、执行及审阅依据后，才放行对应实现任务。是否额外要求不同 harness 由当前项目政策决定；复制历史 SDD 不会自动启用该限制，也不会把实现固定到 Codex。

这里的前置产物是测试判定依据，并不要求全部可执行测试代码已经写完。Task DAG 应表达为：

| 工作项 | 前置条件 | 后续关系 |
|---|---|---|
| Test 编写 Oracle | Task Brief、有效规格基线及必要合成样例可读 | Oracle 经 Leader 审阅并冻结后，解除实现启动门槛 |
| Test 编写可执行测试 | Oracle 可用 | 独立 commit/PR，可与 Develop 并行 |
| Develop 实际实现 | 匹配当前基线的 Oracle 已就绪；已选择符合项目策略的实现 executor | 独立 commit/PR，按自身检查与 Review 推进 |
| 共享验证 | 需要一起运行的 Test/Develop head 和 base 已固定 | 通过 VerificationSet 记录组合证据，不改变代码归属 |

前置条件应用于有产品行为或基础设施实现输出的委派工作包。只读调查、任务拆分、规格编写和 Oracle 自身编写不递归要求另一个 Oracle；避免“编写 Oracle 前还要先写 Oracle”的死锁。人工验收部分可以使用明确操作与可观察结果，不需要把审美或体验判断伪装成完全自动化判定。

Oracle 前置与 harness 独立性是两个条件。前者沿用已确认流程；后者由 `oracle_independence` 表达：

| 当前项目政策 | 程序检查 |
|---|---|
| `separate_attempt` | Test 的 Oracle 编写与 Develop 实现属于可追溯的不同执行尝试；允许使用相同 harness 家族 |
| `different_harness_family` | 在不同执行尝试之外，验证 Oracle 与实现所用实际 harness 家族不同 |

参考配置默认 `separate_attempt`。项目明确选择更严格的 `different_harness_family` 后，才检查家族差异；仅换会话或进程不能满足该严格选项。家族信息从实际调用方式或 Host 能力记录取得，不因为历史文件写了某个工具名字就认定已配置。

```yaml
schema_version: 1
oracle_id: oracle-preview-001
task_ids: [task-preview-implementation, task-preview-tests]
profile_revision: "sha256:<profile digest>"
effective_specs_digest: "sha256:<resolved baseline digest>"
oracle_content_ref: object:<oracle document digest>
oracle_content_sha256: "<64 hex characters>"
author_attempt_id: attempt-oracle-001
executor:
  harness_family: "<observed harness family, if available>"
  execution_handle_ref: "<recorded execution handle>"
  requested_model: "<configured display name>"
  requested_effort: "<configured effort>"
  reported_model: null
  reported_effort: null
  configuration_revision: "<frozen raw resource snapshot>"
  launch_plan_ref: launch-oracle-001
review:
  reviewer_role: leader
  decision_ref: decision-oracle-review
  outcome: accepted
  evidence_ref: object:<review rationale digest>
ready_event_id: event-oracle-ready-001
```

该示例展示可保存的执行信息，不要求每个 harness 提供相同字段。`reported_model`、`reported_effort` 在 harness 不提供时允许为 `null`，报告中标记未知；不得把请求参数写成“运行时实际确认”。仅当当前政策依赖某个能力或身份信息时，缺少它才形成对应能力缺口。例如未开启跨 harness 要求时，不为 Oracle 运行额外建立全量 harness 家族目录。

Controller 在 `launch.begin` 原子检查：当前 Task 的 `effective_specs_snapshot.digest` 与 Oracle 的 `effective_specs_digest` 一致，双方 profile revision 一致；Oracle 已有 ready 事件；Leader 审阅记录可读；计划满足当前项目实际选择的独立性和资源政策。通过后记录实际实现开始事件。恢复时以持久事件顺序及 attempt 记录判断先后，不依赖 Agent 对先后顺序的回忆。

Oracle 不充分或规格有歧义时，Test 返回问题，Leader 解决口径后更新基线；不能因资源未配置或 Oracle 尚未完成，就先让 Develop 实际改代码再补一份“前置”Oracle。

### H.6 同 PR 规格更新、独立 Test PR 与生效分支

已确认的“确认后的条目和实现放进同一个 PR”约束规格与对应产品实现的关联，不要求 Test 的可执行测试与 Develop 的实现合成一个 PR。具体规格路径由当前 profile 决定；下文用参考布局说明。

默认路径如下：

1. 有规格变化时在 spike 中形成 delta 并登记已有批准；可以先出现在 Develop 的 draft PR 的规格提交中，此时尚未启动实际实现，已有独立规格提案提交也可作 pinned 输入。仅实现或修复现行规格时，选定该规格快照和空变更集，不要求新建 spike。
2. Test 完成满足当前项目政策的 Oracle 后，Develop 启动实现。有规格变化时，对应实现 PR 同时包含拟生效的 `official` 快照、必要的 `superseded` 更新和实现代码；规格文字由其责任角色准备，Develop 保证包含正确版本。空变更集的普通修复只引用现行规格和 Oracle，不强制产生规格 diff。
3. Test 的可执行测试使用独立分支和 PR。缺少新实现时可以保持 draft 并记录预期失败；预期失败只是归因，不等于 CI 通过，也不能绕过 required checks。
4. 默认 Develop 独立 PR 自身 pre-review checks 通过后 Review；必要时创建固定 Test/Develop head 和 base 的 VerificationSet 执行组合验证。Develop 正常合入 phase 后，Test 更新到最新 phase，再经过其 CI、Review 和 Merge Queue。若实现不适合先合，Leader 调整依赖或拆出兼容前置改动，不能强制合为一个 PR。
5. Candidate 构建前，phase 中必须已经具备本阶段所需实现、测试、规格快照、归档和构建输入；每个任务按自身完成策略判定完成，阶段候选另行检查所需输出是否齐全。
6. 用户验收指定 Candidate 后，按既有晋升协议把该源码状态合入 `activation_ref`，默认是 `main`，再发布已验证的同字节产物。

`official/` 目录名不能独立决定生效状态。生效参照指定 `activation_ref`：

| 查看位置 | `official/` 的含义 | 是否构成正式现行规格 |
|---|---|---|
| `main@B` | 当前已生效规格 | 是 |
| 工作分支或 `phase@C` | 为实现和候选准备的拟生效快照 | 否；是该候选目标行为的输入 |
| Candidate 已验收但尚未晋升 | 与 Candidate 源码一致的拟生效快照 | 否；main 仍按旧基线生效 |
| 验收通过并完成合法 promotion merge 后的 `main@M` | 晋升后的同一规格内容 | 是 |

规格生效由 Controller 中的 activation 记录和 main 的实际源码事实共同确定，不在验收之后修改源码文件里的 `status: pending` 为 `active`。这样 Candidate 源码中的拟生效文件可直接成为 main 的正式文件，不因状态标记变化迫使重建产物。

若 promotion 生成新 merge commit `M`，仍须满足既有晋升协议的 tree/content 一致要求，并保存 Candidate source commit `C` 与 main 晋升提交 `M` 的关系；Release Tag 仍按 E.6 指向实际构建的 C。`SpecActivation` 至少保存 `candidate_id`、验收引用、`source_commit`、`activation_commit`、`activation_ref`、规格快照摘要及发布操作引用。验收完成但 merge 未发生、merge 失败或 Candidate 已失效时，不产生 active 记录。main 已合法晋升后即使后续上传 Release 失败，仍保留已发生的规格生效事实。

### H.7 放弃和替换条目的保存

`superseded` 的范围包括两类内容：曾生效后被替换的条目，以及已经正式提出但后来放弃、从未生效的 spike 条目。不能只归档 main 曾经采用的条目。

一个条目在已登记需求下进入正式 spike 提案后，若决定撤销，应保留原条目内容、条目修订、来源 Issue、撤销原因或触发撤销的 Issue、决策引用；有后继条目时加链接。程序附加 `former_stage` 与 `ever_active`，区分“曾生效后替换”和“提案被放弃”，不把后者写成历史现行行为。

| 情况 | 归档要求 |
|---|---|
| 旧 official 被新修订替换 | 归档旧修订，记录后继修订；新修订沿用原稳定编号或明确链接新编号 |
| spike 已批准但实施取消 | 归档该批准修订及取消原因，标明从未生效 |
| spike 已正式提出、尚未批准即放弃 | 归档已提出的修订及撤销依据，标明从未生效 |
| 未进入正式提案的临时草稿、措辞实验 | 可按工作区清理策略处理，无需为每次编辑追加归档条目 |

同一维度的历史条目追加到同一个 `superseded/<维度>.md`；允许多个修订，但不可覆盖旧记录。取消后没有实现 PR 时，可以使用正常的规格归档 PR 保存决定，无需伪造实现改动或产品发布。恢复时“放弃不可验证的本地工作”也不能删除已经持久保存的正式提案与撤销事实。

归档必须能还原原条目及其撤销依据，并将原条目内容与归档元数据分开，避免撤销说明改变原条目的 revision。参考 Markdown adapter 可采用下面的表达；当前项目可以使用其他 adapter 支持的布局，不要求所有项目接受这组标题和标签：

````markdown
## PREVIEW-001 归档 <原修订摘要短前缀>

- 原修订：sha256:<原条目规范化文本摘要>
- 原文件：<不可变 commit 下的原文件与条目定位>
- 原阶段：official
- 曾生效：true
- 撤销原因：<原因，或触发撤销的 Issue 链接>
- 决策：<可定位决定>
- 后继：<后续条目和修订；没有则写 none>

### 原条目

```markdown
## PREVIEW-001 <原条目名称>

- **要求** <原文>
- **来源** <原文>
- **验收** <原文>
```
````

选择上述参考表达时，adapter 按外层归档标题及 `### 原条目` 后的 Markdown 围栏提取原文，按该 adapter 的兼容规则核对修订摘要；撤销原因等元数据不参与原条目摘要。旧条目含围栏时按 Markdown 围栏长度规则处理。其他 adapter 也必须保证原文和来源可恢复、历史版本不被覆盖，但不必使用相同文本布局。归档不能只指向旧机器上的对象；相关旧设计决定保留可取得的源快照引用，元数据纠正保存版本依据。

### H.8 运行资源的单一来源与当前项目选择策略

运行资源完全来自实际 `~/.agent/resources/orchestrator.json`，再由当前项目明确选择的政策筛选、排序和约束。用户提供的 JSON 用于说明应兼容的格式；运行时读取实际文件，不把会话中的示例列表固化进程序。输入格式可以演进，由兼容 reader 和 D.10 的版本规则管理。

历史 SDD 的模型优先链只保留在 H.12 作为原文实例，不参与当前候选筛选、可用性诊断、自动回退或默认执行器选择。接入时不逐项核验、迁移或补齐这些历史模型，不因当前资源缺少它们而判定部署失败。历史文件中的“原生 Codex 子代理实现”也不自动约束当前实现执行器。

资源配置与选择政策各司其职：

| 输入 | 运行用途 |
|---|---|
| 当前 orchestrator 文件及其兼容版本/内容修订 | 提供实际声明的配置组、角色候选、模型、effort、harness 与并发上限 |
| 当前项目有效选择政策及修订 | 指定适用角色、配置组、任务能力条件、已选偏好与回退边界；引用资源而不复制另一份资源目录 |
| 当前能力观察及 LaunchPlan | 估计是否可调用，固定本次执行参数，保留执行证据 |
| 历史 SDD 和模板快照 | 解释设计来源；不产生运行资源、额外候选或默认限制 |

最小示例只保留真实来源与本次选择；字段结构以后可随版本演进：

```yaml
schema_version: 1
resource_source_ref: "<snapshot of actual orchestrator.json>"
selection_policy:
  role: test
  configuration_group: "<current project selection>"
  order: configured_order
  required_capabilities: []
  explicit_candidate_refs: []
policy_revision: "sha256:<current selection policy digest>"
```

`explicit_candidate_refs` 为空表示使用当前角色池中满足任务条件的候选，按配置及现有资源规则排序；它不表示必须去寻找历史模板中的模型。项目需要额外偏好时引用真实候选或给出已授权条件。现有资源框架继续负责 CandidateSet、可用性估计、实际启动与容量管理，本节不另建模型目录。

只有当前有效选择政策本身引用了不存在的配置组/条目、违反角色范围，或与已选择的能力要求冲突，才报告对应配置问题。资源可用性沿用宽松初筛：即使无法查询模型列表，发现适用鉴权信息也可预计可用；没有任何适用线索才 UNKNOWN，不能等同于模型不存在。错误定位当前政策及其来源，不用历史范本作为错误依据。实际文件解析失败、认证或调用失败仍按资源诊断处理，与历史示例是否一致无关。

默认使用一个配置组。项目显式选择跨组有序链时，仍按既有协议校验每项真实组和角色、重新预留真实组及共享端点容量；满并发等待，不作为跨组回退理由。资源或调用故障才在授权边界内推动下一项，业务验证失败继续由对应角色处理。

Oracle 的 harness 独立性按 H.5 的当前项目设置执行。若项目要求不同 harness 且当前真实资源无法满足，就针对该已生效政策报告缺口；如果未选择该要求，同一 harness 家族下的 Test 与 Develop 可以通过不同执行尝试工作。运行记录固定实际采用的资源快照与政策修订，不继承历史范本的隐含限制。

### H.9 转换、卡点和可校验边界

以下是现有任务状态机的 guard 与证据扩展，不要求增加独立审批服务。规格的 proposed/prospective/active 是按条目修订和 ref 形成的视图，不把一个稳定条目压成只能有一个状态的记录。

| 转换或动作 | 必需输入与 guard | 责任角色 | 缺失或冲突时 |
|---|---|---|---|
| 需求进入正式提案 | 需求编号、Issue、完整需求入口、spike 条目 | Leader | 记录待登记/待设计；不伪造同步成功 |
| spike 成为 approved delta | 可定位修订、有效范围及既有 Decision；新实质取舍已解决 | Leader | 仅澄清未覆盖取舍，或修正提案 |
| 生成 EffectiveBaseline | pinned official、无冲突的 approved delta、跨维度约束 | Leader 提供语义映射，Controller 解析 | 保持阻塞并返回具体条目冲突 |
| Oracle 变为 ready | Test 产物、匹配基线、执行记录、Leader 审阅及当前项目独立性政策 | Test / Leader | 回 Test 或需求澄清；禁止启动实际实现 |
| 实际实现 `launch.begin` | ready Oracle、相同基线/策略、有效资源计划及已选择的独立性约束 | Controller / Leader | 返回明确 guard failure，不占用执行名额长期等待 |
| 独立 Test/Develop PR 验证 | 各自 head/base、检查及 Review；需要时有 VerificationSet | Test / Develop / GitHub | 各自修复；预期红不转 PASS |
| 准备候选 | 实现与测试输出齐全，拟生效 official/归档已在源码中 | Leader / Integrate | 不生成可交付 Candidate，指出缺项 |
| Candidate 验收通过 | 用户确认绑定确切 Candidate，验收依据可恢复 | 用户 / Leader | 保留待验收或走反馈先 Test 流程 |
| prospective 成为 active | 合法 promotion merge 到 activation_ref；与验收 Candidate 内容关系已验证 | Controller / Leader | 不写 active；继续对账或重建候选 |
| 提案撤销或旧项替换 | 原修订、原因/Issue、后继关系及归档内容 | Leader 协调所属角色 | 归档未完成则保留待处理，不删除原记录 |

程序可以可靠执行的结构化检查与需要判断的内容必须分开：

| 程序检查 | 不能由该检查推出的结论 |
|---|---|
| 当前 profile/adapter 规定的文件、路径、编号及字段约束 | 维度划分合理，字段中的自然语言没有歧义 |
| commit、内容摘要、Decision/delta/Oracle 引用一致 | 用户的一句话必然在语义上授权所有 delta |
| delta 旧修订匹配、修改关系无结构冲突 | 两个不同条目在语义上没有冲突 |
| Oracle ready 事件早于实现启动，harness 记录满足策略 | Oracle 逻辑正确、充分，模型没有共同推理偏差 |
| 有规格变更时 PR diff 包含相关规格和实现；空变更集则固定已有规格引用；Test PR 可独立关联 | 规格准确描述了实现行为，代码确实满足全部需求 |
| 归档原文和来源齐全、旧条目未被覆盖 | 撤销理由在产品层面正确 |
| Candidate/main 内容关系、验收引用、activation_ref 相符 | 人工验收判断可以由机器代替 |

CLI/MCP 响应至少区分 `structural_check_result`、`semantic_review_refs` 和 `blocking_reasons`。存在待决语义问题时，即使结构检查通过，也不能显示“规格验证全部通过”。语义审阅沿用 Test、Leader 与用户的已有职责，程序负责持久化引用和执行卡点。

最小接口复用已有版本校验、幂等键与不可变对象存储，不增加独立服务：

| 接口 | 必需输入 | 返回及边界 |
|---|---|---|
| `specs.validate` | project、profile revision、待检源码 ref、当前 adapter 所需映射 | 返回结构检查结果、问题定位和待决语义引用；不产生批准 |
| `specs.snapshot` | pinned official、approved change set refs、适用设计决定、期望 Task revision | 校验输入并产生不可变 `effective_specs_snapshot`；缺批准、旧修订不符或冲突时拒绝 |
| `oracle.register` | Oracle 内容、attempt/LaunchPlan、effective specs digest、调用证据 | 先登记待验证 Oracle；不接受 Agent 自填 ready/PASS 来跳过检查 |

Oracle 的 ready 事件由 Controller 在登记证据可验证、策略匹配且已关联 Leader 审阅决定后写入。Leader 的审阅是对已有 Test 产物的角色判断，不能自动升级为新的用户审批步骤。

`blocking_reasons` 使用稳定错误代码，包括 `SPEC_PROFILE_MISMATCH`、`SPEC_SOURCE_MISSING`、`SPEC_CHANGE_CONFLICT`、`ORACLE_NOT_READY`、`ORACLE_INDEPENDENCE_UNSATISFIED`、`SPEC_ACTIVATION_UNVERIFIED`；资源错误复用资源模块契约。同时返回当前有效政策、具体条目、缺失引用、责任角色和解除条件。独立性错误仅依据项目已经选择的规则，不用历史范本或一个笼统“规范未满足”制造额外阻塞。

### H.10 必要验收用例

| 编号 | 场景 | 必须得到的结果 |
|---|---|---|
| SP-01 | 明确选择参考 profile；或只读取三份历史附件而未采用 | 选择时目录规则只作用于对应局部范围、相对链接正确；未采用时不新增运行约束 |
| SP-02 | 采用 dimension profile 后，一个维度出现 `preview.md` 和 `preview-v2.md` | 结构检查拒绝并定位重复；其他 profile 不被同一布局规则误伤 |
| SP-03 | PREVIEW-001 从旧 official 修订成新 spike/official，并归档旧修订 | 编号稳定，元数据不改变原修订摘要；无需本地数据库即可从 Git 解析归档原文和原因 |
| SP-04 | 已批准把旧上限 10 改为 20 | Oracle 使用 20；未涉及的数据保护条目继续适用 |
| SP-05 | 用户已经明确要求实施已确认方案 | 复用该指令的 Decision，直接推进，不再逐步请求批准 |
| SP-06 | spike 新增未确认的数据删除行为 | Leader 提出有范围的澄清；旧授权不覆盖新行为 |
| SP-07 | Develop 在 Oracle ready 前启动；或项目选择严格跨 harness 后仍用同家族执行 | 前者始终被 Oracle 前置条件拒绝；后者按当前严格政策拒绝。只选 separate_attempt 时允许同家族不同执行 |
| SP-08 | Oracle 就绪，Test 可执行代码尚未完成；或普通修复使用现行规格及空变更集 | Develop 可开始；Test 与 Develop 独立 PR；空变更集不被要求伪造规格 diff |
| SP-09 | Test draft 因实现缺失出现预期红 | 归因为预期未实现，仍不算 PASS、不绕 required checks；默认合并顺序无死锁 |
| SP-10 | 当前资源与旧 SDD 的模型不同 | 只从实际资源和当前项目政策形成候选；不核验/补齐旧模型、不因此报告部署失败 |
| SP-11 | phase 的 official 已包含目标规格，但 main 未晋升 | 显示拟生效；正式查询仍返回 main 的旧规格 |
| SP-12 | Candidate 通过验收并成功晋升 | main 激活同一规格内容，源码不因更改状态标记而追加提交，产物仍按原协议同字节发布 |
| SP-13 | 正式 spike 在批准前或批准后被放弃 | 均保留原条目、来源与撤销原因，`ever_active=false` |
| SP-14 | 同一文件只改无关条目，或项目 profile 发生变化 | 按条目/策略依赖判断失效；受影响任务重新取基线，其他项目不被停止 |
| SP-15 | Markdown 字段齐全但验收条件仍有语义争议 | 只报告结构通过；有待决语义阻塞，不能签发 Oracle ready |
| SP-16 | 断点恢复只能取到旧 official、spike 和 Oracle，但缺少本次批准记录 | 从可证实检查点继续，重新取得已存在决定或处理缺口；不凭 Agent 回忆补造批准 |
| SP-17 | 当前有效政策明确引用了已被实际配置删除的候选 | 定位当前政策与资源修订冲突，拒绝失效调用；不把资源故障归因于历史范本 |
| SP-18 | 项目采用不同模板标题、字段布局或目录路径，并提供兼容 adapter | 生成相同的规范化规格语义和基线；不要求复制历史模板或修改通用调度器 |
| SP-19 | 输入格式兼容版本、profile 语义版本或内容修订分别变化 | 分别处理解析兼容、规则变化及任务输入重现，不混用版本；旧证据保留确切来源 |

### H.11 供当前项目按需采用的 SDD 文字

下面三段提炼已确认流程，供当前项目选择并写入其工作流规范。它们不是对历史项目的自动迁移指令；当前项目可以使用自己的目录、模板及兼容 adapter，不要求先保留整份旧 SDD 再逐项修补。输入附件没有被修改。

**第 2 步建议补充：**

> 本次工作的有效规格由指定 main 版本的现行条目与本次已批准的 spike 变更共同组成。记录变更对应的条目修订和批准来源；未修改的现行约束继续适用。用户明确要求实施且变更符合已确认范围和口径时，复用该实施指令，不为测试、实现和例行验证重复请求批准。

**第 3 步建议替换为：**

> 每个需要子代理实际开发的工作包，先由 Test 编写 test oracle，明确样例、操作和可观察的预期结果；是否要求与实现使用不同 harness 由当前项目政策指定。模型、档位、候选顺序及实现执行器从实际 orchestrator 配置和当前项目选择策略取得，不继承其他项目范本中的模型链。记录有效规格基线、oracle、执行和审阅依据后，再启动实际实现。oracle 就绪后，可执行测试与实现可以独立 commit/PR 并行开发。执行器只需访问该工作包所需的规格、代码和合成样例。

**第 5 步建议替换为：**

> 将确认后的规格条目与对应实现放进同一个实现 PR；测试代码可以由 Test 使用独立 PR 提交。阶段分支中的 `official/` 是拟生效快照，必须在 Candidate 构建前准备完整。用户通过指定 Candidate 验收并完成到生效分支（默认 main）的发布晋升后，相同规格内容正式生效，生效状态不依靠验收后修改源码标记。撤销或替换时更新 `superseded/`；归档范围包括曾正式提出但从未生效便被放弃的 spike 条目。一次性工作如果没有形成持续约束，缘由由 PR 和提交记录保存。

这三段分别约定有效基线、Oracle 顺序和 phase/main 生效；资源来自实际配置，模板由项目 profile 选择，不引入新角色或另一套人工批准流程。

### H.12 历史项目参考快照

以下完整保存用户提供的历史项目原文和原有仓库路径，未应用本节建议。它们用于理解设计来源，不是当前运行权威：旧模型链、固定实现 harness、路径及模板布局都不会仅因出现在此处而生效。需要采用其中内容时，先按当前项目的明确选择和现有文件形成有效 profile，并保留版本来源；不覆盖目标仓库已有修改。

#### H.12.1 `docs/specs/AGENTS.md`

```markdown
# 规格目录规则

每个维度在各目录最多一个 Markdown 文件。同一维度沿用文件名和条目编号。

| 位置 | 记录内容 |
| --- | --- |
| `spike/<维度>.md` | 待讨论、实现或验证的改动。 |
| `official/<维度>.md` | 现行规格。 |
| `superseded/<维度>.md` | 曾正式提出、后来放弃或替换的条目。记录原条目、原因或触发撤销的 Issue。有后续条目时加链接。 |

每条规格写清要求、Issue 来源和验收条件。规格之间有共同约束时，链接到相关条目。设计决定与所属规格放在同一个文件里，可写明参考的其他条目。

使用[规格模板](../templates/spec.md)。批准、生效和验收见 [SDD 流程](../workflow/sdd.md)。
```

#### H.12.2 `docs/workflow/sdd.md`

```markdown
# 规格、实现与验收

实质改动先确定规格和验收条件。规格按维度维护，一个维度回答一类长期问题，例如专辑如何分组、预览如何交互、原文件如何保护。同一功能可以同时受多个维度约束，每份规格只规定自己负责的结果。

1. **记录需求。** 需求提出时即登记 GitHub Issue 及[完整需求入口](../project/requirements.md)，待设计、待决定和未排期的需求一并记录。每条规格用稳定编号，链接到对应 Issue。讨论中改过口径时，链接到用户确认最终口径的评论。进度和优先级在 Projects 维护。
2. **确认规格。** 在 `spike/` 写拟改条目和可观察的验收条件。用户明确要求实施、且规格符合已确认的范围和口径时，可以直接推进。涉及用户可见行为、权限、数据、兼容性等实质取舍时，先澄清再实施。
3. **先准备测试判定依据。** 每个需要子代理实际开发的工作包，先用独立 harness 编写 test oracle，明确样例、操作和可观察的预期结果。首选 `agy` Antigravity CLI 的 Hydrogen High，次选 DeepSeek Harness 的 Haiku 5.5 High，再回退到 Qwen3.8-27B High。在记录模型、档位和 oracle 后启动原生 Codex 子代理实现。harness 只需访问该工作包所需的规格、代码和合成样例。
4. **实现并验收。** 多种设计都能满足规格时，代理可以自行决定影响有限的细节，在规格里记下选择、依据和理由。代理负责执行客观检查，在 PR 按需求编号记录覆盖范围及结果。需要用户判断的验收条件由用户确认。
5. **更新生效规格。** 将确认后的条目和实现放进同一个 PR。通过验收并合入后，`official/` 中的条目生效。撤销或替换时，在同一 PR 更新 `superseded/`。一次性工作如果没有形成持续约束，缘由由 PR 和提交记录保存。

文件结构见[规格目录规则](../specs/AGENTS.md)。
```

#### H.12.3 `docs/templates/spec.md`

```markdown
# <维度>

<这个维度负责哪类问题。>

## <稳定编号> <条目名称>

- **要求** <需要满足的结果，包括相关边界或失败场景。>
- **来源** <GitHub Issue 或确认需求的评论链接。>
- **验收** <观察或验证结果的方法，以及通过条件。>

## 设计决定

- <相关规格条目、选择和理由。有需要时链接用户的澄清记录。>
```
