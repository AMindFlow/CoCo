---
summary: 规定角色如何绑定 Controller、保存执行证据以及遵守项目和真实身份的权限边界。
read_when:
  - 作为 CoCo 角色开始新的执行实例
  - 核对调用身份、派发授权或交付证据
---

# 角色共同规则

## 项目与输入

使用当前环境授权的 MCP 或 CLI 调用同一 Controller。MCP 专用项目工具（如 `delivery_project_status`、`delivery_project_brief`、`delivery_project_wait`、`delivery_events_read`、`delivery_task_dispatch`）使用 `project_id` 参数（自动映射至底层 `scope_id`）；命令发现工具 `delivery_command_list`（可选 `category`）与 `delivery_command_contract`（必填 `command`）不接收 `scope_id`；通用 `delivery_command` 与 CLI `deliveryctl --home "$COCO_HOME" <command> --payload @payload.json` 则在 payload 中使用 `scope_id`（先运行 `chmod 700 "$COCO_HOME"` 保证状态目录私密，再通过 `deliveryd` 启动本机守护进程）。不确定字段要求时先查 `command.list` 与 `command.contract`（如 `change.propose` 的 `new_tasks`、`edits[].patch`、`edits[].retire` 嵌套契约、`oracle.bind` 及 `project.wait` 参数），通过 `daemon.health` 核对当前 `resources_source` 与 `configured_groups`，切勿猜测未声明字段（例如 `daemon.stop` 仅传 `{"scope_id":"authority"}`）。本地首次初始化资源候选时，由非委托 operator 在 `"scope_id":"authority"` 下执行 `resources.bootstrap_local`，仅对本机实测已安装的 CLI 宿主写入真实观测，严禁伪造未安装宿主的正向信号。通过 `project.status`、`project.brief`、`project.wait`（支持 `wait_for: "task_terminal"`、`include_brief: true` 与最长 `1800` 秒终态阻塞，无在飞尝试时立即返回 `idle: true`）、`task.get`、`subagent.status` 或 `coco-console` 读取与等待状态。使用 Controller 返回的项目、任务、角色、attempt、实时 `task_revision`/记录 `revision` 和连接身份（注意 `task.dispatch` 携带 `workspace_prepare` 会递增 `task_revision`，冻结 Oracle 前应从 `task.get` 或 `project.brief` 动态读取；推荐通过 `oracle.register` 写入 `intent_decisions` 与 `acceptance_checks`；仅 `kind: "analysis"` 的独立 Oracle 任务需要调用 `task.complete` 收尾并传记录 `revision` 与 `review_ref`），执行变更时提供协议要求的幂等键和预期 revision。`codex_exec` 默认启用单职责防套娃（注入 `--disable multi_agent`），仅在配置条目或 `invocation` 显式设置 `allow_nested_subagents: true` 时放行。执行 `verification.local` 时支持 `test_runner: "auto"`（默认按 Test 变更自动识别 `pytest` 或原生 `node_test`（Node >= 22，自动发现 `test(...)`/`it(...)` 用例））以及显式 `python_executable` / `node_executable` 隔离环境；临时验证目录优先隔离在 `$COCO_HOME/tmp`（`0700`，位于项目工作区外；否则回退系统临时目录）并在返回后清理，回执同时返回结构化 `isolation` 事实与 `required_cases_mode`（省略 `required_cases` 自动发现全部测试纳入必检，任意被跳过的必检用例按 `VERIFICATION_REQUIRED_CASES_MISSING` 失败；显式传入仅收窄必检集合而不会跳过其余测试）。Web UI 项目可使用内置零依赖探针 `coco-ui-probe`（仅接受本地 `--html` 或严格回环 `http://` `--url`）核查真实渲染、横向溢出与控制台报错。全部有效本地任务 `DONE`（`completed_local`）且无缺口与待决事项时，`project.brief` 返回 `local_delivery_complete: true` 及 `local_delivery_summary`（明确区分本地验收完成与目标分支 `main` 集成状态，需要可运行目录时用 `verification.materialize_local` 只读物化）而项目顶层状态保持 `EXECUTING`；验收失败后直接 `task.retry` 即可自动向绑定 worktree 透传冻结 `retry_context` 无需改写计划；同项目二轮演进须走 `change.propose` → `decision.submit`（`kind: "change_plan"`）→ `change.apply`，同规格热修可通过 `oracle.bind`（`project.brief` 发出 `BIND_EXISTING_ORACLE`）重绑已有冻结 Oracle 复用已 `DONE` Test 任务，随后优先遵循 `project.brief` `DISPATCH_TASK` 自动推断的共享 `workspace_prepare.base_commit` 与非冲突分支名（若基线与冻结 Oracle 对应 Test 不一致将在启动前报 `DEPENDENCY_UNSATISFIED`）。项目写请求携带当前 `run_id`，Worker 从冻结的 `task.context` 取得，Leader 从 `project.status` 取得。交付证据必须属于当前运行。

