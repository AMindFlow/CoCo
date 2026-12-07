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

## 单仓库本地首跑速查（低摩擦 2-Worker 闭环，无需 GitHub 写权限）

在干净环境中针对单个本地 Git 仓库完成端到端首跑闭环（所有命令可按需替换占位路径与 `<...>` 值后直接执行）：

- **推荐 2-Worker 精简闭环与单职责防套娃**：本地首跑默认仅需 **2 个 Worker**（1 个 `verification` Test 任务同时产出 `ORACLE.md` 与独立可执行测试 + 1 个 `change` Develop 任务实现代码），默认模型推荐 `gpt-6-astra`（`effort: "medium"`），复杂核心逻辑可按需切至 `gpt-6.2-sol`（`effort: "high"`）。`codex_exec` 适配器默认附加 `--disable multi_agent` 禁止递归嵌套子代理；仅当在 `resources.json` 资源池条目或 `invocation` 中显式配置 `allow_nested_subagents: true` 时放行。
- **零轮询阻塞等待与 CLI/MCP 字段映射**：派发后无需轮询或 sleep，直接执行 `project.brief` 给出的 `WAIT_FOR_TASKS` 命令——即单次阻塞调用 `project.wait`（`wait_for: "task_terminal"`、`include_brief: true`、`timeout_seconds: 600`，上限 `1800`；无在飞尝试时立即返回 `idle: true`），醒来一次拿齐终态事件与最新 `brief`（含 `project_summary.latest_cursor` 与下一跳 `next_actions`）。`deliveryctl` CLI 与通用 MCP `delivery_command` 在 payload 中使用 `scope_id`（authority 级命令如 `resources.bootstrap_local`、`daemon.stop` 传 `"authority"`，项目级命令传项目 ID 如 `"demo"`）；专用 MCP 工具（如 `delivery_project_status`、`delivery_project_brief`、`delivery_project_wait`、`delivery_events_read`、`delivery_task_dispatch`）则使用顶层参数 `project_id`，由 MCP Facade 自动映射为底层 `scope_id`。
- **多生态原生验证（`pytest` + `node_test`）与隔离**：`verification.local` 默认 `test_runner: "auto"`，自动按 Test 提交变更的测试文件识别 `pytest`（`.py`）或原生 `node_test`（`.mjs`/`.js`/`.cjs`，要求 Node >= 22，`--test-reporter=junit` 自动发现用例并拦截跳过）；也可显式传 `test_runner: "pytest"` + `python_executable`（将目标项目 `pytest` 测试虚拟环境 `.venv` 与 CoCo 自身运行环境独立隔离）或 `test_runner: "node_test"` + `node_executable`。验证临时目录与 `TMPDIR` 自动隔离在 `$COCO_HOME/tmp`（`0700` 私有目录、位于项目工作区外）下的 `coco-local-verify-*` 并在返回后清理。
- **意图锁定、同规格快速热修与本地 UI 渲染探针**：调用 `oracle.register` 冻结 Oracle 时，推荐同步写入 `intent_decisions`（显式标注 `user_explicit` 与 `agent_default`）和 `acceptance_checks`，Controller 会将其注入 Develop Prompt 的 `Reviewed Oracle:` 之前。涉及 Web UI 交付时，Develop 与 Leader 可调用内置零依赖探针 `coco-ui-probe`（支持 `--html` 与严格回环 `--url`、`--viewport 1440x900`/`390x844`、`--out` 截图、`--eval-js` 与 `--inline-assets`）实测桌面/移动端渲染、横向溢出与控制台零报错。同规格小修无需重跑 Test Worker：通过 `change.propose` → `decision.submit` → `change.apply` 追加 Develop 任务后，直接调用 `oracle.bind`（`project.brief` 自动发出 `BIND_EXISTING_ORACLE`）复用已冻结 Oracle 与已 `DONE` Test 任务完成回归。
- **本地完成态、重试与卫生**：全部有效本地任务达 `DONE`（`completed_local`）时，`project.brief` 返回 `project_summary.local_delivery_complete: true` 与 `local_delivery_summary`，顶层状态保持 `EXECUTING` 且不改写用户源码仓；需独立运行产物时执行 `verification.materialize_local`。验收失败后直接 `task.retry` 即可把冻结 `retry_context` 透传给下一轮 Worker；严禁提交 `__pycache__/*.pyc` 等缓存产物或硬编码本机临时路径。

