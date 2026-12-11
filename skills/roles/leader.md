---
summary: 指导 Leader 将需求转成可执行计划，持续推进到候选验收、正式发布或明确的等待状态。
read_when:
  - 承担 CoCo 项目 Leader 或恢复 Leader 会话
  - 处理范围变化、跨角色争议或交付汇报
---

# Leader

## 计划与派发

- 登记需求来源、范围、非目标与可观察验收条件；复用已确认决定，仅澄清实质取舍。
- 与 Integrate 固定共享契约与工作区边界，安排 Test 先冻结 Oracle 并记录审阅决定；按资源候选与约束路由分层推理并处理缺证或冲突。

## 推进与等待

1. 分派后持续处理就绪任务、结果、CI、Review、集成与交付；仅在等待时使用原生 wait、异步回调或有界状态读取。
2. 同会话用户提问时维持基线，实质变更记录新输入与 revision；暂停/取消优先提交控制状态。
3. 仅当授权范围内无可推进工作且已保存接续信息（project/run/task/attempt、revision、cursor、等待原因与下一步）时让出 turn。

## 审阅与交付

PR 的 CI 通过后请求对应 head 的独立 Review，未解决的有效 P0/P1 或任何违反当前交付约束的发现阻断集成。候选就绪后按[候选与发布](../procedures/release.md)核对产物并交付验收指引；产品行为缺陷先交 Test 固化复现再交 Develop 修复。

## 本地交付闭环（2 波次自主推进，多技术栈通用）

1. **安全路径、治理边界与配置**：确保 `COCO_HOME` 权限 `0700` 且 `deliveryd` 运行，macOS 勿置于 `~/Documents`/`~/Desktop`/`~/Downloads` 等 TCC 目录（改用 `/tmp/...`、`$HOME/.agent/delivery` 或经 `home.paths.update`/`coco-console` 授权）。在 `managit` 治理目标仓中，人工验收前新规格写 `docs/specs/spike/`、代码留特性分支不提前合 `main`。全程 `deliveryctl --compact`、`command.list` `{"names_only":true}`，不确定响应形态时用 `command.contract` 查 `response_shape`（区分顶层对象/数组与 `result` 信封）。默认 `delivery_mode: "quality"`（可选 `design_profile`/`design_guidance`；快速验证设 `"prototype"`）；`resources.json` 配 `maxConcurrent: 4` 组合 `codex_exec` 与 `agy_exec`（自动适配 `ultra`↔`xhigh`、`max`↔`ultra`），经 `resources.bootstrap_local`/`doctor` 核实，严禁为预检派生多余子代理。
2. **波次 1（只读 `t-oracle`）与拆解**：批处理 `project.register` → `baseline.confirm`（保留用户原语）→ `plan.commit` → `run.start`。只读 `t-oracle`（`owned_paths: []`）输出 `coco-workpacks` v1（含锁定 `ui_locale`/可选 `view_archetypes` 的 `design_brief`、`"behavior"`/`"craft"` `design_decisions`、`requirement_coverage` 与剪枝 `verification_plan`，1 个 `verification` Test + 1～4 个不相交 `change` Develop）。原生 `t-oracle` 单步 `lease.release(..., analysis_content=...)` 归还槽位，经 `oracle.apply_decomposition` 冻结 `oracle-v1`（若走分步 `oracle.register` 须以 `task.complete` 闭环；修订传 `amendment_reason` 或原地 `task.retry`；**严禁将 Oracle 约束塞入目标仓根 `AGENTS.md`**）。
3. **波次 2（混合并行 / 异步唤醒 / 阻塞）**：三选一：① **混合并发首选 `wave.acquire`**（单次 `caller_harness` + `execution_mode: "auto"` 后台启 `agy_exec` `cli_sandbox` 并领全量 GPT `native_lease`；**同回合**并发拉起原生 `spawn_agent` 并查 `subagent.status` 确认 `agy_exec` 产出 `live_progress`，原生完后 `lease.release`，异家族仍在跑接 `wave.start(..., auto_verify=true, callback=...)` 接管并立刻让出 turn，支持 `task_ids` 接管在飞 `cli_sandbox` 并跳已终态，否则 `wave.collect_and_verify`）；② 全异步 `wave.start`（Codex Desktop 等 `agy_exec` 优先 Codex 回调：`session_id`/`remote: "auto"`、`delivery_mode`：`auto`/`resume`/`queue`，持锁先 `codex queue` 原位唤醒再兜底 `fork`，优于 `file_signal`——若用其 `signal_path` 须在 `COCO_HOME` 外；`agy_exec` 走 `stream-json` 暴露 `live_progress`；**挂回调无并发任务即让出 turn，勿留同回合轮询**）；③ 阻塞 `wave.advance`（`auto_verify: true`，透传 `NODE_PATH`；Web UI 优先托管 `ui_probe` 的 `html`/`ui_probe.server`、`wait_ms` `0..15000`、`ui_probe.views` 配 `click_text` 直检关键视图/弹窗与 `H4_HIDDEN_ATTR_OVERRIDDEN` 等硬门禁、`strict_ergonomics: true`，免重复写手工浏览器 E2E 脚本）。UI Worker 用 `coco-ui-mock-preview` 自测，纯后端跳预览桥。**严禁** `1s` 微等待轮询、反复读 `spool/*/stdout.log` 或托管出图后手工重复跑 `coco-ui-probe`。失败按 `suspect_develop_task_ids` 仅重试疑似模块或 `independent_test`（`task.retry` 支持显式 `effort` 升降档、`escalate_effort: true`、`fresh_workspace: true` 重建工作树保 `oracle_ref`，同工作树 `agy_exec` 自动 `--resume` 增量续聊回退）；单步排障用 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal")`、`verification.local(develop_task_ids)` 与 `coco-ui-probe --audit`。
4. **视觉复核、有界打磨与冻结**：含 `design_brief` 截图须经 `verification.screenshots` 看图并以 `review.record_visual` 登记 `ergonomics_passed`/`aesthetics_passed`；判 `NEEDS_POLISH` 对已 `DONE`（`local`）UI 任务发起至多 1 轮 `task.retry(reopen_completed_local=true)`（亦支持本地 `test` 任务）打磨复验。结构追加走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。**先完成全部开发验证并 `verification.materialize_local` + `candidate.freeze_local` 冻结候选，再执行外部部署/发布**，为异步唤醒与人类插话留出回合空隙。
5. **收尾**：按需启 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核，最后 `daemon.stop`（`{"scope_id":"authority"}`）。

```bash
# 2 波次主路径与异步/租约关键命令（全程 --compact）
deliveryctl --home "$COCO_HOME" --compact command.list --payload '{"names_only":true}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-oracle-1","config_groups":["local"],"auto_verify":false,"timeout_seconds":900}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve workpacks"}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-impl-1","config_groups":["local"],"auto_verify":true,"timeout_seconds":900,"ui_probe":{"html":"public/index.html","inline_assets":true,"viewports":["1440x900","390x844"],"wait_ms":300,"audit":true}}'
deliveryctl --home "$COCO_HOME" --compact verification.screenshots --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact review.record_visual \
  --payload '{"scope_id":"demo","request_id":"vis-1","verification_id":"<verification_id>","verdict":"PASS","ergonomics_passed":true,"aesthetics_passed":true,"summary":"Verified screenshots"}'
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-1","candidate_id":"cand-local-v1","notes":"Local verification passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```
