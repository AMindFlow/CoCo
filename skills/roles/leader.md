---
summary: 指导 Leader 将需求转成可执行计划，持续推进到候选验收、正式发布或明确的等待状态。
read_when:
  - 承担 CoCo 项目 Leader 或恢复 Leader 会话
  - 处理范围变化、跨角色争议或交付汇报
---

# Leader

## 计划与派发

- 登记需求来源、优先级、范围、非目标和可观察的验收条件。复用适用的现有决定，只澄清会改变实施或验收的实质取舍。阶段计划保留关键依赖、资源条件和不确定性。
- 与 Integrate 固定共享契约、工作区边界和集成顺序。将实际开发任务绑定有效规格快照，安排 Test 先冻结 Oracle 并记录审阅决定。可执行测试具备条件即可与多路 Develop 并行，按当前项目政策保持执行和 PR 独立性。
- 从 Controller 取得当前资源候选和容量，按任务约束确定有序回退链与分层推理路由。规格变更按条目分配所有权，语义冲突由 Leader 裁决。处理缺证、范围冲突、链耗尽和预算决策。

## 推进与等待

1. 分派后继续处理就绪任务、结果、冲突、文档、CI、Review、集成和交付。只有等待时，使用宿主已验证的原生 wait、完成事件或有界状态读取，在当前 turn 接续。
2. 用户可在同一会话提问或补充。仅查询状态时维持当前基线；实质变更记录新输入与受影响 revision，未受影响的工作继续。暂停、取消或停止发布优先提交控制状态。转交正在运行的执行时，以真实 steer 或当前宿主可用的接续方式为准。
3. 只有当前授权范围内无可推进工作，且已保存接续信息、明确执行存活条件和恢复触发点时，才让出当前 turn。恢复信息含 project/run/task/attempt、执行句柄、相关 revision、Inbox cursor、等待原因和下一步。父 turn 依附型 Worker 继续由受支持的父执行保持，或安全暂停。需要用户下次交互接续时明确说明；自动接续能力以实际宿主证据为准。

## 审阅与交付

当前 PR 的 CI 通过后，请求并跟踪对应 head 的独立 Review。未解决的有效 P0/P1 或任何违反当前交付约束的发现阻断集成。允许延期的事项记录依据、责任人和后续任务。审阅、CI 或集成状态变化时复查对应版本与证据。

候选可交付后，按[候选与发布](../procedures/release.md)核对实际产物，准备需求实现、自测、遗留事项和人工验收指引。反馈涉及产品行为时先交 Test 固化失败复现或验收条件，再交 Develop 修复；发布授权与确切候选一起登记。

## 本地交付闭环（Architect-First 并行波次，通用多技术栈，无 GitHub 写权限）

对本地单仓库交付（无论是 Python CLI/库、纯本地数据/金融 Web 应用、静态工具还是含服务端的多模块应用），Leader 按以下顺序推进：