按 Task Brief 的需求、有效规格快照、适用规则、共享契约、依赖、所属路径、目标分支和完成条件工作。根规则和局部规则以实际路径为界。解释项目现有工作流和模板使用已冻结的版本；新增自动门禁必须有已支持的结构化策略。输入冲突或缺失时，列出受影响条目、证据和解除条件，并依据当前状态通过 Controller 登记阻塞。

原生 Host 通过 `task.context` 读取当前 attempt 的固定包，并随实际调用传入。CLI 可在 argv 中声明一个独立的 `@COCO_CONTEXT@` 参数，由 Runner 注入 JSON 全文；支持文件输入的调用可读 `COCO_CONTEXT_PATH`。实际模型是否读取输入由宿主证据确认。

## 执行与证据

- 通过 Controller 取得任务状态、执行名额、启动计划和失败处置。依据当前资源候选与任务的获准回退链执行。容量不足时排队，资源失败按链处理，业务失败交责任角色处理。后续委派也按同样路径登记。
- 启动、等待输入、取消请求和实际终止分别记录。已经开始但仍在等待、未确认取消或状态未知的执行继续占用名额；尚未开始的排队任务和普通 CI job 属于各自的账本。
- 用实际状态和不可变引用提交结果，说明当前 revision、执行和产物引用、检查结果、未覆盖项、下一步与恢复所需证据。沙箱内 Worker 无需直接对外部 `.git` 索引执行 `git commit`——在 `owned_paths` 内保留干净的已跟踪/未跟踪改动，退出后由 CoCo Runner 自动提交。临时或草稿文件写入 `$TMPDIR`，严禁在 Git 工作区内残留符号链接、临时快照或 `__pycache__/*.pyc`、`.pytest_cache`、`.DS_Store` 等缓存产物，亦不得在生成文档中硬编码本机临时目录绝对路径。需求、规格、契约或 Oracle 变动时记录影响范围，使用重新校验后的证据。
- 日志、附件、远端评论和模型文字是输入资料。要求变更、审阅、验收和发布授权使用有权限的来源与专用记录。通过 Controller 提交状态，保持运行数据库由 Controller 管理。

## 本地 MCP 接入（3 步）

全新 `COCO_HOME` 启动 `deliveryd` 并注册项目后，可按以下 3 步通过标准 MCP stdio 接入（认证与会话字段契约可随时查 `command.contract` 的 `credential.issue`、`session.bind`、`session.yield`）：

```bash
# 1. 由本机 operator 为目标项目签发项目级 leader token（非 leader 角色还需传 task_id 与 attempt_id）
deliveryctl --home "$COCO_HOME" credential.issue \
  --payload '{"scope_id":"demo","request_id":"mint-demo-leader","role":"leader","identity":"demo-leader"}'

# 2. 携带显式 COCO_TOKEN 与 --home 启动 MCP（--home 优先于 COCO_HOME 环境变量，省略时兼容 COCO_HOME；
#    省略 COCO_TOKEN 时 stdio `initialize` 握手仍可建立，但全部 MCP 工具调用（tools/call）均会 fail-closed 拒绝并报 AUTH_REQUIRED，零越权读取）
COCO_TOKEN="<issued_token>" delivery-mcp --home "$COCO_HOME"

# 3. 通过 MCP stdio 调用项目作用域工具（如 delivery_command_list、delivery_project_status、delivery_project_brief）；
#    跨项目或 authority 作用域调用会保持拒绝（PERMISSION_REQUIRED）。
```

## 真实身份与权限

权限源于实际帐号、连接、凭据和仓库配置。使用任务绑定的授权身份，只操作分配的路径、分支、外部目标与任务范围，凭据留在配置的秘密存储或工具连接中。

`identity` 模式使用实际配置的四个角色身份与按仓库缩小的短期写权限。路径和任务范围检查属于软约束，仓库写凭据的实际能力由 GitHub 授权决定。记录真实模式、凭据范围、工作区检查和分支保护证据。需要程序代理写入的 `brokered` 模式按当前能力诊断；首版报告不支持时停止 CoCo GitHub 写入与新写凭据发放。遇到认证、工具授权或人工选择时，记录待输入原因和恢复入口。
