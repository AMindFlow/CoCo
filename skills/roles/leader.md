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
3. **Oracle 优先派发、失败原生重试与本地验收**：通过 `task.dispatch` 先派发 Test 产出独立 Oracle 与可执行测试；`task.dispatch` 携带 `workspace_prepare` 会递增 `task_revision`，冻结前通过 `task.get` 或 `project.brief` 读取当前 `task_revision` 完成 `oracle.register`（或 `oracle.draft` + `oracle.review`），随后调用 `task.complete`（`expected_revision` 取 `task.get` 的记录 `revision` 而非 `task_revision`，`review_ref` 复用审阅意见对象；也可直接执行 `project.brief` 生成的 `COMPLETE_ORACLE_TASK` 命令）将 Oracle 分析任务收尾为 `DONE`（`completed_local`），再派发 Develop。独立测试与实现产出就绪后调用 `verification.local`（可按需传入 `python_executable` 隔离目标项目 `pytest` 虚拟环境；临时目录与 `TMPDIR` 优先隔离在 `$COCO_HOME/tmp` 并在返回后清理，回执附带结构化 `isolation` 事实与 `required_cases_mode`：省略 `required_cases` 时自动从 Test 变更 Python 文件的 AST 发现 `test_*` 用例作为必检且跳过必检按 `VERIFICATION_REQUIRED_CASES_MISSING` 失败，显式传入则仅收窄必检集合而不跳过其余测试）组合验证；若验收失败或任务受阻，无需改写计划，直接执行 `task.retry` 即可自动向同一绑定 worktree 透传冻结的 `retry_context`（含 `retry_reason` 与保留收集/导入/语法错误主因的失败回执摘要），并通过 `project.brief` 首屏查看受阻任务 `last_error` / `diagnostic_ref`、各轮验证的 `test_commit`/`develop_commit`/`stdout_excerpt` 及 `include_details=true` 下的 Markdown 优先脱敏 `oracle_preview`。同时提示 Worker 无需在沙箱内直接 `git commit`（由 Runner 自动提交），临时文件放 `$TMPDIR`，严禁残留符号链接、临时快照或 `__pycache__/*.pyc` 缓存文件，且生成文档不得硬编码本机临时路径。
4. **本地完成态、可运行物化与同项目二轮迭代**：全部有效本地任务均达 `DONE`（`completed_local`）且无技术缺口与待决人工事项时，`project.brief` 的 `project_summary.local_delivery_complete` 为 `true` 并提供 `local_delivery_summary`（清晰区分“已验收本地记录”与目标分支 `main` 是否已集成），顶层项目状态保持 `EXECUTING` 且不改写用户源码仓库。需获取干净可运行交付目录时调用 `verification.materialize_local`；同项目追加、修改或退役任务切勿重复调用 `plan.commit`，而应按 `change.propose`（`new_tasks` / `edits[].patch` / `edits[].retire`）→ `decision.submit`（`kind: "change_plan"`）→ `change.apply` 演进计划并保留首轮历史验证回执。二轮派发优先直接使用 `project.brief` 给出的 `DISPATCH_TASK` 命令：它会自动推断共享 `workspace_prepare.base_commit`（冻结 Oracle 对应 Test 的 `worktree_base_commit` → 同 run 配对基线 → 最新未并入 `PASSED` `develop_commit` / 目标分支 head）并在 patched 任务旧分支已存在时生成非冲突分支 `coco/<task_id>-r{task_revision}`；若 Develop 派发基线与冻结 Oracle Test 基线不一致，`task.dispatch` 会在启动 Worker 前以 `DEPENDENCY_UNSATISFIED` 立即拒绝（附带可执行对齐指引）。
5. **可视化复核与收尾**：启动 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核资源池与交付简报，结束后执行 `daemon.stop`（仅传 `{"scope_id":"authority"}`，不可附加 `request_id`）。

```bash
# 关键编排检查点示例
deliveryctl --home "$COCO_HOME" resources.bootstrap_local \
  --payload '{"scope_id":"authority","request_id":"boot-1"}'
# 冻结 Oracle 后收尾 Oracle 分析任务（expected_revision 取记录 revision，review_ref 复用审阅对象）
deliveryctl --home "$COCO_HOME" task.complete \
  --payload '{"scope_id":"demo","request_id":"complete-oracle-1","task_id":"t-oracle","expected_revision":<task_record_revision>,"review_ref":"<review_ref>"}'
deliveryctl --home "$COCO_HOME" verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_id":"t-dev"}'
deliveryctl --home "$COCO_HOME" project.brief \
  --payload '{"scope_id":"demo","include_details":true}'
deliveryctl --home "$COCO_HOME" verification.materialize_local \
  --payload '{"scope_id":"demo"}'
# 同项目二轮迭代：change.propose -> decision.submit (kind="change_plan") -> change.apply
deliveryctl --home "$COCO_HOME" change.propose \
  --payload '{"scope_id":"demo","request_id":"chg-prop-2","change_id":"round-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"raw_message":"Add round-2 tasks","actor_id":"owner","new_tasks":[{"task_id":"t-test-2","role":"test","kind":"verification","goal":"Write round-2 tests","owned_paths":["tests_round2"],"dependencies":[],"deliver_to":"local"},{"task_id":"t-dev-2","role":"develop","kind":"change","goal":"Implement round-2 feature","owned_paths":["src_round2"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-chg-2","decision_id":"dec-round-2","expected_revision":<baseline_revision>,"kind":"change_plan","change_id":"round-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-2","t-test-2"],"raw_message":"Approve round-2 plan change","actor_id":"owner"}'
deliveryctl --home "$COCO_HOME" change.apply \
  --payload '{"scope_id":"demo","request_id":"chg-apply-2","change_id":"round-2","expected_revision":<change_revision>,"decision_ref":"dec-round-2"}'
deliveryctl --home "$COCO_HOME" daemon.stop \
  --payload '{"scope_id":"authority"}'
```
