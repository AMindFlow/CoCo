---
summary: 说明当前本地 Controller 的安装、连接身份、命令协议和未接通的交付能力。
read_when:
  - 安装或运行当前 CoCo 开发版本
  - 调用 CLI/MCP、配置连接凭据或排查本地执行
---

# 本地运行

当前实现支持 macOS/POSIX 的本地 daemon、SQLite、资源读取与迁移、调度、独立工作树、CLI Runner、CLI/MCP、规格策略、角色 Skill、GitHub 工程流和加密交接。尚未完成真实仓库从需求到正式 Release 的验收。设计完整范围见[实现交接](Implementation_Handoff.md)。

## 安装与启动

需要 Python 3.12+。在仓库根执行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/deliveryctl daemon start
.venv/bin/deliveryctl doctor --payload '{"scope_id":"authority"}'
```

安装包合同测试使用离线构建；运行这些测试前，需将 `pyproject.toml` 的 `build-system.requires` 安装到测试环境。CI 的[依赖步骤](../../.github/workflows/test.yml)直接读取该字段。

`doctor` 返回 `job_id`，用同一作用域调用 `job.status` 查询检查和配置待办。项目作用域可显式设置 `verify_github=true`，使用已配置的角色 App 验证 GitHub 仓库和目标分支访问。分支保护、CI 和独立 Review 仍需各自的远端证据。daemon 启动探针使用轻量的 `daemon.health`。两者的 `database_schema` 都报告当前数据库的实际版本。

`deliveryctl --home <目录> database.inspect_schema` 可在 daemon 离线时读取 schema。空库以版本 1 初始化。Controller 支持相同表布局的版本 1、2。首次采用项目配置修订、新建阶段或导入含版本化记录的私有交接时，Controller 先在私有 `backups/` 生成并验证版本 1 快照，再原子提交迁移记录、版本 2 和触发操作。若备份失败，或自备份开始后已有其他写入提交且库仍为版本 1，本次操作停止，已有状态继续可用。旧运行时会拒绝打开版本 2。发现已有应用数据的无版本库、未知布局或未知版本时，Controller 拒绝打开并保留原数据库文件。 `database.backup` 使用 operator 的 authority scope 和 request_id 返回异步作业；结果提供 owner-only SQLite 快照、实际 schema 版本和 SHA256。快照包含本机 SQLite 全部项目记录，私有交接和对象文件使用各自的入口。

运行数据默认在 `~/.agent/delivery`，资源只读导入 `~/.agent/resources/orchestrator.json`。`COCO_HOME` 或 `--home` 可改状态目录；启动时 `--resources` 指定资源源。运行状态不进入业务仓库。自动登录启动尚未安装。

`deliveryd --home <目录> --resources <文件>` 前台运行，便于诊断。CLI 的 `daemon start` 后台运行。停止 daemon 不等于取消已委托进程；重新启动会先检查 spool 回执。休眠和关机期间不承诺执行。

## 配置 GitHub 仓库基线

仓库管理员先运行 `gh auth login --hostname github.com`，再启动随 CoCo 安装的 `coco-github-setup`。终端里可键入仓库名筛选，用方向键移动、Enter 选择、Esc 取消。也可直接填写 `OWNER/REPO`，或在组织下创建仓库。创建前确认仓库名与可见性，GitHub 初始化默认分支后再预览保护配置。

从项目的 CI 记录查到每项业务检查的准确名称和 GitHub App ID，按 `CONTEXT=APP_ID` 输入。Integrate App ID 单独输入，晋升 gate 前缀需与项目的 `policy.github.merge_queue.promotion.gate` 一致。已有仓库可用完整参数做只读预览：

```sh
coco-github-setup --repo OWNER/REPO --gate-app 123456 --check 'build=15368'
```

替换示例中的仓库、App ID 和检查名。需要多个业务检查时重复 `--check`。在交互终端追加 `--apply` 可在预览后确认写入。写入后程序回读 GitHub 的实际保护。同样的配置再次运行时跳过已完成的操作；若看到配置冲突，先检查仓库现有规则。经典保护已写入而队列创建失败时，重跑同一配置会先回读保护并只补缺失的队列规则。

工具配置默认分支。如默认分支名不是 `main`，将 CoCo 项目的 `spec_profile.activation_ref` 设为相同的完整 ref。原生队列需要 GitHub 支持，组织的私有仓库需要 Enterprise Cloud。CI 工作流的 `pull_request` 与 `merge_group` 触发、Integrate App 的单仓授权、独立 Review 和真实门禁回执均按[管理员配置清单](../workflow/security.md#管理员配置清单)准备。

### CoCo 自举切回 Tier 3 门禁核验清单

- 确认 `v0.2.0` 或 `v0.3.0` 的常驻 `deliveryd` 已在 CoCo 自举中稳定运行。核对 Leader、Test、Develop、Integrate 四个角色的 GitHub App 均只授权 `AMindFlow/CoCo`。
- 运行下列只读预览，对照 GitHub 上的必需检查名称、检查来源 App、门禁 App 和默认分支保护。

```sh
coco-github-setup --repo AMindFlow/CoCo --check "behavior (ubuntu-latest, 3.12)=15368" --check "behavior (macos-latest, 3.12)=15368" --check "checkout-evidence=15368" --tier tier3 --gate-app 5993706 --dry-run
```

- 仓库管理员审核预览后，方可在交互终端手动使用 `--apply` 并回读实际门禁。Agent 只执行只读预览，禁止自动执行 `--apply`。

## 连接与权限

CLI 默认使用状态目录中的 operator 连接。通过 `credential.issue` 为项目签发 Leader 连接，为当前任务 attempt 签发 Worker 连接。`COCO_TOKEN` 指定连接凭据；角色由 daemon 的绑定确定，不读取 payload 自报的角色。

MCP：运行 `delivery-mcp`，在 Harness 配置中设置 `COCO_HOME` 和已签发的 `COCO_TOKEN`。MCP 不自动使用 operator 凭据；没有 token 时工具调用失败。工具为 `delivery_command`、`delivery_project_status`、`delivery_events_read`，均调用同一 daemon。不要把 token 写进仓库或聊天。

项目模式使用 `policy.permissions.mode`，既有 `policy.permission_mode` 仍可读取。`project.status` 和项目 `doctor` 显示实际模式及凭据边界。首版支持 `identity`。同一 OS 用户可以访问本地状态和凭据，任务路径检查为软约束。声明 `brokered` 的注册请求会被拒绝，已误登记的同类项目也不能经 CoCo 发放新凭据或发起 GitHub 写操作。CLI Worker 只接收明确允许的环境变量及当前 attempt 的连接凭据。

## 命令协议

```sh
deliveryctl project register --payload @register.json
deliveryctl project status --payload '{"scope_id":"项目ID"}'
```

也可写点号命令，如 `project.register`。JSON 文件适合复杂 Task Brief，避免 shell 引号转义。写命令使用显式 `scope_id` 和唯一 `request_id`；同身份、同请求、同内容重试返回原响应，不重复执行；同 ID 不同内容拒绝。

`authority` 保留给 Controller 的全局操作，不能用于新项目注册。旧版本已登记的同名项目记录保留，同一历史成功请求的重放仍返回原回执。

任务的目标分支由项目登记的 `target_branch` 决定。提交计划、提议或应用变更时，任务显式填写的 `target_branch` 必须指向同一 Git 分支。省略时 Task Brief 使用项目值。

| 命令 | 预期版本与关键输入 |
| --- | --- |
| `project.register` | operator；`expected_absent=true`、稳定 scope_id、repository_id、name、workspace、target_branch |
| `project.policy.apply/get` | 同一项目采用或查询策略修订。参见[项目配置修订](#项目配置修订)。 |
| `baseline.confirm` | baseline revision（初始 0）；`baseline` 为非空 JSON 对象，同时提交 `raw_message` 和 `actor_id`；已确认基线暂不支持原地修改 |
| `plan.commit` | plan revision（初始 0）；baseline_ref、tasks；Task 含 task_id/role/kind/goal/owned_paths/dependencies/effective_specs_digest |
| `run.start/pause/resume/cancel` | control_revision；暂停不改阶段和运行中名额，取消等待实际执行终止 |
| `stage.create` | 异步作业；当前 `run_id`、项目记录 `expected_revision`、新 `phase_id`、`target_branch`、完整 `base_commit` 和 `decision_ref` |
| `stage.list` / `stage.get` | 项目 Leader 或 operator；`stage.get` 指定 `run_id`，可同传 `record_kind`、`record_id` 读取单条记录 |
| `workspace.prepare` | task_revision、task_id、branch、base_commit；异步创建独立工作树，返回新的 task_revision，随后再创建执行链 |
| `change.propose/apply/get` | 提案冻结显式编辑与 DAG 影响范围；`decision.submit` 的 `change_plan` 绑定该摘要及确切任务范围。等待取消时读取提案的新 revision，用新 request_id 接续同一变更。 |
| `feedback.record/get` | 绑定候选摘要、需求与用户观察。缺陷先创建 Test 分析任务固化回归依据；该任务的输出用来放行修复提案，后续可执行测试仍须走独立 Test PR。 |
| `resources.observe` | operator authority scope；observation 含 signal/source 及适用 harness 或 option_id |
| `resources.probe` | operator authority scope 的可选异步现场重查；提交 `request_id`、当前 `configuration_revision`、`option_id`，用 `job.status` 读结果。 |
| `resources.recheck_failure` | operator 使用 `scope_id="authority"`，提交 `request_id` 及诊断中的当前 `configuration_revision`、`option_id` 和失败 `observation_id`。 |
| `resources.candidates/diagnose` | role、config_groups、可选 task_id 和 constraints；`capacity_scope=controller_local` 表示当前 Controller 的按组额度，已登记交接身份时附 `authority_id` |
| `subagent.plan_chain` | task_revision；候选 option IDs、选择理由及有界预算。收到 `source_candidate_set_id` 时核对当前同约束的候选集合 |
| `subagent.reserve` | task_revision；chain_id、模型/effort 和显式 native 参数或 CLI argv |
| `subagent.begin/start` | attempt record revision；attempt_id、ticket、plan_digest；前者用于原生启动，后者委托 CLI |
| `subagent.bind/cancel/confirm_exit` | attempt record revision；CLI 终态仅由 Runner 确认 |
| `subagent.waiting` | attempt record revision、`reason`（`auth`、`approval` 或 `clarification`）、本项目 `request_ref` 和明确 `unblock_condition`。等待期间保留名额 |
| `subagent.resume` | 同一 native attempt 的记录版本、`handle` 和 `wait_request_ref`，以及项目内 `host_event_ref`。Leader 或 operator 登记实际宿主事件 |
| `object.put` | content 文本；返回不可变 object_ref |
| `task.submit_result` | task_revision、D.5 manifest、attempt_id。`git_commit` 核验现有提交。`worktree_changes` 引用 `worktree`，由 Runner 或具权限的调用者确认执行结束后受控代提交。Worker 自报结束不释放名额。 |
| `oracle.register` / `oracle.draft` | task_revision、真实 Test 作者 attempt 及其输出对象，可用 `target_task_ids` 绑定同一规格快照下的任务。`register` 同时记录 Leader 审阅并冻结 Oracle。 |
| `oracle.review` | Oracle 记录版本、本项目审阅对象及 `accepted` 或 `rejected`。仅非委托 Leader 或 operator 可提交，接受后向绑定的 Test 与 Develop 任务透传 Oracle 对象引用、ID 和版本。 |
| `task.complete` | task record revision；analysis/document 的输出审阅对象；change 不接受聊天完成声明 |
| `task.retry` | task record revision、reason；确认上次终态后在原执行链与预算内重试业务失败 |
| `branch.push` | task record revision、task_id、可选完整 expected_commit；将当前任务提交显式推到绑定的远端分支 |
| `branch.push.reconcile` | 同一 scope_id、task_id、原推送的 original_request_id，加本次新 request_id；读取远端分支并登记可确认结果 |
| `pr.integrate` | phase 集成；task_id、当前 PR record revision；项目 Leader、operator 或具名非委派 Integrate |
| `candidate.review.open` | 当前 run 的项目 Leader 或 operator 提交 candidate_id、完整 main_base_sha、source_commit 和项目 expected_revision，登记最终比较的专用 PR |
| `candidate.review.request` | 同一 run 提交 candidate_id、专用 Review record expected_revision、集成 checkout_evidence，及可选 review_attempt；校验通过后由已授权的单仓用户发起 Review |
| `promotion.open` / `promotion.apply` | 晋升登记及受保护晋升；candidate_id、当前 Candidate record revision；项目 Leader 或 operator |
| `verification.prepare` / `verification.observe` / `verification.reconcile` | 项目 Leader 或 operator 异步构造、观察或对账独立 Test/Develop PR 的组合。参见[组合验证](#组合验证)。 |
| `merge_queue.start` / `merge_queue.advance` / `merge_queue.reconcile` | 原生队列异步作业；start 固定 task_id 或 candidate_id 和当前记录版本，advance 使用队列 operation_id 和当前版本，reconcile 按 operation_id 读取远端事实 |
| `session.bind/status/yield`、`events.read/ack` | 绑定当前 Harness、`session_id` 和已认证调用者。带 `session_id` 的读取默认从已消费游标接续，显式 `cursor=0` 可回看 |
| `checkpoint.create/list`、`recover.plan` | 固定对象与引用；未知旧 authority 保持只读恢复 |
| `recover.github` | operator 的 authority scope、request_id、expected_absent=true、target_project_id、数字字符串 repository_id、target_branch；可选 pull_requests 编号与 release_tags，各至多 20 项 |

普通写响应含 `accepted/result/events_cursor`；异步作业返回 `job_id`，以 `job.status` 查询。`resources.migrate_plan` 只读，`resources.migrate` 要求 operator、源摘要和显式请求，先保存意图，再备份/CAS/原子替换。迁移在源文件父目录保留私有 `.coco-resource-migration-locks/`，同一目录项的大小写等路径别名共用同一锁。备份及迁移记录仍保存在 Controller 私有状态目录。未知结果先对账，不重放写入。

最终比较审阅命令均要求 `scope_id`、`run_id` 和 `request_id`。两个 `.reconcile` 使用相同的项目、run 和 Candidate ID，加新的请求 ID 和原 `original_request_id`，由原请求者执行只读对账。必需 CI 的 `checkout_evidence` 含 `workflow_run_id`、`run_attempt`、`artifact_id`。冻结核对专用 PR 的完整比较及当前请求，将证明存入 Candidate 清单。main 与 phase 树相同时存入空变更事实。同一 ref 对已有其他开放 PR 时，具备权限的用户先处理占用 PR，再以新 Candidate ID 继续。

已审阅的专用 PR 可以在 Candidate 获得现有批准、通过保护预检后由 `promotion.open` 采用。采用沿用同一 GitHub PR 编号并创建独立晋升记录。合并和发布继续遵循现有门禁。

升级后启动 daemon 时，会用原请求摘要和派发意图核对旧作业。只有能证明工作树、PR 打开或 Review 请求在派发前已被拒时，才将原作业记为 `FAILED`，保留原错误和事件。沿用原 `job_id` 查询，无法证明的作业继续等待对账。

`promotion.prepare` 和 `promotion.reconcile` 只读取远端并提交本地记录。重启后，按原请求核对本地事务回执，已提交的结果恢复为 `SUCCEEDED`，能确认事务未提交的作业恢复为 `FAILED`。远端晋升写入仍按原操作对账。

`workspace.prepare` 回执未知时，用新的 `request_id` 提交原工作树输入以对账。已核验并绑定的工作树回执会结清同一项目、运行、任务输入版本、分支和基准提交的旧作业。

新阶段由 `decision.submit` 的 `stage_create` 决定记录批准原文、主体和相同阶段参数，使用 `decision_id` 作为 `stage.create` 的 `decision_ref`。上一 run 已发布或取消且执行和写入都已收束后，Controller 只读核对目标 `phase/<version>` 的准确完整 SHA 和适用保护，再另起 `DRAFT`。新阶段仍需确认需求基线，独立工作树的基准提交须包含已批准的 Git 基线。传统分支保护读回仅证明保护事实。

旧数据的首个 run 标识为 `initial`。首次切换后，项目写请求显式传入当前 `run_id`，可从 `project.status` 或 `stage.list` 取得。原项目级 Leader 可继续协调，Worker 凭据只适用于签发时的 run。历史 `stage.get` 提供记录目录，可按原 ID 读取结果和发布事实。阶段切换作业回执继续通过 `job.status` 查阅。

`specs.validate/snapshot` 从本地 Git 的完整 commit 读取原始文档，使用项目 profile 和维度登记表。新快照要求 `official_commit` 等于本机已配置激活分支的精确 ref 头，并记录该来源。重新绑定工作区后，采用新基线前需在当前 checkout 重新生成未批准的快照。已有批准的历史快照沿用保存的证据。长期作业不会在数据库事务内运行 Git。

写入类任务在 `begin/start` 前检查独立工作树、固定仓库身份、分支、HEAD 和授权路径。配置文件事件与轮询共同唤醒刷新，每次调度仍读取当前配置。

任务上下文在预留时固定项目规则来源。有独立工作树的任务使用其基准提交。Profile 修订后重新批准的任务使用获准规格快照的 `official_ref.commit`。没有独立工作树时也使用该快照提交，旧简易基线使用实际 Git checkout 当时的完整 HEAD。Git 项目的登记路径须指向 checkout 根目录。局部规则按任务路径作用域选择。

可用 `policy.resources.config_groups` 和 `policy.resources.constraints` 限定项目资源。Task Brief 的 `resource_policy` 可限定 `config_group`、`allowed_roles` 和 `constraints`。约束可按 `model`、`effort`、`harness` 或 `option_id` 选择，项目、任务和本次查询的约束同时生效。批准链记录筛选和当前修订，预留、启动和回退继续按当前硬约束和原链检查。

### 项目配置修订

1. 暂停本项目，等执行、工作树和外部写入确认收束。用 `project.status` 取 `project.revision`。
2. 用 `decision.submit` 的 `kind="project_policy"` 记录批准。除 `scope_id` 和 `request_id` 外，提交 `expected_revision`、`decision_id`、`actor_id`、`raw_message`、`changes` 和 `task_ids`。 `changes` 提交完整替换的 `policy`、`spec_profile` 或两者，`task_ids` 必须精确覆盖 Controller 算出的影响范围。
3. 用 `project.policy.apply` 提交 `scope_id`、`request_id`、同一 `expected_revision` 和 `decision_ref`（已记录的 `decision_id`）。Controller 复核内容与影响范围后原子采用。用 `project.policy.get` 和 `scope_id`、`policy_revision` 查询当前或历史的配置与批准引用。

`policy_revision` 标识本项目的一次采用。 `profile_revision` 标识规范化 Profile 内容。 `configuration_revision` 标识 ResourceManager 当前加载的资源源配置，项目策略编辑不改该版本。资源约束影响后续资源准入。受规则变更影响的任务保留原证据并等待重新确认，用新 Profile 生成 `specs.snapshot`，再经 `change.propose`、批准和 `change.apply` 恢复。无关任务继续使用原获准 Profile 和证据。恢复旧策略内容也须提交新的批准与采用。

Review 信任规则变更须使用本项目未采用过的 `review_policy_revision`。恢复旧 Review 规则也需要新标签。无关配置修订可继续使用当前标签。

显式执行时限用 Task Brief 的 `budget.max_execution_wall_minutes` 或 `max_execution_wall_seconds`。受托 CLI Runner 在实际子进程启动后计时。当前 native 路径无法强制终止超时的宿主执行，Controller 会拒绝为带显式时限的任务预留或启动 native attempt。

用选定宿主的实际工具完成输入或授权。`subagent.resume` 只登记已观察事件，按填报者保留 `leader_attested` 或 `operator_cli` 来源。`host_event_ref` 指向含 `project_id`、`attempt_id`、`authority_epoch`、`handle`、`request_ref`、`event_id` 和 `event` 的对象，`event` 为 `input_accepted` 或 `resumed`。IPC 事件保存引用，输入原文留在宿主。

用户自带 CLI 可通过[可运行的 Worker 样例](../../examples/cli-worker/README.md)接入现有 Context、Result 与执行链。

受托 CLI 的 stdin 关闭。若 Harness 支持外部登录，完成后由原进程按它自己的协议继续；需要 stdin 或无法继续时，取消该 attempt 并从已验证 checkpoint 接续。CLI 的 `subagent.resume` 返回 `CAPABILITY_UNSUPPORTED`。

Linux 受托 CLI 需要本机 `/proc`、child subreaper 和 pidfd 支持。Runner 在 Harness 退出、取消或超时时终止该次执行的后代，待内核确认没有剩余子进程才释放名额。缺少整树终止回执的活动 attempt 进入 `SUSPECT` 并保留名额。

macOS 受托 CLI 使用当前用户 GUI launchd 域中的临时一次性 job。Runner 负责原进程组及原始回执。取消或同一启动会话内的执行时限届满后，Controller 依原 attempt 的专属资源 coalition 和内核进程身份终止脱组后代。没有取消且时限未届满时，仍活跃的后代继续占用额度。同启动会话内，只有零成员证明持久化并清理 job 后才释放名额。同启动会话内，wrapper 已退出但缺原始回执时，Controller 使用独立的零成员证据恢复。确认退出后记录可证的取消或超时，其余记为 `LOST`，均不采纳业务结果或填写退出码。`LOST` 可由 Leader 在原预算内显式重试。登记、计数、归属或信号无法核验时，原 attempt 保持 `SUSPECT`，重启按原意图对账。跨开机可重放已持久的新版零成员证明，要求本机状态目录、authority、项目、run、epoch 和 attempt 仍匹配。旧开机的进程、coalition 和 launchd job 不参与对账。缺证明、旧格式或身份不匹配仍保持 `SUSPECT` 并占额。连接凭据只通过本次执行的内存管道交给 Runner。

Operator 通过 `harness.observe` 核实 Harness 对应 `family=dsh`、`version=0.2.2-rc.5` 后，Linux Runner 通过内建 DSH 适配识别直接运行 `dsh --profile headless --json` 的结构化资源失败。正常非零退出且内核已确认整树终止时，只采用同一 session 的完整 `final.reason`，将 `AUTH` 记为 `RESOURCE_AUTH`、`RATE_LIMIT` 记为 `RESOURCE_TRANSIENT`。Leader 可按原批准链回退。取消、超时、业务工具错误、Codex 消息、缺失或不匹配的终态继续走各自原处理路径。退出 0 仍校验结果 manifest。[DSH 固定版本事件协议](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/packages/bundle/headless/README.md#machine-readable-output)

同一 Linux DSH CLI 路径使用每次 attempt 的临时交换目录。Runner 管理交换目录，内建适配通过 DSH `--add-dir` 仅授该目录，并通过 `COCO_CONTEXT_PATH` 与 `COCO_RESULT_PATH` 传递冻结上下文副本和结果写入位置。内核确认整树终止后，Runner 收取普通结果文件并清理该目录。Controller 按现有 manifest、任务版本和产物验证接收结果。原控制文件、凭据及工作树不进入交换目录。[DSH 固定版本目录授权](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.5/packages/bundle/headless/README.md#supervising-implementation-tasks)

`budget.max_attempts` 与顶层 `max_attempts` 表达同一任务修订的尝试上限。Controller 取任务上限与已批准回退链上限的较小值，供预留、重试和回退共同使用。

读 Inbox 不改变游标。`events.ack` 默认只确认展示，提交 `consumed=true` 才确认业务消费。`session.yield` 保存 `waiting_on`、`resume_trigger` 和 `next_action`。等待用户时可用 `waiting_on=["user"]`，并记录下一步。当前任务失败仍未消费时，应先处理该事件。

操作摘要、错误和 Inbox 事件包含适用的 `project_id`、`task_id`、`operation_id`。Operator 或项目 Leader 可用 `metrics.read` 在显式作用域读取本次 daemon 运行的近期 IPC 耗时和结果，也可按任务或操作筛选。Runner 在记录输出前按行遮盖已知连接凭据、有名称的敏感值和 URL 鉴权信息，省略超长行并保留日志字节上限。

## 资源信号采集

在状态目录的私有 `resource-probes.json` 中使用 `schema_version: 1`，以 `options` 对象的键绑定当前 `resources.diagnose` 返回的 `option_id`。每项填写精确的 OpenAI-compatible `models_url`（如 `http://localhost:8080/v1/models`）或 `credential_file`，也可同时填写。凭据文件为 owner-only 的纯文本 Bearer 密钥文件，路径可相对于状态目录，并与正整数 `credential_revision` 一起设置。轮换时更新文件和版本。Bearer 只发往配置的 HTTPS 地址或本机回环 HTTP 地址。带鉴权的 HTTP `localhost` 固定连接 `127.0.0.1`，仅监听 IPv6 回环的服务可显式使用 `[::1]`。私有配置及凭据文件不进入 orchestrator 或交接包。

