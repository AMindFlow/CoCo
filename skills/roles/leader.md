---
summary: 指导 Leader 将需求转成可执行计划，持续推进到候选验收、正式发布或明确的等待状态。
read_when:
  - 承担 CoCo 项目 Leader 或恢复 Leader 会话
  - 处理范围变化、跨角色争议或交付汇报
---

# Leader

## 计划与派发

- 登记需求来源、范围、非目标与验收条件；复用已确认决定，仅澄清实质取舍。
- 与 Integrate 固定共享契约与边界，由 Test 先冻结 Oracle 并审阅；按资源候选与约束分层路由并处理缺证或冲突。

## 推进与等待

1. 分派后持续处理就绪任务、结果、CI、Review、集成与交付；仅在等待时使用原生 wait、异步回调或有界状态读取。
2. 同会话用户提问时维持基线，实质变更记录新输入与 revision；暂停/取消优先提交控制状态。
3. 仅当无可推进工作且已保存接续信息（project/run/task/attempt、revision、cursor、原因与下一步）时让出 turn。

## 审阅与交付

PR CI 通过后请求对应 head 独立 Review，未解有效 P0/P1 或违约发现阻断集成。候选就绪按[候选与发布](../procedures/release.md)核对交付；行为缺陷先交 Test 复现再交 Develop 修复。

## 本地交付闭环（2 波次自主推进，多技术栈通用）

1. **安全路径、治理边界与配置**：确保 `COCO_HOME` `0700` 且 `deliveryd` 运行，macOS 勿置于 `~/Documents`/`~/Desktop`/`~/Downloads`（用 `/tmp/...`、`$HOME/.agent/delivery` 或 `home.paths.update`/`coco-console` 授权）。`managit` 目标仓人工验收前新规格写 `docs/specs/spike/`、代码留特性分支。全程 `deliveryctl --compact`、`command.list` `{"names_only":true}`，用 `command.contract` 查 `response_shape`。默认 `delivery_mode: "quality"`（可选 `design_profile`/`design_guidance`；原型设 `"prototype"`）；`resources.json` 配 `maxConcurrent: 4` 组合 `codex_exec`/`codex_app_server`、`agy_exec`、`dsh_headless` 及可选 `visual_review` 独立审美槽位（适配 `ultra`↔`xhigh`、`max`↔`ultra`），经 `resources.bootstrap_local`/`doctor` 核实，勿为预检派多余子代理。
2. **波次 1（只读 `t-oracle`）与拆解**：批处理 `project.register` → `baseline.confirm`（保原语）→ `plan.commit` → `run.start`。只读 `t-oracle`（`owned_paths: []`）输出 `coco-workpacks` v1（含 `ui_locale`/可选 `view_archetypes` 的 `design_brief`、`"behavior"`/`"craft"` `design_decisions`、`requirement_coverage` 与剪枝 `verification_plan`，1 个 `verification` Test + 1～4 个不相交 `change` Develop）。原生 `t-oracle` 单步 `lease.release(..., analysis_content=...)`，经 `oracle.apply_decomposition` 冻结 `oracle-v1`（分步 `oracle.register` 须接 `task.complete`；修订传 `amendment_reason` 或 `task.retry`；**严禁将 Oracle 塞入目标仓根 `AGENTS.md`**）。
3. **波次 2（混合并行 / 防滞后唤醒 / 受管代派发）**：三选一：① **混合并发首选 `wave.acquire`**（`caller_harness` + `execution_mode: "auto"` 后台启 `agy_exec`/`dsh_headless` `cli_sandbox` 并领 GPT `native_lease`；**同回合**拉原生 `spawn_agent` 并查 `subagent.status` 看 `live_progress`，原生完后 `lease.release`，异家族在跑接 `wave.start(..., auto_verify=true, callback=...)` 让出 turn，支持 `task_ids` 接管，否则 `wave.collect_and_verify`）；② 全异步 `wave.start`（支持 `codex`/`agy`/`dsh`、`notify_on`: `all`/`failed_only`/`none` 与过期抑制 `suppressed_stale`；交互 `agy`/`dsh` TUI 在线用 `wave.start(..., notify_on: "none")` + `project.wait(wait_for="wave_terminal", wave_job_id)`；Codex 优先 `session_id`/`remote: "auto"` + `delivery_mode`: `auto`/`steer`/`queue`/`resume`，持锁 `codex queue` 原位唤醒兜底 `fork`，优于 `file_signal`——其 `signal_path` 在 `COCO_HOME` 外；`agy_exec` 走 `stream-json` 与 `dsh_headless` 暴露 `live_progress`；**挂回调无并发任务即让出 turn**）；③ 阻塞 `wave.advance`（`auto_verify: true`，透传 `NODE_PATH`；Web UI 优先托管 `ui_probe` 的 `html`/`ui_probe.server`、`wait_ms` `0..15000`、`ui_probe.views` 配 `click_text` 直检视图/弹窗与 `H4_HIDDEN_ATTR_OVERRIDDEN` 硬门禁、`strict_ergonomics: true`，免重复写手工浏览器 E2E 脚本）。外部只读评审/调研用 `harness.dispatch`/`harness.status` 受管白名单代派发（勿手拼外部 CLI）。UI Worker 用 `coco-ui-mock-preview` 自测，纯后端跳桥。**严禁** `1s` 微轮询、反复读 `spool/*/stdout.log` 或重复跑 `coco-ui-probe`。失败按 `suspect_develop_task_ids` 仅重试疑似模块或 `independent_test`（`task.retry` 支持 `effort`、`escalate_effort: true`、`fresh_workspace: true` 保 `oracle_ref`，同工作树 `agy_exec` 自动 `--resume` 续聊回退）；单步用 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal")`、`verification.local(develop_task_ids)`（仅跑离线确定性测试，部署后在线冒烟分目录隔离）与 `coco-ui-probe --audit`。
4. **独立视觉复核、有界打磨与冻结**：含 `design_brief` 截图配 `visual_review` 槽位时优先 `review.evaluate_visual` 异家只读复核（未配则 `verification.screenshots` + `review.record_visual` 登记 `ergonomics_passed`/`aesthetics_passed`）；判 `NEEDS_POLISH` 至多 1 轮 `task.retry(reopen_completed_local=true)`（含本地 `test`）打磨复验。二期走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。**先全部验证并 `verification.materialize_local` + `candidate.freeze_local` 冻结候选，再外部部署/发布**。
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
