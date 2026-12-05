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

## 单仓库本地首跑速查（无需 GitHub 写权限）

在干净环境中针对单个本地 Git 仓库完成端到端首跑闭环（所有命令可按需替换占位路径与 `<...>` 值后直接执行）：

- **模型配置建议**：本地首跑默认推荐 `gpt-6-astra`（`effort: "medium"`）兼顾吞吐与稳定性；遇到复杂核心逻辑或高难度调试时可按需切换为 `gpt-6.2-sol`（`effort: "high"`）。
- **CLI `scope_id` 与 MCP `project_id` 字段映射**：`deliveryctl` CLI 命令及通用 MCP `delivery_command` 统一在 payload 中使用 `scope_id`（authority 级命令如 `resources.bootstrap_local`、`daemon.stop` 传 `"authority"`，项目级命令传项目 ID 如 `"demo"`）；专用 MCP 工具（如 `delivery_project_status`、`delivery_project_brief`、`delivery_project_wait`、`delivery_events_read`、`delivery_task_dispatch`）则使用顶层参数 `project_id`，由 MCP Facade 自动映射为底层 `scope_id`。
- **测试环境与 CoCo 运行环境隔离**：建议将 CoCo 自身运行 `.venv` 与目标项目的 `pytest` 测试虚拟环境（例如 `demo-venv/bin/python` 或目标仓库 `.venv/bin/python`）保持独立隔离；调用 `verification.local` 时可通过可选字段 `python_executable` 显式指定项目测试解释器（未传入时优先检测当前解释器是否安装 `pytest`，否则自动探测目标仓库 `.venv/bin/python` 与 `venv/bin/python`）。

```bash
# 1. 初始化私有状态目录（必须 0700）与最小资源配置（推荐 gpt-6-astra / medium，按需可切至 gpt-6.2-sol / high）
export COCO_HOME="$HOME/.agent/delivery"
mkdir -p "$COCO_HOME"
chmod 700 "$COCO_HOME"
cat > "$COCO_HOME/resources.json" <<'EOF'
{
  "schemaVersion": 1,
  "groups": {
    "default": {
      "maxConcurrent": 2,
      "pool": {
        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
        "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}]
      }
    }
  }
}
EOF

# 2. 启动本机守护进程（另开终端或在后台保持运行）
deliveryd --home "$COCO_HOME" --resources "$COCO_HOME/resources.json"
```

```bash
# 3. 发现公开命令与契约，并对本机已安装 CLI 宿主执行真实探活（authority 范围）
deliveryctl --home "$COCO_HOME" command.list --payload '{}'
deliveryctl --home "$COCO_HOME" command.contract --payload '{"command":"project.register"}'
deliveryctl --home "$COCO_HOME" resources.bootstrap_local \
  --payload '{"scope_id":"authority","request_id":"boot-1"}'

# 4. 注册本地项目、确认基线、提交计划并启动运行
deliveryctl --home "$COCO_HOME" project.register \
  --payload '{"scope_id":"demo","request_id":"reg-1","expected_absent":true,"repository_id":"local-demo","name":"Local Demo","target_branch":"main","workspace":"/path/to/repo"}'

deliveryctl --home "$COCO_HOME" baseline.confirm \
  --payload '{"scope_id":"demo","request_id":"base-1","expected_revision":0,"baseline":{"requirements":["R1"]},"raw_message":"Approve local baseline","actor_id":"owner"}'

# 将上一步返回的 baseline_ref 填入 plan.commit（Oracle/Test 与 Develop 拥有互不相交的 owned_paths）
deliveryctl --home "$COCO_HOME" plan.commit \
  --payload '{"scope_id":"demo","request_id":"plan-1","expected_revision":0,"baseline_ref":"<baseline_ref>","tasks":[{"task_id":"t-oracle","role":"test","kind":"analysis","goal":"Define independent behavioral oracle","owned_paths":["docs/oracle"],"dependencies":[],"deliver_to":"local"},{"task_id":"t-test","role":"test","kind":"verification","goal":"Write independent tests from oracle","owned_paths":["tests"],"dependencies":[],"deliver_to":"local"},{"task_id":"t-dev","role":"develop","kind":"change","goal":"Implement feature against reviewed oracle","owned_paths":["src"],"dependencies":[],"deliver_to":"local"}]}'

deliveryctl --home "$COCO_HOME" run.start \
  --payload '{"scope_id":"demo","request_id":"start-1","expected_revision":0}'

# 5. 先派发独立 Test 任务产出行为 Oracle 与独立测试，再由 Leader 冻结 Oracle
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-oracle-1","task_id":"t-oracle","expected_revision":1,"config_groups":["default"],"workspace_prepare":{"branch":"coco/t-oracle","base_commit":"<base_sha>"}}'
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-test-1","task_id":"t-test","expected_revision":1,"config_groups":["default"],"workspace_prepare":{"branch":"coco/t-test","base_commit":"<base_sha>"}}'
# 注意：task.dispatch 携带 workspace_prepare 会将任务的 task_revision 从 1 递增为 2，切勿写死 expected_revision=1。
# 等待 t-oracle 完成并提交结果后，通过 task.get 或 project.brief（其 next_actions 会自动带入实时值）
# 读取当前 task_revision、current_attempt_id 与产出清单中的 <oracle_content_ref>，
# 再由 Leader 写入审阅意见对象 <review_ref> 并调用 oracle.register 冻结 Oracle：
deliveryctl --home "$COCO_HOME" task.get \
  --payload '{"scope_id":"demo","task_id":"t-oracle"}'
deliveryctl --home "$COCO_HOME" object.put \
  --payload '{"scope_id":"demo","request_id":"obj-review-1","content":"Leader reviewed and approved oracle."}'
deliveryctl --home "$COCO_HOME" oracle.register \
  --payload '{"scope_id":"demo","request_id":"oracle-reg-1","task_id":"t-oracle","expected_revision":<task_revision>,"author_attempt_id":"<oracle_attempt_id>","oracle_id":"oracle-v1","content_ref":"<oracle_content_ref_from_t_oracle_manifest>","review_ref":"<review_ref>","target_task_ids":["t-dev"]}'

# 6. 派发独立 Develop 任务（自动注入已冻结的 oracle_object_ref），完成后组合验证
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-dev-1","task_id":"t-dev","expected_revision":1,"config_groups":["default"],"workspace_prepare":{"branch":"coco/t-dev","base_commit":"<base_sha>"}}'
# 若目标项目使用独立测试虚拟环境（与 CoCo 运行 .venv 隔离），可传入可选参数 python_executable（如 demo-venv/bin/python）：
deliveryctl --home "$COCO_HOME" verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_id":"t-dev","python_executable":"/path/to/demo-venv/bin/python"}'
deliveryctl --home "$COCO_HOME" project.brief \
  --payload '{"scope_id":"demo","include_details":true}'
coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project demo

# 7. 优雅停止本机守护进程（daemon.stop 仅接受 scope_id 与可选 cancel_running，勿传 request_id）
deliveryctl --home "$COCO_HOME" daemon.stop \
  --payload '{"scope_id":"authority"}'
```
