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

## 单仓库本地首跑速查（Architect-First 并行波次，通用多技术栈，无需 GitHub 写权限）

本流程不绑定特定技术栈或业务领域，同样适用于 Python CLI/库、纯本地数据/金融计算 Web 应用、静态工具与含后端的多模块项目：

- **Architect-First 自适应并行波次与分层推理路由**：配置 `maxConcurrent: 4` 与分层 `resources.json`（`t-oracle` 拆解/冻结契约可用 `effort: "ultra"`，叶任务 `t-test`/`t-dev-*` 按复杂度路由 `effort: "high"` 或 `"medium"`）。复杂/多模块项目先派发只读 `t-oracle`（`kind: "analysis"`，或离线运行 `coco-architect decompose` / `coco-architect validate`）按真实架构边界自适应拆出 **1 个独立 `verification` Test 任务 + 1～4 个路径两两不相交的 `change` Develop 任务**（轻量纯本地工具拆 1～2 个，计算引擎与展示/接口分离拆 2～3 个，多子系统拆 3～4 个，避免过度拆分），并输出 `coco-workpacks` 代码块；再由一次原子 `oracle.apply_decomposition` 同时冻结 `oracle-v1`、结单 `t-oracle` 并解锁全波次任务。极简单模块项目亦可直接走 2-Worker（1 `t-test` + 1 `t-dev`）精简闭环。`codex_exec` 默认附加 `--disable multi_agent` 防止递归嵌套子代理；严禁另起冗余外部 QA 子代理。
- **批量并行派发、波次终态阻塞与精简上下文**：使用 `deliveryctl --compact` 输出单行紧凑 JSON（对 `project.brief` 自动注入 `compact: true`），查询命令清单时传 `{"names_only":true}` 控制外层上下文。多任务就绪时优先调用 `task.batch_dispatch` 一次拉起整波任务，随后单次阻塞调用 `project.wait`（并行波次用 `wait_for: "wave_terminal"`，单任务用 `wait_for: "task_terminal"`，均携带 `include_brief: true` 与 `timeout_seconds: 600`，上限 `1800`；无在飞任务立即返回 `idle: true`），醒来一次拿齐终态事件与最新 `brief`。`deliveryctl` CLI 与通用 MCP `delivery_command` 使用 `scope_id`（authority 命令传 `"authority"`，项目命令传项目 ID）；专用 MCP 工具使用顶层 `project_id`。
- **多 Develop 组合验证（`pytest` + `node_test`）、多视口美学探针与本地候选冻结**：`verification.local` 默认 `test_runner: "auto"` 自动识别 `pytest`（`.py`）与原生 `node_test`（`.mjs`/`.js`/`.cjs`，Node >= 22）；Python 目标仓如需独立 `.venv` 隔离（避免与 CoCo 运行环境混用），可显式传入 `python_executable` 指向目标项目 `.venv/bin/python`，且验证临时目录默认隔离在 `$COCO_HOME/tmp`（防系统 `/tmp` 污染）。多路并行 Develop 通过 `develop_task_ids` 与 `expected_develop_commits` 一次顺序合并验证，单模块失败仅 `task.retry` 该模块并透传 `retry_context`。涉及 Web UI 交付时，单次执行 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --out "$TMPDIR/probe.png"` 核验双视口渲染、溢出、`audit_passed` 与零报错（无 Web UI 的纯 CLI/库跳过即可）。全员 `DONE`（`completed_local`）后执行 `candidate.freeze_local` 冻结不可变本地候选；同规格小修经 `change.propose` → `decision.submit` → `change.apply` 后直接用 `oracle.bind`（同时支持预执行 `verification` Test 与 `change` Develop）复用既有冻结 Oracle。

```bash
# 1. 初始化私有状态目录（0700）与分层并发资源配置（maxConcurrent=4，统一 local 组与 codex_exec）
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
```

```bash
# 2. 精简查询命令与契约、本机宿主探活，并注册项目与 Architect-First 起始计划
deliveryctl --home "$COCO_HOME" --compact command.list --payload '{"names_only":true}'
deliveryctl --home "$COCO_HOME" --compact command.contract --payload '{"command":"oracle.apply_decomposition"}'
deliveryctl --home "$COCO_HOME" --compact resources.bootstrap_local --payload '{"scope_id":"authority","request_id":"boot-1"}'
deliveryctl --home "$COCO_HOME" --compact project.register \
  --payload '{"scope_id":"demo","request_id":"reg-1","expected_absent":true,"repository_id":"local-demo","name":"Local Demo","target_branch":"main","workspace":"/path/to/repo"}'
deliveryctl --home "$COCO_HOME" --compact baseline.confirm \
  --payload '{"scope_id":"demo","request_id":"base-1","expected_revision":0,"baseline":{"requirements":["R1"]},"raw_message":"Approve local baseline","actor_id":"owner"}'
# 提交 Architect 分析任务 t-oracle（轻量单模块亦可直接提交 t-test + t-dev）并启动运行
deliveryctl --home "$COCO_HOME" --compact plan.commit \
  --payload '{"scope_id":"demo","request_id":"plan-1","expected_revision":0,"baseline_ref":"<baseline_ref>","tasks":[{"task_id":"t-oracle","role":"test","kind":"analysis","goal":"Freeze architecture contracts, domain invariants, and disjoint coco-workpacks","owned_paths":[],"dependencies":[],"deliver_to":"local","resource_policy":{"constraints":{"effort":"ultra"}}}]}'
