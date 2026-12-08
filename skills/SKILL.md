---
name: coco-delivery
description: 在 CoCo 中协调指定项目的交付，或执行 Controller 派发的 Leader、Test、Develop、Integrate 任务。用于绑定项目、推进 Oracle 与实现、恢复执行及交付候选版本。
---

# CoCo 交付

1. 从用户指令或 Controller 派发记录确认目标项目、角色与任务。Leader 重入先读[恢复与对账](procedures/recovery.md)；Worker 仅读派发绑定的 Task Brief 与冻结上下文。
2. 优先使用 Controller 输入包所含规则；否则读取[共同规则](common.md)及当前角色页，按路径范围读取目标仓规格与契约。
3. 会话恢复/失联读[恢复与对账](procedures/recovery.md)；候选验收与发布读[候选与发布](procedures/release.md)。

| 角色 | 读取条件 |
| --- | --- |
| [Leader](roles/leader.md) | 协调需求、任务、审阅、验收或交付 |
| [Test](roles/test.md) | 定义 Oracle，开发独立测试，执行验收或回归 |
| [Develop](roles/develop.md) | 实现、自测或修复产品行为 |
| [Integrate](roles/integrate.md) | 设计共享契约，建设流水线，集成或晋升 |

归属、能力或证据不明确时先查可核实记录，再按共同规则报告具体缺口。

## 单仓库本地首跑速查（2 波次自主推进，多技术栈通用）

适用于 Python CLI/库、纯本地 Web 应用、静态工具及含服务端多模块项目：

- **双交付模式、多 Harness 资源与波次 1 只读 `t-oracle`**：`delivery_mode` 默认 `"quality"`（快速原型可在 `project.register` `policy` 或 `baseline.confirm` 显式设 `"prototype"`），支持 `design_profile`（`auto`/`tactile_glass`/`editorial_craft`/`neutral_utility`/`none`）与自定义 `design_guidance`。资源池配 `maxConcurrent: 4`，支持 `codex_exec` 与一等 `agy_exec` 多 Harness 协作（如后端/测试路由 `codex_exec`，前端 UI 路由 `agy_exec` + `gemini-4-hydrogen`），叶任务按复杂度分层 `ultra`/`high`/`medium`。波次 1 派发只读 `t-oracle`（`role:"test"`, `kind:"analysis"`, `owned_paths:[]`）：自动注入脱敏 `baseline_content`、`delivery_mode`、`design_profile`/`design_guidance`，强制只读沙箱，输出 `coco-workpacks` v1（含 `design_brief`、`design_decisions` 按 `"behavior"`/`"craft"` 分层、`requirement_coverage` 及主动剪枝冗余/过度测试的 `verification_plan`，亦可用 `coco-architect` 离线校验）。原生租约 `t-oracle` 可在单步 `lease.release` 直接传 `analysis_content`（或 `object_ref`）入库并归还槽位；随后执行原子 `oracle.apply_decomposition` 冻结 `oracle-v1` 解锁全波次（修订传 `amendment_reason` 或原地 `task.retry` 未冻结 `OUTPUT_READY` `t-oracle`；**严禁将 Oracle 补充约束或任务级覆盖塞入目标仓根 `AGENTS.md`**）。
- **波次 2 推进、混合并发与分离式异步唤醒**：波次 2 支持三路径：① **混合多 Harness 首选 `wave.acquire`**（传 `caller_harness` 与 `execution_mode: "auto"`：同家族任务走 `native_lease` 直接派生原生子代理，异家族如 `agy_exec` 同步在 `deliveryd` 后台以 `cli_sandbox` 并发启动；原生子代理完成后逐批 `lease.release`，若异家族已结束直接 `wave.collect_and_verify`，若仍在运行可接 `wave.start(..., auto_verify=true, callback=...)` 自动挂接在途 `cli_sandbox` 尝试并让出 turn 零轮询）；② 全异步 `wave.start` / `wave.status`（分离式异步唤醒不阻塞 `daemon.stop`，Codex 支持 `session_id: "auto"`、`remote: "auto"`、可选 `model`/`reasoning_effort` 与活写锁自动 `fork` 兜底）；③ 阻塞 `wave.advance`（MCP `delivery_wave_advance`）。全程使用 `deliveryctl --compact`、`command.list` `{"names_only":true}` 与省参 `subagent.status`；CLI 与通用 MCP 用 `scope_id`（authority 用 `"authority"`），专用 MCP 工具（`delivery_wave_advance`、`delivery_project_brief`、`delivery_verification_screenshots`、`delivery_review_record_visual`）用顶层 `project_id`。UI Worker 开发期直接运行 `coco-ui-mock-preview` 经托管文件桥真浏览器自测，纯后端工作包自动跳过前端 UI 提示与预览桥；**严禁** `1s` 微等待轮询、反复读 `spool/*/stdout.log` 或在托管出图后重复手工运行 `coco-ui-probe`。单步拆分可用 `task.batch_dispatch` + `project.wait`（`wait_for: "wave_terminal"` / `"task_terminal"`，`include_brief: true`）。
- **组合验证、视觉复核、原地重试与冻结**：`verification.local` 默认 `test_runner: "auto"` 自动识别 `pytest`（`.venv` 独立隔离传 `python_executable`）与 `node_test`，临时目录隔离于 `$COCO_HOME/tmp` 并只读透传宿主 Playwright 浏览器缓存；多路合并传 `develop_task_ids`。Web UI 按需附 `ui_probe`（静态 `html` 或托管真服务 `ui_probe.server` 二选一，支持 `wait_ms` `0..15000`、`--audit`、`strict_ergonomics: true` 与 `V1`～`V6` 遥测并持久化截图）。失败按 `suspect_develop_task_ids` 仅对疑似模块或失败的 `independent_test` 原地 `task.retry`（可加 `escalate_effort: true`）。含 `design_brief` 且有截图的 UI 项目须经 `verification.screenshots` 真实看图并以 `review.record_visual` 登记双轴结论（`ergonomics_passed`/`aesthetics_passed`），必要时至多 1 轮 `task.retry(reopen_completed_local=true)` 打磨复验；通过后 `verification.materialize_local` → `candidate.freeze_local` → `daemon.stop`。单步 `oracle.register` 须从 `project.brief`/`task.get` 读取最新 `task_revision` 后再 `task.complete`；二期结构追加走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。

