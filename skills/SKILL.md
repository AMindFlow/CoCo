---
name: coco-delivery
description: 在 CoCo 中协调指定项目的交付，或执行 Controller 派发的 Leader、Test、Develop、Integrate 任务。用于绑定项目、推进 Oracle 与实现、恢复执行及交付候选版本。
---

# CoCo 交付

1. 从用户指令或 Controller 派发记录确定目标项目，确认实际连接身份与项目、角色和任务一致。Leader 重新进入已有项目时，先按[恢复与对账](procedures/recovery.md)读取摘要；其他协调任务通过受支持的 MCP 或 CLI 读取所需项目状态。Worker 读取派发绑定的 Task Brief 和冻结任务上下文。
2. 使用 Controller 输入包所含的共同规则和当前角色页。没有规则输入包时，读取[共同规则](common.md)和当前角色页。按 Task Brief 的路径范围读取目标项目的规则、规格和契约。
3. 遇到会话重入、执行失联或恢复任务时读[恢复与对账](procedures/recovery.md)。准备候选交付、人工验收或正式发布时读[候选与发布](procedures/release.md)。

| 角色 | 读取条件 |
| --- | --- |
| [Leader](roles/leader.md) | 协调需求、任务、审阅、验收或交付 |
| [Test](roles/test.md) | 定义 Oracle，开发独立测试，执行验收或回归 |
| [Develop](roles/develop.md) | 实现、自测或修复产品行为 |
| [Integrate](roles/integrate.md) | 设计共享契约，建设流水线，集成或晋升 |

项目归属、角色绑定、工具能力或必要证据不明确时，先读取可核实的记录，再按共同规则报告具体缺口。

## 单仓库本地首跑速查（极简 2 波次自主推进，通用多技术栈，无需 GitHub 写权限）

本流程不绑定特定技术栈或业务领域，同样适用于 Python CLI/库、纯本地数据/金融计算 Web 应用、静态工具与含后端的多模块项目：