deliveryctl --home "$COCO_HOME" --compact run.start --payload '{"scope_id":"demo","request_id":"start-1","expected_revision":0}'

# 3. 派发 t-oracle（或离线用 coco-architect decompose/validate 生成校验蓝图）并原子解锁并行波次
deliveryctl --home "$COCO_HOME" --compact task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-oracle-1","task_id":"t-oracle","expected_revision":1,"config_groups":["local"]}'
deliveryctl --home "$COCO_HOME" --compact project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"task_terminal","include_brief":true,"timeout_seconds":600}'
# 可离线校验蓝图：coco-architect validate --file "$TMPDIR/blueprint.md"
deliveryctl --home "$COCO_HOME" --compact object.put \
  --payload '{"scope_id":"demo","request_id":"obj-review-1","content":"Leader reviewed architect blueprint and disjoint workpacks."}'
deliveryctl --home "$COCO_HOME" --compact oracle.apply_decomposition \
  --payload '{"scope_id":"demo","request_id":"decomp-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","actor_id":"owner","raw_message":"Approve parallel workpacks"}'

# 4. 一次批量派发全部就绪任务，单次 wave_terminal 等待全波次收官，再执行多 Develop 组合验证
deliveryctl --home "$COCO_HOME" --compact task.batch_dispatch \
  --payload '{"scope_id":"demo","request_id":"batch-wave-1","config_groups":["local"]}'
deliveryctl --home "$COCO_HOME" --compact project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"wave_terminal","include_brief":true,"timeout_seconds":600}'
# verification.local 支持 develop_task_ids（多路并行）与单模块 develop_task_id；test_runner="auto" 自动识别 pytest / node_test
deliveryctl --home "$COCO_HOME" --compact verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-wave-1","test_task_id":"t-test","develop_task_ids":["t-dev-core","t-dev-ui"],"expected_develop_commits":{"t-dev-core":"<sha_core>","t-dev-ui":"<sha_ui>"}}'
# 若含 Web UI，单次双视口美学与交互自检（无需另起 QA 子代理）；纯 CLI/库跳过此步：
coco-ui-probe --html /path/to/index.html --inline-assets --viewports 1440x900,390x844 --audit --out "$TMPDIR/probe.png"
# 若单模块失败，仅 task.retry 该模块并复验；全员 DONE 后物化并冻结不可变本地候选：
deliveryctl --home "$COCO_HOME" --compact verification.materialize_local --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" --compact candidate.freeze_local \
  --payload '{"scope_id":"demo","request_id":"freeze-cand-1","candidate_id":"cand-local-v1","notes":"All tests and audits passed"}'

# 5. 手工 Oracle 注册/结单（须从 task.get 或 project.brief 读取当前 task_revision，勿硬编码 1）与同项目二轮演进
# 若采用独立分析类 t-oracle + 手工 oracle.register（未使用 oracle.apply_decomposition），需对仍处 OUTPUT_READY 的 t-oracle 显式执行 task.complete；verification 类 t-test 由 verification.local 自动结单
deliveryctl --home "$COCO_HOME" --compact oracle.register \
  --payload '{"scope_id":"demo","request_id":"reg-oracle-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<attempt_id>","oracle_id":"oracle-v1","content_ref":"<content_ref>","review_ref":"<review_ref>","target_task_ids":["t-dev"]}'
deliveryctl --home "$COCO_HOME" --compact task.complete \
  --payload '{"scope_id":"demo","request_id":"comp-oracle-1","task_id":"t-oracle","expected_revision":<revision>,"review_ref":"<review_ref>"}'
# 同项目追加演进 / 同规格热修（change.propose -> decision.submit -> change.apply -> oracle.bind）与优雅停服
deliveryctl --home "$COCO_HOME" --compact change.propose \
  --payload '{"scope_id":"demo","request_id":"prop-2","change_id":"chg-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"actor_id":"owner","raw_message":"Follow-up hotfix","new_tasks":[{"task_id":"t-dev-hotfix","role":"develop","kind":"change","goal":"Scoped hotfix","owned_paths":["src/hotfix"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" --compact decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-2","decision_id":"chg-2","kind":"change_plan","expected_revision":<baseline_revision>,"change_id":"chg-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-hotfix"],"actor_id":"owner","raw_message":"Approve follow-up hotfix"}'
deliveryctl --home "$COCO_HOME" --compact change.apply \
  --payload '{"scope_id":"demo","request_id":"apply-2","change_id":"chg-2","expected_revision":1,"decision_ref":"chg-2"}'
deliveryctl --home "$COCO_HOME" --compact oracle.bind \
  --payload '{"scope_id":"demo","request_id":"bind-oracle-2","oracle_id":"oracle-v1","expected_revision":<oracle_revision>,"target_task_ids":["t-dev-hotfix"]}'
deliveryctl --home "$COCO_HOME" --compact task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-hotfix-2","task_id":"t-dev-hotfix","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev-hotfix","base_commit":"<base_sha>"}}'
deliveryctl --home "$COCO_HOME" --compact daemon.stop --payload '{"scope_id":"authority"}'
```
