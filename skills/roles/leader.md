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

1. **环境、交付模式、可配置设计哲学与外层低重入克制**：确保 `COCO_HOME` 已执行 `chmod 700` 且 `deliveryd` 运行中；统一使用 `deliveryctl --compact` 输出单行紧凑 JSON（执行 `project.brief` 时自动注入 `compact: true`），并用 `command.list` 的 `{"names_only":true}` 控制上下文体积。项目默认采用 `delivery_mode: "quality"`（以去偏置参考样例与可配置设计哲学驱动高质感体验与主动设计），并可在 `project.register` `policy` 或 `baseline.confirm` 配置 `design_profile`（`auto` / `tactile_glass` / `editorial_craft` / `neutral_utility` / `none`）与自定义 `design_guidance`；若用户明确仅需快速验证原型，显式设为 `delivery_mode: "prototype"`。在 `resources.json` 中推荐配置 `maxConcurrent: 4` 与分层推理池（`t-oracle` 拆解与重交互 UI 工作包路由 `ultra`/`high`，常规叶任务路由 `high`/`medium`）。需要 MCP 接入时按[共同规则](../common.md)的 3 步流程先由 operator 签发项目级 `leader` token（MCP 复合波次工具为 `delivery_wave_advance`，截图与视觉复核工具为 `delivery_verification_screenshots` / `delivery_review_record_visual`）。通过 `daemon.health`、`resources.bootstrap_local` 与 `doctor` 核实本机宿主与本地检查通过，**严禁**为常规预检额外派生多余外层子代理。
2. **波次 1（零盲区只读 `t-oracle`）、需求覆盖追溯与可审计 `oracle.apply_decomposition`**：按批处理段合并 `project.register` → `baseline.confirm` → `plan.commit` → `run.start`。对具备清晰模块边界的项目，先以只读 `t-oracle`（`role: "test"`, `kind: "analysis"`, `owned_paths: []`, `resource_policy.constraints.effort: "ultra"`）调用 `wave.advance(..., auto_verify=false)`（或离线 `coco-architect decompose --mode quality|prototype` / `coco-architect validate`）：Controller 自动将脱敏且有界的已确认 `baseline_content`、`delivery_mode` 与 `design_profile`/`design_guidance` 注入提示词，强制 `--sandbox read-only` 防写脏主仓，并自动追加 `coco-workpacks` v1 契约（含 `intent_decisions`、`acceptance_checks` 及可选 `design_brief`、`design_decisions`、`verification_plan` 与 `requirement_coverage`），在 `quality` 模式下注入去偏置设计参考目录与对应哲学配置，引导先选定契合的 `layout_archetype` 与 2–3 个命名参考样例产出 `design_brief`，通过 `requirement_coverage` 将每条显性基线需求映射到可发现入口、`behavior_ids` 与 `verification_ids`，并将 `design_decisions` 清晰区分为 `"behavior"` 与 `"craft"`（不把易错布局微排布锁为刚性行为契约），同时剪枝冗余测试，首轮即按真实解耦边界自适应拆出 **1 个独立 `verification` Test + 1～4 个路径两两不相交的 `change` Develop**。`t-oracle` 就绪后执行一次原子 `oracle.apply_decomposition` 校验行为/工艺井盖原则（每条 `"behavior"` 决策必由 `verification_plan` 覆盖，`"craft"` 决策由 `verification_plan` 或 `design_brief` + 视觉复核门禁覆盖）、冻结 `oracle-v1`、结单 `t-oracle` 为 `DONE` 并预绑定解锁全波次任务。若需修订已产出的 `workpacks`，必须传入非空 `amendment_reason` 进行可审计修订（保留 `author_content_ref` 并记 `oracle.amended`）或直接对未冻结 `OUTPUT_READY` `t-oracle` 执行 `task.retry`；**严禁将 Oracle 补充约束、修订规则或任务级覆盖塞入目标仓根 `AGENTS.md`**。极简单模块项目亦可直接走 2-Worker 闭环与 `oracle.register`（独立分析类 Oracle 任务随后用 `task.complete` 结单）。
3. **波次 2（`wave.advance` / 异步 `wave.start` 回调唤醒 / 部分配额信号量 `wave.acquire` + `lease.release` 与低重入纪律）**：主路径可按宿主能力选择：① 单次阻塞 `wave.advance`（`auto_verify: true`, `timeout_seconds: 900`；Web UI 项目按需附 `ui_probe`，支持静态 `html` 或托管真服务 `ui_probe.server` 二选一互斥及可选 `strict_ergonomics: true`，严禁为静态探针降级服务端 Web 架构；纯 CLI/库省略零开销），按 LPT 关键路径优先完成 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal")` 与多 Develop `verification.local`（`develop_task_ids` + `test_runner: "auto"` 自动识别 `pytest`/`node_test`），一次返回紧凑 `brief`、`timings` 并持久化双视口 PNG；② 长波次优先调用非阻塞异步 `wave.start`（配 `callback` 支持可扩展 `codex`/`agy`/`file_signal` 唤醒与 `session_id: "auto"`，立即返回 `wave_job_id`，安全让出 turn 待终态自动唤醒并用只读 `wave.status` 查态）；③ 宿主原生混合派发时使用部分配额信号量 `wave.acquire`（申请任务多于剩余槽位时按 LPT 部分授额并列出 `deferred`；同家族走 `native_lease` 隔离 worktree 与 `0600` 零历史 prompt，异家族走 `cli_sandbox` 共享配额池）、单个/分批提前归还 `lease.release`（含单个失败任务提前释放额度立即重试或补派）、`lease.renew` 与 `wave.collect_and_verify`。同时鼓励 UI Worker 开发阶段用 `coco-ui-mock-preview` 经托管预览桥自测真实渲染画面与 Mock 数据。波次推进期间**严禁**外层 `1s` 微等待轮询或 `sleep` 查态、严禁反复读取 `spool/*/stdout.log`、严禁在 `wave.advance` 已托管出图后重复手工运行 `coco-ui-probe`、严禁编写重复外部 QA 脚本、派生冗余外部 QA 子代理或逐个 `git show` 审查已过门禁的模块。`subagent.status` 仅传 `task_id` 即可解析当前尝试；验证失败时按 `suspect_develop_task_ids` 仅对疑似故障模块或失败的独立 `independent_test` 直接原地 `task.retry`（自动注入 `retry_context.ui_probe_feedback`，复杂缺陷可加 `escalate_effort: true` 自动按 `low → medium → high → xhigh → ultra` 升档）后复验；仅在需要单步排障且尚未托管出图时调用 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal", include_brief=true)`、`verification.local` 或独立 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"`。
4. **强制 Leader 真实看图双轴复核、有界视觉打磨重开与候选冻结**：全部有效本地任务达 `DONE`（`completed_local`）时，`project.brief` 返回 `project_summary.local_delivery_complete: true` 与 `local_delivery_summary`。若冻结 Oracle 含 `design_brief` 且通过验证包含持久化 `ui_probe` 截图，Leader **必须**调用 `verification.screenshots` 获取真实桌面/移动端 PNG 路径并亲自看图审视（对照 `design_brief`、`design_profile`、`requirement_coverage`、空间平衡、折线与 `visual_telemetry`），随后调用 `review.record_visual` 登记绑定当前 `verification_id` 的双轴结论（`ergonomics_passed` 与 `aesthetics_passed`，任一为 `false` 不可提交 `PASS`）：若发现视觉或美学瑕疵，登记 `verdict: "NEEDS_POLISH"` 与具体 `findings`，并对已 `DONE`（`local`）的 UI 任务发起**至多 1 轮有界** `task.retry(..., reopen_completed_local=true, reason=...)` 原地重开同工作区（已有 `NEEDS_POLISH` 复核时省参也可平滑受理；自动在 `retry_context.ui_probe_feedback` 注入旧截图与评审意见），经 `wave.advance` / `wave.start` 复验后对最新通过验证再次看图并登记 `review.record_visual(verdict="PASS", ergonomics_passed=true, aesthetics_passed=true)`。无 `design_brief` 或需常规微调时同样支持 `reopen_completed_local=true` 原地复验，仅在需要新增/变更任务结构时走 `change.propose` → `decision.submit`（`kind: "change_plan"`）→ `change.apply` → `oracle.bind`。确认无误且最新视觉复核 `PASS` 后按需执行 `verification.materialize_local`（省略 `output_dir` 默认安全导出至 `$COCO_HOME/deliveries/...`）并执行 `candidate.freeze_local` 冻结不可变本地候选。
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
# 含 design_brief 的 UI 项目：先读持久化截图并完成 Leader 视觉复核（如需打磨再发起至多 1 轮 reopen_completed_local）：
deliveryctl --home "$COCO_HOME" --compact verification.screenshots --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact review.record_visual \
  --payload '{"scope_id":"demo","request_id":"vis-1","verification_id":"<verification_id>","verdict":"PASS","ergonomics_passed":true,"aesthetics_passed":true,"summary":"Verified desktop and mobile screenshots"}'
# 异步波次唤醒与部分配额信号量备选：wave.start / wave.status / wave.acquire / lease.release / lease.renew / wave.collect_and_verify
# 细粒度单步备选：task.batch_dispatch / project.wait(wait_for="wave_terminal") / verification.local(develop_task_ids) / coco-ui-probe --audit / coco-ui-mock-preview
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-cand-1","candidate_id":"cand-local-v1","notes":"Local verification passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```