- **2 波次极简主路径、双交付模式与可配置设计哲学 Oracle**：支持双交付模式 `delivery_mode`（默认 `"quality"`，以去偏置的跨体系参考样例与可配置设计哲学驱动高质感设计与体验；快速原型可在 `project.register` `policy.delivery_mode` 或 `baseline.confirm` 显式设为 `"prototype"`）与可选 `design_profile`（`auto` / `tactile_glass` / `editorial_craft` / `neutral_utility` / `none`，并支持自定义 `design_guidance` 自由文本覆盖）。配置 `maxConcurrent: 4` 与分层 `resources.json`（`t-oracle` 拆解/冻结契约可用 `effort: "ultra"`，叶任务 `t-test`/`t-dev-*` 按复杂度路由 `effort: "ultra"`/`"high"`/`"medium"`，重交互 UI 工作包避免低档位饥饿）。波次 1 派发 `t-oracle`（`role: "test"`, `kind: "analysis"`, `owned_paths: []`）：Controller 自动将脱敏且有界的已确认基线正文（`baseline_content`）、`delivery_mode` 与 `design_profile`/`design_guidance` 注入提示词，`codex_exec` 自动强制 `--sandbox read-only` 防写脏主仓，并自动追加 `coco-workpacks` v1 契约（1 个独立 `verification` Test + 1～4 个路径两两不相交的 `change` Develop，含可选命名样例 `design_brief`、`design_decisions` 按 `"behavior"`/`"craft"` 分层、1:1 可追溯 `verification_plan` 以及防止显性需求被静默降级/隐藏的 `requirement_coverage`，遵循**井盖原则**：每条 `"behavior"` 决策必须被 `verification_plan` 覆盖，`"craft"` 决策可由 `verification_plan` 或 `design_brief` + 视觉复核门禁覆盖，不将易错布局微排布锁为刚性行为契约，同时主动剪枝冗余/过度测试与等价低层样板，亦可用 `coco-architect decompose --mode quality|prototype` / `validate` 离线校验）；随后执行一次原子 `oracle.apply_decomposition` 冻结 `oracle-v1`、结单 `t-oracle` 并解锁全波次任务。如需修订已产出的 `workpacks`，必须传入 `amendment_reason` 进行可审计修订或直接对未冻结的 `OUTPUT_READY` `t-oracle` 调用 `task.retry`；**严禁将 Oracle 补充约束或任务级覆盖塞入目标仓根 `AGENTS.md`**。波次 2 支持三种推进方式：① 单次阻塞 `wave.advance`（MCP `delivery_wave_advance`，`auto_verify: true`、`timeout_seconds: 900`，按 LPT 关键路径串联 `task.batch_dispatch`、`project.wait` `wait_for: "wave_terminal"` 与 `verification.local` 并返回 `timings`）；② 非阻塞异步 `wave.start` / `wave.status`（立即返回持久化 `wave_job_id`，后台完成后通过可扩展 `codex`/`agy`/`file_signal` 回调唤醒主会话 Leader，支持 `session_id: "auto"`，零轮询等待）；③ 部分配额信号量租约 `wave.acquire`（申请数超剩余槽位时按 LPT 原子授予可用数并列出 `deferred`；同家族自动走 `native_lease` 隔离 worktree 与 `0600` 零历史 prompt，异家族自动走 `cli_sandbox` 共享配额池）配合单个/分批提前归还 `lease.release`（含失败任务提前释放并立刻重试或补派）、`lease.renew` 与 `wave.collect_and_verify`。含 `design_brief` 与持久化截图的 UI 项目须由 Leader 走完真实截图双轴视觉复核闭环（`verification.screenshots` 读图 → `review.record_visual` 登记双轴 `ergonomics_passed`/`aesthetics_passed` 与 `PASS` 或至多 1 轮有界 `NEEDS_POLISH` + `reopen_completed_local` 打磨复验）后再 `candidate.freeze_local` → `daemon.stop`。极简单模块项目亦可直接走 2-Worker（1 `t-test` + 1 `t-dev`）精简闭环。`codex_exec` 默认附加 `--disable multi_agent` 防套娃。
- **2 段批处理、受管真浏览器 Mock 自测与外层低重入上下文克制**：将初始化/登记命令合并为极简批处理（第 1 段起服与注册基线/启动，第 2 段波次推进、视觉复核与冻结收尾），统一使用 `deliveryctl --compact` 输出单行紧凑 JSON（对 `project.brief` 自动注入 `compact: true`），查询命令清单传 `{"names_only":true}`。UI Worker 在开发阶段可直接运行 `coco-ui-mock-preview --entry <html_path> [--mock-routes <mock.json>] --viewports 1440x900,390x844 --audit --strict-ergonomics` 用真实浏览器 + 声明式 Mock 路由自测渲染画面与看图自修（在 `native_lease` 下直连回环运行，在 `cli_sandbox` 沙箱内通过 CoCo 托管文件桥自动代跑，无需放宽沙箱或手写 `render.swift`）。波次等待与预检期间**严禁**外层 `1s` 微等待轮询或 `sleep` 反复查态（长波次优先用 `wave.start` 回调唤醒）、严禁反复 `tail` `spool/*/stdout.log`、严禁在 `wave.advance` 已托管出图后重复手工运行 `coco-ui-probe`、严禁为常规预检额外派生多余外层子代理或编写重复外部 QA 脚本逐个 `git show` 审查已过门禁的模块。需单独拆步时可使用 `task.batch_dispatch` 与单次阻塞 `project.wait`（并行波次 `wait_for: "wave_terminal"`，单任务 `wait_for: "task_terminal"`，均带 `include_brief: true` 与 `timeout_seconds: 600`、上限 `1800`）。`subagent.status` 支持仅传 `task_id` 自动解析当前尝试；`deliveryctl` CLI 与通用 MCP `delivery_command` 使用 `scope_id`（authority 命令传 `"authority"`，项目命令传项目 ID）；专用 MCP 工具（如 `delivery_wave_advance`、`delivery_project_brief`、`delivery_verification_screenshots`、`delivery_review_record_visual`）使用顶层 `project_id`。
- **组合验证（`pytest` + `node_test` + 托管 `ui_probe.server` / 视觉布局遥测与截图持久化）、零摩擦原地重试与有界视觉打磨**：`verification.local` 默认 `test_runner: "auto"` 自动识别 `pytest`（`.py`）与原生 `node_test`（`.mjs`/`.js`/`.cjs`，Node >= 22）；Python 目标仓如需独立 `.venv` 隔离，可显式传入 `python_executable` 指向目标项目 `.venv/bin/python`，验证临时目录默认隔离在 `$COCO_HOME/tmp`（防系统 `/tmp` 污染）。多路并行 Develop 通过 `develop_task_ids` 一次合并验证；Web UI 项目可在 `wave.advance` / `verification.local` 中传入 `ui_probe`（支持静态 `html` 或托管真实本地服务 `ui_probe.server` 二选一互斥，自动在隔离回环端口启停并在退出时清理整组进程，**严禁为迁就静态探针而降级前端服务架构**；无论通过或失败均清洗文本块后持久化真实双视口 PNG，并通过 `verification.screenshots` 只读获取本地路径，绝不在回执泄露宿主绝对路径；默认采集客观 HCI 人体工学审计与视觉布局遥测 `audit.ergonomics.visual_telemetry`（`V1`～`V6`）并硬阻断 `H2_OCCLUDED_CTA`/`H5_RENDER_LEAK`，开启 `strict_ergonomics: true` 将核心人体工学告警及移动端 `V2_VISUAL_DOM_ORDER` 升格为阻断门禁；仅在未托管出图或独立排障时手动运行 `coco-ui-probe --url http://127.0.0.1:<port>/ --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"` 或静态 `--html <page.html> --inline-assets`，无 UI 的纯 CLI/库跳过零开销）。验证失败时回执与简报返回确定性 `suspect_develop_task_ids`，仅对疑似故障模块 `task.retry`（同时支持对失败的独立 `independent_test` 与未冻结 `OUTPUT_READY` `t-oracle` 直接原地重试；自动在 `retry_context.ui_probe_feedback` 注入持久化截图与告警，复杂失败可传 `escalate_effort: true` 自动按 `low → medium → high → xhigh → ultra` 升档）；含 `design_brief` 且带截图的通过验证须先调用 `verification.screenshots` 真实看图并以 `review.record_visual` 登记双轴结论（`ergonomics_passed` 与 `aesthetics_passed`，任一为 `false` 不可提交 `PASS`）——如判 `NEEDS_POLISH`，对已 `DONE`（`local`）的 UI 任务执行至多 1 轮有界 `task.retry(..., reopen_completed_local=true)` 原地重开复验（Worker 直接收到 `Retry Visual Feedback` 与真实截图路径），当前验证登记 `PASS` 后放行 `candidate.freeze_local`；`verification.materialize_local` 省略 `output_dir` 默认安全导出至 `$COCO_HOME/deliveries/...`；结构性追加任务再走 `change.propose` → `decision.submit` → `change.apply` → `oracle.bind`。

