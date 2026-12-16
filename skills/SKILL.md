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

归属或证据不明时先查记录再报告缺口。

## 单仓库本地首跑速查（2 波次自主推进，多技术栈通用）

- **安全路径、目标仓边界与波次 1 `t-oracle`**：macOS 勿将 `COCO_HOME` 放 `~/Documents`/`~/Desktop`/`~/Downloads`（用 `/tmp/...`、`$HOME/.agent/delivery` 或 `home.paths.update`/`coco-console` 授权）。`managit` 目标仓人工验收前新规格写 `docs/specs/spike/`、代码留特性分支勿合 `main`。`delivery_mode` 默认 `"quality"`（原型设 `"prototype"`），支持 `design_profile`（`auto`/`tactile_glass`/`editorial_craft`/`neutral_utility`/`none`）与 `design_guidance`（13 维 HCI 哲学库随包）。资源池配 `maxConcurrent: 4`，组合 `codex_exec`/`codex_app_server`、`agy_exec`、`dsh_headless`（自动适配 `ultra`↔`xhigh`、`max`↔`ultra`），可选 `visual_review` 独立审美槽位。`baseline.confirm` 保原语；波次 1 只读 `t-oracle`（`owned_paths:[]`）注入 `baseline_content`、`delivery_mode` 与设计目录，输出 `coco-workpacks` v1（含 `ui_locale`/可选 `view_archetypes` 的 `design_brief`、`"behavior"`/`"craft"` `design_decisions`、`requirement_coverage` 及剪枝 `verification_plan`，`coco-architect validate <path>` 校验）。原生 `t-oracle` 单步 `lease.release` 传 `analysis_content`，经 `oracle.apply_decomposition` 冻结 `oracle-v1`（修订传 `amendment_reason` 或 `task.retry`；**严禁将 Oracle 塞入目标仓根 `AGENTS.md`**）。
- **波次 2 真正并行混合派发、受管代派发与防滞后唤醒**：三选一：① **混合并发首选 `wave.acquire`**（`caller_harness` + `execution_mode: "auto"` 启 `agy_exec`/`dsh_headless` `cli_sandbox` 并领 GPT `native_lease`；**同回合**拉原生 `spawn_agent` 并查 `subagent.status` 看 `live_progress`，原生完后 `lease.release`；异家族在跑则 `wave.start(..., auto_verify=true, callback=...)` 接管让出 turn，支持 `task_ids`，否则 `wave.collect_and_verify`）；② 全异步 `wave.start`/`wave.status`（支持 `codex`/`agy`/`dsh` 回调、`notify_on`: `all`/`failed_only`/`none` 与过期抑制 `suppressed_stale`；交互 `agy`/`dsh` 在线用 `wave.start(..., notify_on: "none")` + `project.wait(wait_for: "wave_terminal", wave_job_id)`；Codex 优先 `session_id`/`remote: "auto"` + `delivery_mode`: `auto`/`steer`/`queue`/`resume`，支持 `turn/steer` 插队、持锁 `codex queue` 原位唤醒兜底 `fork`，优于 `file_signal`——其 `signal_path` 在 `COCO_HOME` 外；`agy_exec` 走 `stream-json` 与 `dsh_headless` 暴露 `live_progress`）；③ 阻塞 `wave.advance`（MCP `delivery_wave_advance`）。外部只读评审优先 `harness.dispatch`/`harness.status` 受管白名单代派发（勿手拼 CLI）。全程 `deliveryctl --compact`、`command.list` `{"names_only":true}`、用 `command.contract` 查 `response_shape`（顶层对象/数组 vs `result` 信封）及 `subagent.status`；CLI/通用 MCP 用 `scope_id`，专用 MCP 用 `project_id`。UI Worker 用 `coco-ui-mock-preview` 自测，纯后端跳前端桥；**严禁** `1s` 微轮询、反复读 `spool/*/stdout.log` 或重复跑 `coco-ui-probe`。单步用 `task.batch_dispatch` + `project.wait`（`wait_for: "wave_terminal"`，`include_brief: true`）。
- **组合验证、独立视觉复核、原地重试与冻结**：`verification.local` 自动识别 `pytest`（传 `python_executable`）与 `node_test`，隔于 `$COCO_HOME/tmp` 并透传 `NODE_PATH`（多路传 `develop_task_ids`；仅跑离线确定性测试，部署后在线冒烟须分目录隔离）。Web UI 优先托管 `ui_probe`（`html`/`ui_probe.server`、`wait_ms` `0..15000`、`ui_probe.views` 配 `click_text` 直检视图/弹窗与 `H4_HIDDEN_ATTR_OVERRIDDEN` 硬门禁、`--audit`、`strict_ergonomics: true`、`V1`～`V6` 与持久截图），免重复写手工浏览器 E2E 脚本。失败按 `suspect_develop_task_ids` 仅重试疑似模块或 `independent_test`（`task.retry` 支持 `effort`、`escalate_effort: true`、`fresh_workspace: true` 保 `oracle_ref`；同工作树 `agy_exec` 自动 `--resume` 续聊回退）。含 `design_brief` 截图配 `visual_review` 槽位时优先 `review.evaluate_visual` 异家只读独立审美复核（未配则 `verification.screenshots` + `review.record_visual` 登记 `ergonomics_passed`/`aesthetics_passed`），至多 1 轮 `task.retry(reopen_completed_local=true)`（含本地 `test`）打磨复验；挂回调无并发工作须让出 turn，验证通过经 `verification.materialize_local` → `candidate.freeze_local` 冻结后再外部部署，收尾 `daemon.stop`。单步 `oracle.register` 须从 `project.brief`/`task.get` 取最新 `task_revision` 再 `task.complete`；二期走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。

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
# 3. 异步唤醒（"remote":"auto" / "session_id":"auto"）、租约与单步原语（勿硬编码 expected_revision=1）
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
