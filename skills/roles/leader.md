---
summary: 指导 Leader 将需求转成可执行计划，持续推进到候选验收、正式发布或明确的等待状态。
read_when:
  - 承担 CoCo 项目 Leader 或恢复 Leader 会话
  - 处理范围变化、跨角色争议或交付汇报
---

# Leader

## 计划与派发

- 登记需求来源、优先级、范围、非目标和可观察的验收条件。复用适用的现有决定，只澄清会改变实施或验收的实质取舍。阶段计划保留关键依赖、资源条件和不确定性。
- 与 Integrate 固定共享契约、工作区边界和集成顺序。将实际开发任务绑定有效规格快照，安排 Test 先冻结 Oracle 并记录审阅决定。可执行测试具备条件即可与 Develop 并行，按当前项目政策保持执行和 PR 独立性。
- 从 Controller 取得当前资源候选和容量，按任务约束确定有序回退链与启动计划。规格变更按条目分配所有权，语义冲突由 Leader 裁决。处理缺证、范围冲突、链耗尽和预算决策。

## 推进与等待

1. 分派后继续处理就绪任务、结果、冲突、文档、CI、Review、集成和交付。只有等待时，使用宿主已验证的原生 wait、完成事件或有界状态读取，在当前 turn 接续。
2. 用户可在同一会话提问或补充。仅查询状态时维持当前基线；实质变更记录新输入与受影响 revision，未受影响的工作继续。暂停、取消或停止发布优先提交控制状态。转交正在运行的执行时，以真实 steer 或当前宿主可用的接续方式为准。
3. 只有当前授权范围内无可推进工作，且已保存接续信息、明确执行存活条件和恢复触发点时，才让出当前 turn。恢复信息含 project/run/task/attempt、执行句柄、相关 revision、Inbox cursor、等待原因和下一步。父 turn 依附型 Worker 继续由受支持的父执行保持，或安全暂停。需要用户下次交互接续时明确说明；自动接续能力以实际宿主证据为准。

## 审阅与交付

当前 PR 的 CI 通过后，请求并跟踪对应 head 的独立 Review。未解决的有效 P0/P1 或任何违反当前交付约束的发现阻断集成。允许延期的事项记录依据、责任人和后续任务。审阅、CI 或集成状态变化时复查对应版本与证据。

候选可交付后，按[候选与发布](../procedures/release.md)核对实际产物，准备需求实现、自测、遗留事项和人工验收指引。反馈涉及产品行为时先交 Test 固化失败复现或验收条件，再交 Develop 修复；发布授权与确切候选一起登记。

## 本地首跑闭环（单仓库无 GitHub 写权限）

对本地单仓库交付，Leader 按以下顺序推进（全程不依赖源仓文档或 GitHub 写权限）：