```bash
# 1. 初始化（0700）、分层资源池（多 Harness 可并列添加 agy_exec 条目）、起服与波次 1
export COCO_HOME="$HOME/.agent/delivery"
mkdir -p "$COCO_HOME" && chmod 700 "$COCO_HOME"
cat > "$COCO_HOME/resources.json" <<'EOF'
{
  "schemaVersion": 1,
  "groups": {
    "local": {
      "maxConcurrent": 4,
      "pool": {
        "test": [
          {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"},
          {"model": "gpt-6.2-sol", "effort": "ultra", "harness": "codex_exec"},
          {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}
        ],
        "develop": [
          {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"},
          {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}
        ]
      }
    }
  }
}
EOF
deliveryd --home "$COCO_HOME" --resources "$COCO_HOME/resources.json"
deliveryctl --home "$COCO_HOME" --compact command.list --payload '{"names_only":true}'
deliveryctl --home "$COCO_HOME" --compact resources.bootstrap_local --payload '{"scope_id":"authority","request_id":"boot-1"}'
deliveryctl --home "$COCO_HOME" --compact project.register \
  --payload '{"scope_id":"demo","request_id":"reg-1","expected_absent":true,"repository_id":"local-demo","name":"Local Demo","target_branch":"main","workspace":"/path/to/repo"}'
deliveryctl --home "$COCO_HOME" --compact baseline.confirm \
  --payload '{"scope_id":"demo","request_id":"base-1","expected_revision":0,"baseline":{"requirements":["R1"]},"raw_message":"Approve baseline","actor_id":"owner"}'
deliveryctl --home "$COCO_HOME" --compact plan.commit \
  --payload '{"scope_id":"demo","request_id":"plan-1","expected_revision":0,"baseline_ref":"<baseline_ref>","tasks":[{"task_id":"t-oracle","role":"test","kind":"analysis","goal":"Freeze contracts and coco-workpacks","owned_paths":[],"dependencies":[],"deliver_to":"local","resource_policy":{"constraints":{"effort":"ultra"}}}]}'
deliveryctl --home "$COCO_HOME" --compact run.start --payload '{"scope_id":"demo","request_id":"start-1","expected_revision":0}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-oracle-1","config_groups":["local"],"auto_verify":false,"timeout_seconds":900}'
```

```bash
# 2. 原子拆解 -> 波次 2（派发+等待+验证+可选 ui_probe）-> 视觉复核 -> 冻结 -> 停服
deliveryctl --home "$COCO_HOME" --compact object.put \
  --payload '{"scope_id":"demo","request_id":"obj-review-1","content":"Leader reviewed workpacks."}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve workpacks"}'
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-impl-1","config_groups":["local"],"auto_verify":true,"timeout_seconds":900,"ui_probe":{"html":"public/index.html","inline_assets":true,"viewports":["1440x900","390x844"],"wait_ms":300,"audit":true}}'
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"retry-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Fix defect","escalate_effort":true}'
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"reopen-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Visual polish","reopen_completed_local":true}'
deliveryctl --home "$COCO_HOME" --compact verification.screenshots --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact review.record_visual \
  --payload '{"scope_id":"demo","request_id":"vis-1","verification_id":"<verification_id>","verdict":"PASS","ergonomics_passed":true,"aesthetics_passed":true,"summary":"Verified screenshots against design_brief"}'
deliveryctl --home "$COCO_HOME" --compact verification.materialize_local --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-1","candidate_id":"cand-local-v1","notes":"All checks passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```