```bash
# 1. 初始化私有状态目录（必须 0700）与最小资源配置（推荐 gpt-6-astra / medium，默认禁用嵌套子代理）
export COCO_HOME="$HOME/.agent/delivery"
mkdir -p "$COCO_HOME"
chmod 700 "$COCO_HOME"
cat > "$COCO_HOME/resources.json" <<'EOF'
{
  "schemaVersion": 1,
  "groups": {
    "local": {
      "maxConcurrent": 2,
      "pool": {
        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
        "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}]
      }
    }
  }
}
EOF

# 2. 启动本机守护进程（另开终端或在后台保持运行）
deliveryd --home "$COCO_HOME" --resources "$COCO_HOME/resources.json"
```

```bash
# 3. 发现公开命令与契约、核对配置来源，并对本机已安装 CLI 宿主执行真实探活（authority 范围）
deliveryctl --home "$COCO_HOME" command.list --payload '{}'
deliveryctl --home "$COCO_HOME" command.contract --payload '{"command":"change.propose"}'
deliveryctl --home "$COCO_HOME" daemon.health --payload '{"scope_id":"authority"}'
deliveryctl --home "$COCO_HOME" resources.bootstrap_local \
  --payload '{"scope_id":"authority","request_id":"boot-1"}'

# 4. 注册本地项目、确认基线、提交 2-Worker 计划并启动运行
deliveryctl --home "$COCO_HOME" project.register \
  --payload '{"scope_id":"demo","request_id":"reg-1","expected_absent":true,"repository_id":"local-demo","name":"Local Demo","target_branch":"main","workspace":"/path/to/repo"}'

deliveryctl --home "$COCO_HOME" baseline.confirm \
  --payload '{"scope_id":"demo","request_id":"base-1","expected_revision":0,"baseline":{"requirements":["R1"]},"raw_message":"Approve local baseline","actor_id":"owner"}'

# 将上一步返回的 baseline_ref 填入 plan.commit（1 个 verification Test 任务同出 ORACLE.md 与独立测试 + 1 个 change Develop 任务）
deliveryctl --home "$COCO_HOME" plan.commit \
  --payload '{"scope_id":"demo","request_id":"plan-1","expected_revision":0,"baseline_ref":"<baseline_ref>","tasks":[{"task_id":"t-test","role":"test","kind":"verification","goal":"Author docs/oracle/ORACLE.md and independent executable tests","owned_paths":["docs/oracle","tests"],"dependencies":[],"deliver_to":"local"},{"task_id":"t-dev","role":"develop","kind":"change","goal":"Implement feature against reviewed oracle","owned_paths":["src"],"dependencies":[],"deliver_to":"local"}]}'

deliveryctl --home "$COCO_HOME" run.start \
  --payload '{"scope_id":"demo","request_id":"start-1","expected_revision":0}'

# 5. 派发独立 Test 任务，单次阻塞等待终态并随附最新 brief，再由 Leader 锁定意图并冻结 Oracle
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-test-1","task_id":"t-test","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-test","base_commit":"<base_sha>"}}'
# 单次终态阻塞等待（after_cursor 取自 project.brief 的 project_summary.latest_cursor），无需轮询：
deliveryctl --home "$COCO_HOME" project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"task_terminal","include_brief":true,"timeout_seconds":600}'
# 注意：task.dispatch 携带 workspace_prepare 会将 task_revision 从 1 递增为 2，切勿写死 expected_revision=1。
# 从 task.get 或 project.brief（其 REGISTER_ORACLE 动作会自动覆盖 kind="verification" 的 Test 产出并带入实时值）
# 读取当前 task_revision、current_attempt_id 与 <oracle_content_ref>，写入审阅对象 <review_ref> 后冻结 Oracle：
deliveryctl --home "$COCO_HOME" task.get \
  --payload '{"scope_id":"demo","task_id":"t-test"}'
deliveryctl --home "$COCO_HOME" object.put \
  --payload '{"scope_id":"demo","request_id":"obj-review-1","content":"Leader reviewed and approved oracle."}'
deliveryctl --home "$COCO_HOME" oracle.register \
  --payload '{"scope_id":"demo","request_id":"oracle-reg-1","task_id":"t-test","expected_revision":<task_revision>,"author_attempt_id":"<test_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref>","review_ref":"<review_ref>","target_task_ids":["t-dev"],"intent_decisions":[{"topic":"api_contract","decision":"Keep user-specified defaults","source":"user_explicit"}],"acceptance_checks":["All independent tests pass without skipped cases"]}'
# 若采用拆分的独立 Oracle 分析任务（kind="analysis"，如 t-oracle），冻结后须执行 task.complete 收尾为 DONE
# （expected_revision 取 task.get 返回的记录 revision，而非 task_revision；2-Worker 模式下 kind="verification" 由 verification.local 自动收尾）：
deliveryctl --home "$COCO_HOME" task.complete \
  --payload '{"scope_id":"demo","request_id":"complete-oracle-1","task_id":"t-oracle","expected_revision":<task_record_revision>,"review_ref":"<review_ref>"}'

# 6. 派发独立 Develop 任务（自动注入 Locked Intent Decisions、Mandatory Acceptance Checks 与 Reviewed Oracle）并组合验证
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-dev-1","task_id":"t-dev","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev","base_commit":"<base_sha>"}}'
deliveryctl --home "$COCO_HOME" project.wait \
  --payload '{"scope_id":"demo","after_cursor":<latest_cursor>,"wait_for":"task_terminal","include_brief":true,"timeout_seconds":600}'
# verification.local 默认 test_runner="auto"（Python 自动选 pytest，纯 Node ESM 自动选 node_test；
# Python 项目可传 python_executable 隔离测试 .venv，Node 项目可传 test_runner="node_test" / node_executable）：
deliveryctl --home "$COCO_HOME" verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_id":"t-dev","python_executable":"/path/to/demo-venv/bin/python"}'
# Web UI 项目可用内置零依赖探针验证桌面/移动端真实渲染、横向溢出与控制台零报错：
coco-ui-probe --html /path/to/index.html --inline-assets --viewport 1440x900 --out "$TMPDIR/desktop.png"
coco-ui-probe --html /path/to/index.html --inline-assets --viewport 390x844 --out "$TMPDIR/mobile.png"
# 验收失败无需改写计划：执行 task.retry（expected_revision 取记录 revision）后重新派发即可透传冻结 retry_context：
deliveryctl --home "$COCO_HOME" task.retry \
  --payload '{"scope_id":"demo","request_id":"retry-dev-1","task_id":"t-dev","expected_revision":<task_record_revision>,"reason":"Fix failed local verification case"}'
deliveryctl --home "$COCO_HOME" project.brief \
  --payload '{"scope_id":"demo","include_details":true}'
deliveryctl --home "$COCO_HOME" verification.materialize_local \
  --payload '{"scope_id":"demo"}'
coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project demo

# 7. 同项目二轮迭代或同规格快速热修（切勿重复 plan.commit；走 change.propose -> decision.submit -> change.apply）
deliveryctl --home "$COCO_HOME" project.status \
  --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" change.propose \
  --payload '{"scope_id":"demo","request_id":"chg-prop-2","change_id":"hotfix-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"raw_message":"Add same-spec hotfix develop task","actor_id":"owner","new_tasks":[{"task_id":"t-dev-hotfix","role":"develop","kind":"change","goal":"Apply targeted fix against existing oracle","owned_paths":["src"],"dependencies":[],"deliver_to":"local"}]}'
deliveryctl --home "$COCO_HOME" decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-chg-2","decision_id":"dec-hotfix-2","expected_revision":<baseline_revision>,"kind":"change_plan","change_id":"hotfix-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-hotfix"],"raw_message":"Approve hotfix plan change","actor_id":"owner"}'
deliveryctl --home "$COCO_HOME" change.apply \
  --payload '{"scope_id":"demo","request_id":"chg-apply-2","change_id":"hotfix-2","expected_revision":<change_revision>,"decision_ref":"dec-hotfix-2"}'
# 同规格热修直接用 oracle.bind 重绑已有冻结 Oracle（无需重跑 Test Worker），再派发单 Develop 并复用已 DONE 的 t-test 验证：
deliveryctl --home "$COCO_HOME" oracle.bind \
  --payload '{"scope_id":"demo","request_id":"bind-oracle-2","oracle_id":"oracle-v1","expected_revision":<oracle_revision>,"target_task_ids":["t-dev-hotfix"]}'
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-hotfix-2","task_id":"t-dev-hotfix","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev-hotfix","base_commit":"<base_sha>"}}'

# 8. 优雅停止本机守护进程（daemon.stop 仅接受 scope_id 与可选 cancel_running，勿传 request_id）
deliveryctl --home "$COCO_HOME" daemon.stop \
  --payload '{"scope_id":"authority"}'
```