```bash
# 1. 批处理段 A：初始化私有目录（0700）、分层并发资源池（local + codex_exec）、起服、探活并提交 t-oracle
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
deliveryctl --home "$COCO_HOME" --compact command.contract --payload '{"command":"wave.advance"}'
deliveryctl --home "$COCO_HOME" --compact resources.bootstrap_local --payload '{"scope_id":"authority","request_id":"boot-1"}'
deliveryctl --home "$COCO_HOME" --compact project.register \
  --payload '{"scope_id":"demo","request_id":"reg-1","expected_absent":true,"repository_id":"local-demo","name":"Local Demo","target_branch":"main","workspace":"/path/to/repo"}'
deliveryctl --home "$COCO_HOME" --compact baseline.confirm \
  --payload '{"scope_id":"demo","request_id":"base-1","expected_revision":0,"baseline":{"requirements":["R1"]},"raw_message":"Approve local baseline","actor_id":"owner"}'
deliveryctl --home "$COCO_HOME" --compact plan.commit \
  --payload '{"scope_id":"demo","request_id":"plan-1","expected_revision":0,"baseline_ref":"<baseline_ref>","tasks":[{"task_id":"t-oracle","role":"test","kind":"analysis","goal":"Freeze architecture contracts, invariants, and disjoint coco-workpacks","owned_paths":[],"dependencies":[],"deliver_to":"local","resource_policy":{"constraints":{"effort":"ultra"}}}]}'
deliveryctl --home "$COCO_HOME" --compact run.start --payload '{"scope_id":"demo","request_id":"start-1","expected_revision":0}'
# 波次 1：单调用推进只读 t-oracle（自动注入基线正文 + --sandbox read-only + coco-workpacks v1 契约）
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-oracle-1","config_groups":["local"],"auto_verify":false,"timeout_seconds":900}'
```