daemon 自动观察已配置且启用的选项，启动时复用新鲜记录，绑定变化或缓存将到期时安排后台作业。候选读取不等待网络。`/models` 查询失败只产生诊断，仍可凭适用的凭据或 Host 信号预计可用。已确认的资源失败及有效冷却保持优先。没有探测配置时继续使用 Host 或 operator 登记的信号。

执行确认的 `RESOURCE_TRANSIENT` 从原 `checked_at` 冷却 60 秒，重启沿用原截止时间。执行未能证明实际凭据绑定时，探测成功或探测凭据轮换不会解除该次失败。Operator 可用 `resources.recheck_failure` 解除当前适用的确切失败，资源版本或失败已变化时返回 `EVIDENCE_STALE`。解除后重新按现有正面信号判断可用性。原请求重放返回原回执，不会解除后续失败。该命令只修改本机观察记录，不执行调用或改动任务回退链。参见[资源可用性估计](Multi_Agent_Delivery_Design.md#d2-原配置可用性估计与热加载v10)和[回退链](Multi_Agent_Delivery_Design.md#d3-candidatesetapprovedfallbackchain-与启动协议v10)。

登记观察前先在 SQLite 写事务外重读私有绑定，事务内再核对当前资源版本。外部文件编辑与 SQLite 提交之间没有共同事务，文件可能在最终读取后变化。

## GitHub 与交接

`setup.github_apps` 生成角色 App 注册清单。私有配置放在状态目录的 `github-apps.json`，配置和 PEM 文件使用 owner-only 权限。共享组织安装可服务多个项目；每个执行令牌只申请配置允许的当前仓库和角色权限。项目 `repository_id` 使用 GitHub 数字 ID。App 私钥和令牌不进入项目数据库或交接包。

在 `github-apps.json` 顶层可选填 `git_https_proxy`，供分支和验证集的 Git HTTPS 推送使用。值为 `http://<回环 IP>:<端口>`，IPv6 地址需加方括号。省略则直连。代理仅转接到 GitHub 的 HTTPS 连接，证书校验和禁止重定向继续生效。推送结果未知时按原操作对账；代理配置不会重置已消费的续接批准。配置随本机保留，回退到不支持该字段的版本前应移除它。

配置了受限用户触发的仓库可由专用用户凭据发表固定的 `@codex review` 评论。状态目录使用 owner-only 的 `github-review-trigger.json`，包含 `schema_version: 1`、`actor` 的 GitHub 数字 `id` 和 `login`，以及 `repositories`。后者以数字仓库 ID 为键，每项写入完整 `repository`（`owner/name`）和本机 `token_file`（相对路径以配置目录为基准）。为每个获准仓库创建一个短期细粒度 PAT，只选择该仓库并授予 Pull requests 读写权限。PAT 文件也使用 owner-only 权限。GitHub 令牌的范围由创建者配置，Controller 另外只允许该仓库的 Review 触发接口。角色 App 继续核对 PR 和 CI。

`review.request` 使用当前 PR record revision，可显式填写正整数 `review_attempt`，默认 1。同一审阅尝试始终绑定原请求身份。已发表的历史 App 请求可用新的显式尝试发送获准的用户请求，有未决请求时先对账。通过 `review.request.reconcile` 提交 `scope_id`、新 `request_id`、`task_id` 和 `original_request_id`，在已切换阶段时同时提交当前 `run_id`。对账作业只读取原评论，找到原作者和精确标记才结清原作业。PR head 已变化时，原回执继续绑定发帖前核验的提交。

`pr.open/refresh`、`review.request`、`artifacts.fetch`、`report.submit` 和 `candidate.freeze` 返回异步作业。`report.validate` 和 `release.status` 直接读取本地记录。`candidate.freeze` 需要 `report_id`、当前项目记录版本及 `checkout_evidence`（`workflow_run_id`、`run_attempt`、`artifact_id`）。`policy.github.integration_checkout` 固定工作流 ID、路径、blob、汇总作业和首个受审步骤。通过的证明绑定实际 phase push 或 dispatch、最终 C 和构建时 main B。PR 与工程门禁以远端事实为准，缺少可信 Review 完成信号会阻塞。`policy.github` 声明当前项目检查集合、Review 身份、平台和发布工作流。外部写入结果不确定时先对账。

Worker 可用 `job.status` 查询自己为当前任务提交的 `pr.open` 作业。请求在写入派发意图前被拒，或有已持久化的明确拒绝回执时，作业返回 `FAILED`。已派发且结果未确认的作业保持 `UNKNOWN`。

`candidate.freeze` 使用当前计划的阶段任务。经批准变更退役的 `SUPERSEDED` 任务及其 PR 仍保留历史，不再计入当前 Candidate 的任务或 PR 要求。

`pr.open.reconcile` 与 Review 对账使用同一组定位字段。由原调用身份提供 `scope_id`、新 `request_id`、`task_id`、`original_request_id`，阶段要求时另传当前 `run_id`。对账仅查询原仓库、原分支、角色 App 作者和操作标记，核对派发前固定的完整提交，确认后更新原作业。早期未记录该提交的未知作业不能用现有分支提交补证。

在 `policy.github.review_evidence` 中固定 `format="codex-review-state:v1"`、Codex 服务的数字 `user_id` 和 `app_id`，并用 `review_actor` 固定服务登录名。`pr.refresh` 分别核验当前 CI 通过、已确认的 CI 后请求，以及同仓库、PR、完整 head 的可信完成摘要。首版只采纳可验证的无发现格式。未知格式、矛盾结果或不能完整解析的发现保留为 `BLOCKED`。每个 head 保留比较基准，以及每份可核验摘要首次观察时的本地 `review_policy_revision` 和证据引用。比较范围或审阅规则改变后，旧摘要缺少适用证据时保持阻塞。可按当前规则判断独立的新摘要。同一评论 ID 和机器状态仅更新时间变化，不能证明新一轮审阅。结果范围为 Codex 服务审阅的 PR diff。最终 C 和合并组 G 各自使用对应门禁。

固定 Review 提示词由用户在 Codex Desktop 配置。`policy.github.review_prompt_sha256` 记录项目预期的平台合同，值须等于[随包参考提示词](../../adapters/codex-review-v1.prompt.md)的 SHA256。增、改、删该值均使用新的 `review_policy_revision`。必需 CI 通过后，获准的单仓用户仅发送 `@codex review` 与操作标记。回执记录预期的 `prompt_sha256`、`schema_sha256` 和实际评论的 `body_sha256`，仅确认请求投递。未知写入按原请求标识和原始完整正文只读核验，包括曾在评论中附带提示词的历史请求。`pr.refresh` 的 `evidence_ref` 保留服务原文供复核。缺少结构化同轮来源证据时，任务与非空变更 Candidate 保持 `REVIEW_UNCONFIRMED`。

GitHub REST 固定使用 `2022-11-28` 版本，PR 门禁通过该版本的 `merge_commit_sha` 核对测试合并和实际合并提交。GitHub 公布的支持期限为 2028 年 3 月 10 日。升级前需迁移这两类提交的远端证据读取。[GitHub API 版本](https://docs.github.com/en/rest/about-the-rest-api/api-versions)

接入新仓库时，在 GitHub 的 Actions 页面确认已启用，并用真实 `pull_request` 工作流运行验证事件触发。REST `actions/permissions` 描述配置许可，`workflow_dispatch` 只验证手动执行。

`report.submit` 和 `release.finalize` 返回含实际权限模式及 GitHub 写入边界的 `report_ref`，可用 `object.get` 读取正式报告。作者原文仍通过 `authored_report_ref` 追溯。新 Candidate 冻结正式报告引用。旧候选已冻结的报告保留原字节。

CLI 的 `branch.push` 与 MCP 的 `delivery_command` 调用同一异步作业。用 `job.status` 查询；Worker 只能对自己的任务发起推送，并查询自己提交的分支作业。推送结果为 `UNKNOWN` 时，用 `branch.push.reconcile` 查询原请求。对账只读取远端引用，可确认结果同时更新原作业。远端仍无法确认时，原作业保留 `UNKNOWN`，后续观察使用新的对账请求 ID。

`branch.push` 和 `verification.prepare` 的未知结果可在作业中附带 `git_push_diagnostic`，记录超时、启动错误编号或进程退出码及目标 ref 的回执情况。作业状态仍由远端对账确认。

Develop 合入 phase 后，先把精确的新 phase 提交取回本地 Git，再用 `pr.sync.prepare` 提交 `scope_id`、`run_id`、`request_id`、`task_id`、Test 任务记录的 `expected_revision`、`expected_pr_revision` 和完整 `phase_commit`。Controller 保留原任务、分支和 PR，冻结新的任务输入。新 Test attempt 从原 head 把固定 phase 合入自身分支，提交仅含 Test 授权路径差异的合并结果。首版只支持可重建的无冲突两父合并，冲突需停止并回工程处理。

执行 `branch.push` 后，原 PR 仅在同分支的新 head 确认时改绑到新 attempt。回执未知时先用 `branch.push.reconcile`。成功回执包含 `pr_revision`，用于对新 head 调用 `pr.refresh`。`pr.ready` 用相同作用域和任务、当前 PR 的 `expected_revision`、完整 `head_sha` 和新 `request_id` 将原 draft 转为 ready。`pr.ready.reconcile` 提交同一任务、原 `original_request_id` 和新 `request_id` 进行只读对账。CI、Review 和必要组合验证仍按新 head 重新验证，合并队列独立执行全部门禁。

`pr.integrate`、`promotion.open` 和 `promotion.apply` 同样返回异步 `job_id`。不确定结果用对应的 `.reconcile` 命令核对远端，提交同一任务或 Candidate、原 `original_request_id` 和新的 `request_id`。仅 `promotion.open.reconcile` 同时需要当前 Candidate 的 `expected_revision`。

原生队列命令返回本地 `job_id`。通过 `job.status` 读取队列操作状态和版本。队列使用的 Integrate App 单仓令牌需要 Contents、Pull requests、Checks 和 Merge queues 写权限，以及 Actions 读权限。验证合并组时，`merge_queue.advance` 还需要 `workflow_run_id`、`run_attempt` 和 `artifact_id`。不确定的写入附带持久的 `remote_operation_id`；用 `merge_queue.reconcile` 提交该值及新的 `request_id`。只有内层待确认步骤已经对账才关闭相关未知作业，队列等待期间仍保留实际远端状态。

新入队使用 GraphQL 按固定 PR 和完整 head 提交一次，匹配的实际队列条目才确认成功。Controller 只读查询原保护记录中登记的 Integrate App 登录名，并用 Bot 节点 ID 核对 GraphQL 入队者。历史 REST 入队若已有请求 UUID，继续只读查询该回执。结果未知时重放原命令只返回原作业，使用 `merge_queue.reconcile` 观察。

### 组合验证

在 `policy.github` 配置 `combined_verification_required=true`、`pr_pairs`、`verification_checks` 和 `verification_checkout`。每个任务只属于一个 Test/Develop 配对，`pr_pairs` 项使用 `test_task_id` 和 `develop_task_id`。指定 `verification_checkout` 的 `workflow_id`、`workflow_path`、`workflow_blob`、`producer_job`、`untrusted_step`，让获批工作流在 `verification/*` 分支上执行并上传真实检出证据。两条 PR 已关联当前已验证的任务输出，且当前阶段基线和两条 PR 的提交可从项目本地 Git 读取后，按以下顺序操作。

1. `deliveryctl verification.prepare --payload '{"scope_id":"project","request_id":"verify-1","expected_revision":7,"test_task_id":"tests","develop_task_id":"feature"}'`。`expected_revision` 是当前项目记录版本。命令返回 `job_id`，轮询 `job.status` 读取结果中的 `verification_id`、`revision`、`branch` 和 `tested_sha`。
2. `deliveryctl verification.observe --payload '{"scope_id":"project","request_id":"observe-1","verification_id":"<verification_id>","expected_revision":2,"workflow_run_id":123,"run_attempt":1,"artifact_id":456}'`。填写当前组合记录版本和该临时分支的实际工作流、尝试及汇总证据归档。`job.status` 的结果包含组合 `PASS`、`FAIL` 或 `BLOCKED`。
3. 如果 prepare 作业为 `UNKNOWN`，先用 `verification.reconcile` 提交同一 `scope_id`、作业记录中的 `verification_id` 和新的 `request_id`。确认远端引用后，原作业也会收敛。远端引用尚未确认时，继续用新的对账请求观察。

只有获得具体的人工续接批准，operator 才可对原操作执行一次 `verification.retry`。先用同作用域的 `object.put` 保存 JSON 证据，字段为 `original_job_id`、`completed_event_seq`、原完整 `source_commit`。再调用 `decision.submit`，填写 `kind=verification_retry`、`scope_id`、当前 `run_id`、`request_id`、`decision_id`、`verification_id`、验证集当前 `expected_revision`、`exit_evidence_ref`、`actor_id` 和实际批准原文 `raw_message`。调用 `verification.retry` 时提交相同项目、run、验证集和版本，以及新的 `request_id` 和 `decision_ref`。

续接作业从持久记录读取目标。已指向原提交的 ref 只做对账。缺失的 ref 仅在原进程结束、当前组合输入与重建结果一致且决定未消费时才尝试创建。其他提交不会被覆盖，仍未知时继续用 `verification.reconcile`。已消费的决定和相同请求都不能再派发。

若前次续接仍为 `UNKNOWN`，另行人工批准后沿用相同命令。新 `exit_evidence_ref` 指向同作用域的 JSON，填写前次续接的 `previous_job_id` 和其 `completed_event_seq`。Controller 核实最近一次续接的实际 Git 退出，绑定当前组合版本和私有 `github-apps.json` 中规范化的 `git_https_proxy` 摘要。代理或组合漂移时须重新核验。只读对账可一次结清关联的原作业和全部续接作业。

MCP 经 `delivery_command` 提交相同命令和参数。单独的 Test、Develop PR 仍需各自的 CI、Review 和实际集成。任一来源 head、基线或策略变化后重新 prepare 并观察对应版本；Develop 已合入当前 phase 时可保留其来源 PR 并针对新基线重新验证 Test。

### 私有交接

`handoff.keygen` 在 authority scope 创建私有 AES key_file。`handoff.export` 使用项目 revision、destination 和 key_file；`handoff.import` 使用 authority scope、source、target_project_id、expected_absent 和 key_file。密钥独立传递。导入后的新命名空间保持只读，`recover.plan` 选择输入闭合的检查点。已配对的源端通过 `handoff.prepare` 交出写权，目标端使用 `recover.apply` 验证可信源状态后接管。省略 `transport` 时沿用本机配对，目标从 owner-only `recovery-sources.json` 的源 authority ID 对应绝对路径核验本机源状态。只读导入及已交权源的状态、诊断和恢复计划明确提示：CoCo 阻止新凭据与远端写入，但旧设备已持有的 GitHub 凭据可能仍有效。

跨设备时，源 operator 用 `handoff.authority` 的 `signing_identity: true` 取得源 ID、Ed25519 公钥及指纹，目标用普通 `handoff.authority` 取得目标 ID。核对两端 ID 和源指纹后，目标在同一私有配置中将源 ID 映射到 `{"ed25519_public_key":"<源公钥>"}`。源以 `handoff.prepare` 的 `transport: "portable"` 固定目标、交出写权，并按原命令导出同一 prepare。目标导入后重绑干净工作树和本机资源。`recover.apply` 使用目标自己的 Leader App 只读凭据核验仓库及签名固定的目标分支提交。对账失败继续只读，可重跑原恢复检查。源已交权时可重导同一冻结快照。

检查点通过 `rules_snapshot_ref` 保留已采用结果对应的冻结规则，包括公共及角色规则原文、适用的 `AGENTS.md` 路径和内容，以及已记录的 Git 提交。规则快照随私有包传递，原执行工作区留在源端。缺少可验证规则的历史任务及其依赖者进入重做计划。目标端接管时，保留的任务继续引用原规则快照。

私有包保留已关闭的阶段记录和可迁移证据，恢复前沿只选当前阶段的检查点。切换或导入版本化阶段状态后，旧版 daemon 会拒绝打开该数据库。

没有私有包时，`recover.github` 返回异步作业。它使用目标仓库的 Leader App 只读权限，记录指定分支、PR 和 Release 的已观察事实。新命名空间保持 `RECOVERY_READ_ONLY`；用 `recover.plan` 读取缺失的可信需求、Oracle、验收和 authority 证据。Release 资产摘要来自 GitHub 元数据，下载后的文件字节仍需核验。

## 验证和边界

执行 `python -m pytest -q`。测试使用临时状态、合成资源、实际本机子进程、官方 MCP SDK 和合成 GitHub 响应；不调用付费模型或自动写真实 GitHub。远端 CI 结果需实际运行后确认。

完整发布仍需保护规则、真实 CI/Review/集成探针、Candidate 与人工验收。Windows daemon、真实签名安装及跨设备实机恢复尚未验证。
