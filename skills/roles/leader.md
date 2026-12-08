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

## 本地交付闭环（极简 2 波次自主推进，通用多技术栈，无 GitHub 写权限）

对本地单仓库交付（无论是 Python CLI/库、纯本地数据/金融 Web 应用、静态工具还是含服务端的多模块应用），Leader 按以下 2 波次主路径推进，并采用 2 段批处理保持外层上下文紧凑：

1. **环境、交付模式、分层资源池与外层上下文克制**：确保 `COCO_HOME` 已执行 `chmod 700` 且 `deliveryd` 运行中；统一使用 `deliveryctl --compact` 输出单行紧凑 JSON（执行 `project.brief` 时自动注入 `compact: true`），并用 `command.list` 的 `{"names_only":true}` 控制上下文体积。项目默认采用 `delivery_mode: "quality"`（追求高质感体验与主动设计）；若用户明确仅需快速验证原型，可在 `project.register` `policy.delivery_mode` 或 `baseline.confirm` 显式设为 `"prototype"`。在 `resources.json` 中推荐配置 `maxConcurrent: 4` 与分层推理池（`t-oracle` 拆解与重交互 UI 工作包路由 `ultra`/`high`，常规叶任务路由 `high`/`medium`）。需要 MCP 接入时按[共同规则](../common.md)的 3 步流程先由 operator 签发项目级 `leader` token（MCP 复合波次工具为 `delivery_wave_advance`）。通过 `daemon.health`、`resources.bootstrap_local` 与 `doctor` 核实本机宿主与本地检查通过。
2. **波次 1（零盲区只读 `t-oracle`）、井盖原则与 `oracle.apply_decomposition`**：按批处理段合并 `project.register` → `baseline.confirm` → `plan.commit` → `run.start`。对具备清晰模块边界的项目，先以只读 `t-oracle`（`role: "test"`, `kind: "analysis"`, `owned_paths: []`, `resource_policy.constraints.effort: "ultra"`）调用 `wave.advance(..., auto_verify=false)`（或离线 `coco-architect decompose --mode quality|prototype` / `coco-architect validate`）：Controller 自动将脱敏且有界的已确认 `baseline_content` 与 `delivery_mode` 注入提示词，强制 `--sandbox read-only` 防写脏主仓，并自动追加 `coco-workpacks` v1 契约（含 `intent_decisions`、`acceptance_checks` 及可选 `design_decisions`、`verification_plan`），在 `quality` 模式下引导结合世界知识与 HCI 人体工学准则提出高价值设计条目并剪枝冗余测试，首轮即按真实解耦边界自适应拆出 **1 个独立 `verification` Test + 1～4 个路径两两不相交的 `change` Develop**。`t-oracle` 就绪后执行一次原子 `oracle.apply_decomposition` 同时校验井盖原则（每条已采纳 `design_decisions` 必须被 `verification_plan` 覆盖）、冻结 `oracle-v1`、结单 `t-oracle` 为 `DONE` 并预绑定解锁全波次任务；极简单模块项目亦可直接走 2-Worker 闭环与 `oracle.register`（独立分析类 Oracle 任务随后用 `task.complete` 结单）。
3. **波次 2（单调用 `wave.advance`、LPT 调度、托管 `ui_probe.server` 与故障归因重试）**：主路径直接调用一次 `wave.advance`（`auto_verify: true`, `timeout_seconds: 900`；Web UI 项目按需附 `ui_probe`，支持静态 `html` 或托管真服务 `ui_probe.server` 二选一互斥及可选 `strict_ergonomics: true`，严禁为静态探针降级服务端 Web 架构；纯 CLI/库省略零开销），在 daemon 内自动按 LPT 关键路径优先完成批量派发（`task.batch_dispatch`）、全波次终态等待（`project.wait` `wait_for: "wave_terminal"`）与多 Develop 组合验证（`verification.local` `develop_task_ids` + `test_runner: "auto"` 自动识别 `pytest` / `node_test`），一次返回紧凑 `brief` 与阶段耗时 `timings`。波次推进期间**严禁**外层轮询/`sleep`、反复读取 `spool/*/stdout.log`、编写重复外部 QA 脚本或逐个 `git show` 审查已由门禁验证的模块（亦严禁另起冗余外部 QA 子代理）。如验证失败，直接读取回执与简报中的 `suspect_develop_task_ids`（及 `audit.ergonomics_warnings`），仅对疑似故障模块调用 `task.retry`（透传 `retry_context`，复杂缺陷可加 `escalate_effort: true` 自动按 `low → medium → high → xhigh → ultra` 升档）后再次 `wave.advance` 复验；需要单步排障时仍可独立调用 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal", include_brief=true)`、`verification.local` 或独立 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"`。
4. **本地完成态微调重开、候选冻结与同规格演进**：全部有效本地任务达 `DONE`（`completed_local`）时，`project.brief` 返回 `project_summary.local_delivery_complete: true` 与 `local_delivery_summary`。若人工或视觉复核发现已 `DONE`（`local`）的 `develop/change` 任务需小范围修整，直接调用 `task.retry(..., reopen_completed_local=true, reason=...)` 原地重开同工作区（保留 `oracle_ref` 与 `worktree_base_commit`）后再 `wave.advance` 复验，无需退场旧任务重绑 Oracle。仅在需要新增/变更任务结构时走 `change.propose` → `decision.submit`（`kind: "change_plan"`）→ `change.apply` → `oracle.bind`。确认无误后按需执行 `verification.materialize_local` 并执行 `candidate.freeze_local` 冻结不可变本地候选。
5. **可视化复核与收尾**：启动 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核资源池与交付简报，结束后执行 `daemon.stop`（仅传 `{"scope_id":"authority"}`，勿附 `request_id`）。

```bash
# 极简 2 波次主路径检查点（全程 --compact 控制外层上下文）
deliveryctl --home "$COCO_HOME" --compact command.list --payload '{"names_only":true}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-oracle-1","config_groups":["local"],"auto_verify":false,"timeout_seconds":900}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve parallel workpacks"}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-impl-1","config_groups":["local"],"auto_verify":true,"timeout_seconds":900,"ui_probe":{"html":"public/index.html","inline_assets":true,"viewports":["1440x900","390x844"],"audit":true}}'
# 若失败仅按 suspect_develop_task_ids 重试（可选 escalate_effort: true）；已 DONE(local) 微调传 reopen_completed_local: true：
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"retry-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Fix attributed defect","escalate_effort":true}'
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"reopen-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Post-review visual polish","reopen_completed_local":true}'
# 细粒度单步备选：task.batch_dispatch / project.wait(wait_for="wave_terminal") / verification.local(develop_task_ids) / coco-ui-probe --audit
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-cand-1","candidate_id":"cand-local-v1","notes":"Local verification passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```