```bash
# 2. 批处理段 B：原子拆解解锁 -> 单调用波次 2（派发+等待+验证+可选 ui_probe）-> 冻结候选 -> 停服
deliveryctl --home "$COCO_HOME" --compact object.put \
  --payload '{"scope_id":"demo","request_id":"obj-review-1","content":"Leader reviewed architect blueprint and disjoint workpacks."}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve parallel workpacks"}'
# 波次 2：一次完成 LPT 批量派发 + wave_terminal 等待 + 多 Develop verification.local（非 UI 省略 ui_probe；服务端 Web 用 ui_probe.server 替代 html，可加 "strict_ergonomics":true）
deliveryctl --home "$COCO_HOME" --compact wave.advance \
  --payload '{"scope_id":"demo","request_id":"wave-impl-1","config_groups":["local"],"auto_verify":true,"timeout_seconds":900,"ui_probe":{"html":"public/index.html","inline_assets":true,"viewports":["1440x900","390x844"],"audit":true}}'
# 若失败按 suspect_develop_task_ids 仅重试故障模块（可附 escalate_effort: true）；已 DONE(local) 小修传 reopen_completed_local: true：
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"retry-dev-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Fix reported defect","escalate_effort":true}'
deliveryctl --home "$COCO_HOME" --compact task.retry \
  --payload '{"scope_id":"demo","request_id":"reopen-dev-1","task_id":"t-dev-ui","expected_revision":<revision>,"reason":"Polish spacing after visual review","reopen_completed_local":true}'
# 含 design_brief 的 UI 项目：读取托管持久化双视口截图并完成 Leader 真实看图复核（必要时至多 1 轮 reopen_completed_local 打磨）：
deliveryctl --home "$COCO_HOME" --compact verification.screenshots --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact review.record_visual \
  --payload '{"scope_id":"demo","request_id":"vis-rev-1","verification_id":"<verification_id>","verdict":"PASS","ergonomics_passed":true,"aesthetics_passed":true,"summary":"Desktop and mobile screenshots verified against design_brief"}'
# 全员 DONE 且视觉复核 PASS 后按需物化、冻结不可变本地候选并优雅停服：
deliveryctl --home "$COCO_HOME" --compact verification.materialize_local --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-cand-1","candidate_id":"cand-local-v1","notes":"All tests and audits passed"}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```