1. **环境、分层资源池与精简上下文**：确保 `COCO_HOME` 已执行 `chmod 700` 且 `deliveryd` 运行中；统一使用 `deliveryctl --compact` 输出单行紧凑 JSON（执行 `project.brief` 时自动注入 `compact: true`），并用 `command.list` 的 `{"names_only":true}` 控制外层上下文体积。在 `resources.json` 中推荐配置 `maxConcurrent: 4` 与分层推理池（`t-oracle` 拆解任务路由 `ultra`，叶任务 `t-test`/`t-dev-*` 路由 `high`/`medium`）。需要 MCP 接入时按[共同规则](../common.md)的 3 步流程先由 operator 签发项目级 `leader` token。通过 `daemon.health`、`resources.bootstrap_local` 与 `doctor` 核实本机宿主与本地检查通过。
2. **Architect-First 拆解与 `oracle.apply_decomposition`**：按 `project.register` → `baseline.confirm` → `plan.commit` → `run.start` 推进。对具备清晰模块边界的项目，先以单任务 `t-oracle`（`role: "test"`, `kind: "analysis"`, `resource_policy.constraints.effort: "ultra"`）或离线只读 `coco-architect decompose` / `coco-architect validate` 冻结接口契约、领域不变量与 `coco-workpacks` 代码块：按真实解耦边界自适应拆出 **1 个独立 `verification` Test 任务 + 1～4 个两两路径不相交的 `change` Develop 任务**（轻量纯本地工具 1～2 个，计算引擎与 UI/接口分离 2～3 个，多子系统 3～4 个，避免过度拆分）。`t-oracle` 就绪后，执行单次原子 `oracle.apply_decomposition` 一次性冻结 `oracle-v1`（附 `intent_decisions` 与 `acceptance_checks`）、结单 `t-oracle` 为 `DONE` 并以 `READY` 态预绑定解锁全部并行任务；极简单模块项目亦可直接走 2-Worker（1 `t-test` + 1 `t-dev`）闭环与 `oracle.register`（若存在独立分析类 Oracle 任务，随后执行 `task.complete` 结单）。
3. **批量派发、波次终态等待与多 Develop 组合验证**：当 `>= 2` 项就绪任务可并行时，优先执行 `project.brief` 给出的 `BATCH_DISPATCH_TASKS`（`task.batch_dispatch`）单次并行拉起全波次（自动对齐共享 `base_commit` 与不冲突分支名，`codex_exec` 默认 `--disable multi_agent` 防套娃）。随后单次阻塞调用 `project.wait`（多任务在飞使用 `wait_for: "wave_terminal"`，单任务使用 `wait_for: "task_terminal"`，携带 `include_brief: true` 与实时 `after_cursor`），禁止外层轮询、sleep 或另起冗余外部 QA 子代理。全波次就绪后执行 `verification.local`（多路并行传 `develop_task_ids` 与 `expected_develop_commits`，单路传 `develop_task_id`；`test_runner: "auto"` 自动识别 `pytest` 与原生 `node_test`）。若某模块失败，仅对该模块执行 `task.retry` 透传 `retry_context` 并复验，不重做已绿模块。若项目包含 Web UI，执行单次 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --out "$TMPDIR/probe.png"` 验证双视口渲染、横向溢出、`audit_passed` 与零控制台错误。
4. **物化、本地候选冻结与同规格热修 `oracle.bind`**：全部有效本地任务达 `DONE`（`completed_local`）时，`project.brief` 返回 `project_summary.local_delivery_complete: true` 与覆盖全部提交的 `local_delivery_summary`。需独立运行产物时执行 `verification.materialize_local`；随后执行 `candidate.freeze_local`（零 GitHub ID 依赖）冻结不可变本地候选。同项目演进切勿重复 `plan.commit`，应走 `change.propose` → `decision.submit`（`kind: "change_plan"`）→ `change.apply`；同规格热修直接调用 `oracle.bind`（同时支持预执行态 `verification` Test 与 `change` Develop）复用既有冻结 Oracle。
5. **可视化复核与收尾**：启动 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核资源池与交付简报，结束后执行 `daemon.stop`（仅传 `{"scope_id":"authority"}`，勿附 `request_id`）。

```bash
# 关键编排检查点示例（全程 --compact 控制上下文）
deliveryctl --home "$COCO_HOME" --compact command.list --payload '{"names_only":true}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve parallel workpacks"}'
deliveryctl --home "$COCO_HOME" --compact task.batch_dispatch \
  --payload '{"scope_id":"demo","request_id":"batch-wave-1","config_groups":["local"]}'
deliveryctl --home "$COCO_HOME" --compact project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"wave_terminal","include_brief":true,"timeout_seconds":600}'
deliveryctl --home "$COCO_HOME" --compact verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-wave-1","test_task_id":"t-test","develop_task_ids":["t-dev-core","t-dev-ui"],"expected_develop_commits":{"t-dev-core":"<sha_core>","t-dev-ui":"<sha_ui>"}}'
# 若含 Web UI，单次多视口美学探针自检（无 UI 的纯 CLI/库跳过）：
coco-ui-probe --html /path/to/index.html --inline-assets --viewports 1440x900,390x844 --audit --out "$TMPDIR/probe.png"
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-cand-1","candidate_id":"cand-local-v1","notes":"Local verification passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```
