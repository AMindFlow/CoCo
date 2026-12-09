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

1. **安全路径、交付模式与多 Harness 配置**：确保 `COCO_HOME` 权限 `0700` 且 `deliveryd` 运行，macOS 勿将 `COCO_HOME` 置于 `~/Documents`/`~/Desktop`/`~/Downloads` 等 TCC 目录（改用 `/tmp/...`、`$HOME/.agent/delivery` 或经 `home.paths.update`/`coco-console` 授权额外可用路径）；全程 `deliveryctl --compact` 与 `command.list` `{"names_only":true}`。默认 `delivery_mode: "quality"`（可选 `design_profile`：`auto`/`tactile_glass`/`editorial_craft`/`neutral_utility`/`none` 及 `design_guidance`；快速验证设 `"prototype"`）。`resources.json` 配 `maxConcurrent: 4`，可组合 `codex_exec` 与一等 `agy_exec`（UI/复杂任务用 `xhigh`/`ultra`，自动适配 `ultra`↔`xhigh`、`max`↔`ultra`），经 `resources.bootstrap_local` 与 `doctor` 核实本机环境，严禁为常规预检派生多余子代理。
2. **波次 1（只读 `t-oracle`）与 `oracle.apply_decomposition`**：批处理执行 `project.register` → `baseline.confirm`（保留用户原始语言）→ `plan.commit` → `run.start`。只读 `t-oracle`（`owned_paths: []`）产出 `coco-workpacks` v1（含锁定 `ui_locale` 的 `design_brief`、`"behavior"`/`"craft"` `design_decisions`、`requirement_coverage` 与剪枝冗余的 `verification_plan`，拆出 1 个 `verification` Test + 1～4 个不相交 `change` Develop）。原生租约 `t-oracle` 可单步 `lease.release(..., analysis_content=...)` 入库归还槽位；随后原子 `oracle.apply_decomposition` 冻结 `oracle-v1`（修订传 `amendment_reason` 或原地 `task.retry`；**严禁将 Oracle 补充约束或任务级覆盖塞入目标仓根 `AGENTS.md`**）。2-Worker 简易项目可用 `oracle.register` + `task.complete`。
3. **波次 2（真正并行混合派发 / 异步唤醒 / 阻塞推进）**：三选一：① **混合并发首选 `wave.acquire`**（单次传 `caller_harness` 与 `execution_mode: "auto"` 同时后台启动 `agy_exec` `cli_sandbox` 并领出全部 GPT `native_lease` 槽位；**同回合**立即并发拉起全部原生 `spawn_agent` 并查一次 `subagent.status` 确认 `agy_exec` 产出 `live_progress`，原生完成后 `lease.release`，若异家族仍在跑接 `wave.start(..., auto_verify=true, callback=...)` 挂接并让出 turn，否则 `wave.collect_and_verify`）；② 全异步 `wave.start`（不阻塞 `daemon.stop`，Codex 回调支持 `session_id: "auto"`、`remote: "auto"` 及 `delivery_mode`：`auto`/`resume`/`queue`，Desktop 持锁先走 `codex queue` 再兜底 `fork`；`agy_exec` 走 `stream-json` 并在 `subagent.status`/`wave.status`/`resources.overview` 暴露脱敏 `live_progress`）；③ 阻塞 `wave.advance`（`auto_verify: true`，隔离验证只读透传工作区 `NODE_PATH`；Web UI 附静态 `html` 或托管真服务 `ui_probe.server`，支持 `wait_ms` `0..15000`、多视图 `ui_probe.views` 与 `strict_ergonomics: true`，严禁为静态探针降级服务架构）。UI Worker 用 `coco-ui-mock-preview` 冒烟自测，纯后端跳过前端提示与预览桥。**严禁**外层 `1s` 微等待轮询、反复读 `spool/*/stdout.log` 或在托管出图后重复手工运行 `coco-ui-probe`。失败按 `suspect_develop_task_ids` 仅重试疑似模块或 `independent_test`（可加 `escalate_effort: true`；失效工作树用 `fresh_workspace: true` 重建且保留 `oracle_ref`，同工作树 `agy_exec` 自动 `--resume` 续聊回退）；排障单步可用 `task.batch_dispatch`、`project.wait(wait_for="wave_terminal")`、`verification.local(develop_task_ids)` 与 `coco-ui-probe --audit`。
4. **双轴视觉复核、有界打磨与冻结**：含 `design_brief` 且有截图的通过验证须由 Leader 调用 `verification.screenshots` 真实看图并以 `review.record_visual` 登记双轴结论（`ergonomics_passed`/`aesthetics_passed`）；判 `NEEDS_POLISH` 时对已 `DONE`（`local`）UI 任务发起至多 1 轮 `task.retry(reopen_completed_local=true)` 原地打磨复验。结构追加走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。全员通过且视觉复核 `PASS` 后按需 `verification.materialize_local` 并 `candidate.freeze_local` 冻结候选。
5. **收尾**：可按需启动 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project <project_id>` 复核，最后执行 `daemon.stop`（仅传 `{"scope_id":"authority"}`）。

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