```bash
# 3. 异步回调唤醒、部分配额信号量租约、受管 Mock 预览与细粒度单步原语（勿硬编码 expected_revision=1）
deliveryctl --home "$COCO_HOME" --compact wave.start \
  --payload '{"scope_id":"demo","request_id":"wave-async-1","config_groups":["local"],"auto_verify":true,"callback":{"harness":"agy","session_id":"auto"}}'
deliveryctl --home "$COCO_HOME" --compact wave.status --payload '{"scope_id":"demo","wave_job_id":"<wave_job_id>"}'
deliveryctl --home "$COCO_HOME" --compact wave.acquire \
  --payload '{"scope_id":"demo","request_id":"acq-1","config_groups":["local"],"execution_mode":"auto","caller_harness":"agy"}'
deliveryctl --home "$COCO_HOME" --compact lease.release \
  --payload '{"scope_id":"demo","request_id":"rel-1","releases":[{"attempt_id":"<attempt_id>","outcome":"SUCCEEDED","auto_commit_worktree":true}]}'
deliveryctl --home "$COCO_HOME" --compact lease.renew \
  --payload '{"scope_id":"demo","request_id":"ren-1","attempt_id":"<attempt_id>","lease_ttl_seconds":1800}'
deliveryctl --home "$COCO_HOME" --compact wave.collect_and_verify \
  --payload '{"scope_id":"demo","request_id":"cv-1"}'
coco-ui-mock-preview --entry public/index.html --mock-routes mock-routes.json --viewports 1440x900,390x844 --audit --strict-ergonomics
deliveryctl --home "$COCO_HOME" --compact task.batch_dispatch \
  --payload '{"scope_id":"demo","request_id":"batch-wave-1","config_groups":["local"]}'
deliveryctl --home "$COCO_HOME" --compact project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"wave_terminal","include_brief":true,"timeout_seconds":600}'
deliveryctl --home "$COCO_HOME" --compact verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-wave-1","test_task_id":"t-test","develop_task_ids":["t-dev-core","t-dev-ui"],"expected_develop_commits":{"t-dev-core":"<sha_core>","t-dev-ui":"<sha_ui>"}}'
coco-ui-probe --html /path/to/index.html --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"
deliveryctl --home "$COCO_HOME" --compact oracle.register \
  --payload '{"scope_id":"demo","request_id":"reg-oracle-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<attempt_id>","oracle_id":"oracle-v1","content_ref":"<content_ref>","review_ref":"<review_ref>","target_task_ids":["t-dev"]}'
deliveryctl --home "$COCO_HOME" --compact task.complete \
  --payload '{"scope_id":"demo","request_id":"comp-oracle-1","task_id":"t-oracle","expected_revision":<revision>,"review_ref":"<review_ref>"}'
deliveryctl --home "$COCO_HOME" --compact change.propose \
  --payload '{"scope_id":"demo","request_id":"prop-2","change_id":"chg-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"actor_id":"owner","raw_message":"Follow-up feature","new_tasks":[{"task_id":"t-dev-hotfix","role":"develop","kind":"change","goal":"Scoped hotfix","owned_paths":["src/hotfix"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" --compact decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-2","decision_id":"chg-2","kind":"change_plan","expected_revision":<baseline_revision>,"change_id":"chg-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-hotfix"],"actor_id":"owner","raw_message":"Approve follow-up feature"}'
deliveryctl --home "$COCO_HOME" --compact change.apply \
  --payload '{"scope_id":"demo","request_id":"apply-2","change_id":"chg-2","expected_revision":1,"decision_ref":"chg-2"}'
deliveryctl --home "$COCO_HOME" --compact oracle.bind \
  --payload '{"scope_id":"demo","request_id":"bind-oracle-2","oracle_id":"oracle-v1","expected_revision":<oracle_revision>,"target_task_ids":["t-dev-hotfix"]}'
deliveryctl --home "$COCO_HOME" --compact task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-hotfix-2","task_id":"t-dev-hotfix","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev-hotfix","base_commit":"<base_sha>"}}'
```