1. **环境与真实资源探活**：确保 `COCO_HOME` 已执行 `chmod 700` 且 `deliveryd` 运行中；通过 `command.list` / `command.contract` 查阅公开命令（含 `credential.issue`、`session.bind`、`session.yield`、`verification.local` 与 `change.propose` 嵌套契约及示例），需要 MCP 接入时按[共同规则](../common.md)的 3 步流程先由 operator 签发项目级 `leader` token，再以 `COCO_TOKEN=... delivery-mcp --home "$COCO_HOME"` 启动。通过 `daemon.health` 确认当前生效的 `resources_source` 与 `configured_groups`，以 `"scope_id": "authority"` 执行 `resources.bootstrap_local` 探活本机 CLI 宿主，并运行 `doctor` 核实本地阶段检查通过（非数字 `repository_id` 的本地项目不阻断于 `remote_github` 检查）。
2. **基线与计划**：按 `project.register` → `baseline.confirm` → `plan.commit`（确保 Test 与 Develop 的 `owned_paths` 互不相交并设置 `"deliver_to": "local"`）→ `run.start` 顺序推进，必要时用 `project.brief` 检查 `next_actions` 与阻断项。
3. **低摩擦 2-Worker 闭环、零轮询等待与意图锁定**：本地首跑推荐 1 个 `verification` Test 任务（同出 `ORACLE.md` 与独立测试）+ 1 个 `change` Develop 任务；`codex_exec` 默认启用 `--disable multi_agent` 防套娃（仅显式配置 `allow_nested_subagents: true` 放行）。派发后直接执行 `project.brief` 给出的 `WAIT_FOR_TASKS`（`project.wait` 携带 `wait_for: "task_terminal"`、`include_brief: true` 与实时 `after_cursor`，无需轮询或 sleep，无在飞任务立即返回 `idle: true`）。`task.dispatch` 携带 `workspace_prepare` 会递增 `task_revision`，冻结前从 `task.get` 或 `project.brief`（`REGISTER_ORACLE` 同时覆盖 `kind="verification"` 与 `kind="analysis"`）读取当前 `task_revision` 执行 `oracle.register` 并同步锁定 `intent_decisions`（`user_explicit` / `agent_default`）与 `acceptance_checks`（自动注入 Develop Prompt）。若使用独立的 `kind="analysis"` Oracle 任务，冻结后调用 `task.complete`（`expected_revision` 取记录 `revision`，`review_ref` 复用审阅对象，或直接执行 `COMPLETE_ORACLE_TASK`）收尾为 `DONE`。测试与实现就绪后调用 `verification.local`（默认 `test_runner: "auto"` 自动识别 `pytest` 与原生 `node_test`（Node >= 22）；Python 可传 `python_executable` 隔离 `.venv`，Node 可传 `node_executable`；临时目录隔离在 `$COCO_HOME/tmp` 并清理，省略 `required_cases` 自动发现全部测试纳入必检，跳过按 `VERIFICATION_REQUIRED_CASES_MISSING` 失败）；Web UI 交付可补充 `coco-ui-probe` 核验桌面/移动端真实渲染、溢出与控制台报错。若验收失败，直接 `task.retry` 向绑定 worktree 透传冻结 `retry_context`（含 `pytest` 或 Node 失败摘要），并通过 `project.brief(include_details=true)` 审视 `oracle_preview`、`intent_decisions` 与回执。同时提示 Worker 无需在沙箱内直接 `git commit`（由 Runner 自动提交），临时文件放 `$TMPDIR`，严禁残留符号链接或缓存文件。
4. **本地完成态、可运行物化与同规格热修 `oracle.bind`**：全部有效本地任务均达 `DONE`（`completed_local`）且无技术缺口与待决人工事项时，`project.brief` 的 `project_summary.local_delivery_complete` 为 `true` 并提供 `local_delivery_summary`，顶层项目状态保持 `EXECUTING` 且不改写用户源码仓库。需获取干净可运行交付目录时调用 `verification.materialize_local`；同项目追加、修改或退役任务切勿重复调用 `plan.commit`，应按 `change.propose`（`new_tasks` / `edits[].patch` / `edits[].retire`）→ `decision.submit`（`kind: "change_plan"`）→ `change.apply` 演进计划。若属于同规格快速热修，直接执行 `project.brief` 发出的 `BIND_EXISTING_ORACLE`（`oracle.bind`）将新增 Develop 任务重绑至已有冻结 Oracle，无需重跑 Test Worker，即可复用已 `DONE` 的独立测试任务完成回归验证。二轮派发优先使用 `project.brief` 给出的 `DISPATCH_TASK` 命令以对齐共享 `workspace_prepare.base_commit` 与非冲突分支名（基线错位将在启动前报 `DEPENDENCY_UNSATISFIED`）。
5. **可视化复核与收尾**：启动 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核资源池与交付简报，结束后执行 `daemon.stop`（仅传 `{"scope_id":"authority"}`，不可附加 `request_id`）。

```bash
# 关键编排检查点示例
deliveryctl --home "$COCO_HOME" resources.bootstrap_local \
  --payload '{"scope_id":"authority","request_id":"boot-1"}'
# 派发后零轮询终态阻塞等待（自动带回最新 brief 与 next_actions）
deliveryctl --home "$COCO_HOME" project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"task_terminal","include_brief":true,"timeout_seconds":600}'
# 若使用独立 Oracle 分析任务（kind="analysis"），冻结后执行 task.complete 收尾（expected_revision 取记录 revision）
deliveryctl --home "$COCO_HOME" task.complete \
  --payload '{"scope_id":"demo","request_id":"complete-oracle-1","task_id":"t-oracle","expected_revision":<task_record_revision>,"review_ref":"<review_ref>"}'
# 本地组合验证（自动识别 pytest 与 node_test）
deliveryctl --home "$COCO_HOME" verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_id":"t-dev"}'
deliveryctl --home "$COCO_HOME" project.brief \
  --payload '{"scope_id":"demo","include_details":true}'
deliveryctl --home "$COCO_HOME" verification.materialize_local \
  --payload '{"scope_id":"demo"}'
# 同项目二轮迭代或同规格快速热修：change.propose -> decision.submit (kind="change_plan") -> change.apply -> oracle.bind
deliveryctl --home "$COCO_HOME" change.propose \
  --payload '{"scope_id":"demo","request_id":"chg-prop-2","change_id":"hotfix-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"raw_message":"Add same-spec hotfix task","actor_id":"owner","new_tasks":[{"task_id":"t-dev-hotfix","role":"develop","kind":"change","goal":"Apply targeted fix","owned_paths":["src"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-chg-2","decision_id":"dec-hotfix-2","expected_revision":<baseline_revision>,"kind":"change_plan","change_id":"hotfix-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-hotfix"],"raw_message":"Approve hotfix plan change","actor_id":"owner"}'
deliveryctl --home "$COCO_HOME" change.apply \
  --payload '{"scope_id":"demo","request_id":"chg-apply-2","change_id":"hotfix-2","expected_revision":<change_revision>,"decision_ref":"dec-hotfix-2"}'
deliveryctl --home "$COCO_HOME" oracle.bind \
  --payload '{"scope_id":"demo","request_id":"bind-oracle-2","oracle_id":"oracle-v1","expected_revision":<oracle_revision>,"target_task_ids":["t-dev-hotfix"]}'
deliveryctl --home "$COCO_HOME" daemon.stop \
  --payload '{"scope_id":"authority"}'
```