```bash
# 3. 异步唤醒（Codex 回调支持 "remote":"auto" 与 "session_id":"auto"，agy 传 "session_id":"auto"）、租约信号量（含单步 analysis_content）与单步原语（勿硬编码 expected_revision=1）
deliveryctl --home "$COCO_HOME" --compact wave.start \
  --payload '{"scope_id":"demo","request_id":"wave-async-1","config_groups":["local"],"auto_verify":true,"callback":{"harness":"agy","session_id":"auto"}}'
deliveryctl --home "$COCO_HOME" --compact wave.status --payload '{"scope_id":"demo","wave_job_id":"<wave_job_id>"}'
deliveryctl --home "$COCO_HOME" --compact wave.acquire \
  --payload '{"scope_id":"demo","request_id":"acq-1","config_groups":["local"],"execution_mode":"auto","caller_harness":"agy"}'
deliveryctl --home "$COCO_HOME" --compact lease.release \
  --payload '{"scope_id":"demo","request_id":"rel-oracle-1","releases":[{"attempt_id":"<oracle_attempt_id>","outcome":"SUCCEEDED","analysis_content":"# Frozen workpacks..."}]}'
deliveryctl --home "$COCO_HOME" --compact lease.renew \
  --payload '{"scope_id":"demo","request_id":"ren-1","attempt_id":"<attempt_id>","lease_ttl_seconds":1800}'
deliveryctl --home "$COCO_HOME" --compact wave.collect_and_verify --payload '{"scope_id":"demo","request_id":"cv-1"}'
coco-ui-mock-preview --entry public/index.html --mock-routes mock-routes.json --viewports 1440x900,390x844 --audit --strict-ergonomics
deliveryctl --home "$COCO_HOME" --compact task.batch_dispatch \
  --payload '{"scope_id":"demo","request_id":"batch-1","config_groups":["local"]}'
deliveryctl --home "$COCO_HOME" --compact project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"wave_terminal","include_brief":true,"timeout_seconds":600}'
deliveryctl --home "$COCO_HOME" --compact verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_ids":["t-dev-core","t-dev-ui"],"expected_develop_commits":{"t-dev-core":"<sha_core>","t-dev-ui":"<sha_ui>"}}'
coco-ui-probe --html /path/to/index.html --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"
deliveryctl --home "$COCO_HOME" --compact oracle.register \
  --payload '{"scope_id":"demo","request_id":"reg-o-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<attempt_id>","oracle_id":"oracle-v1","content_ref":"<content_ref>","review_ref":"<review_ref>","target_task_ids":["t-dev"]}'
deliveryctl --home "$COCO_HOME" --compact task.complete \
  --payload '{"scope_id":"demo","request_id":"comp-o-1","task_id":"t-oracle","expected_revision":<revision>,"review_ref":"<review_ref>"}'
deliveryctl --home "$COCO_HOME" --compact change.propose \
  --payload '{"scope_id":"demo","request_id":"prop-2","change_id":"chg-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"actor_id":"owner","raw_message":"Follow-up","new_tasks":[{"task_id":"t-dev-hotfix","role":"develop","kind":"change","goal":"Scoped hotfix","owned_paths":["src/hotfix"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" --compact decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-2","decision_id":"chg-2","kind":"change_plan","expected_revision":<baseline_revision>,"change_id":"chg-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-hotfix"],"actor_id":"owner","raw_message":"Approve follow-up"}'
deliveryctl --home "$COCO_HOME" --compact change.apply \
  --payload '{"scope_id":"demo","request_id":"apply-2","change_id":"chg-2","expected_revision":1,"decision_ref":"chg-2"}'
deliveryctl --home "$COCO_HOME" --compact oracle.bind \
  --payload '{"scope_id":"demo","request_id":"bind-2","oracle_id":"oracle-v1","expected_revision":<oracle_revision>,"target_task_ids":["t-dev-hotfix"]}'
deliveryctl --home "$COCO_HOME" --compact task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-2","task_id":"t-dev-hotfix","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev-hotfix","base_commit":"<base_sha>"}}'
```
