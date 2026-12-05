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
- **测试环境与临时目录隔离**：建议将 CoCo 自身运行 `.venv` 与目标项目的 `pytest` 测试虚拟环境（例如 `demo-venv/bin/python` 或目标仓库 `.venv/bin/python`）保持独立隔离；调用 `verification.local` 时可通过可选字段 `python_executable` 显式指定项目测试解释器（未传入时优先检测当前解释器是否安装 `pytest`，否则自动探测目标仓库 `.venv/bin/python` 与 `venv/bin/python`）。验证执行期间，`verification.local` 优先将临时工作目录与 `TMPDIR` 隔离创建在 `$COCO_HOME/tmp`（`0700` 私有目录、位于项目工作区外；仅当 `$COCO_HOME/tmp` 位于目标项目工作区内时回退系统临时目录）下的 `coco-local-verify-*`，并在返回前自动清理。
- **全部本地任务完成态（`EXECUTING`）与可运行物化**：当全部未取消/未替代的本地任务（包括已冻结的 Oracle 分析任务、独立测试与实现任务）均达到 `DONE`（`completed_local`）且无技术缺口与待人工决策项时，`project.brief` 会在 `project_summary.local_delivery_complete` 中返回 `true` 并附加 `local_delivery_summary`（只读检测目标分支如 `main` 是否已并入、列出已验收提交与推荐集成命令），而顶层项目状态仍有意保持为 `EXECUTING`，用户源码仓默认不被改写。需要独立运行或复核验收产物时，执行 `verification.materialize_local` 将已通过回执的 `combined_tree` 物化到 `$COCO_HOME/deliveries/<project_id>/<verification_id[:12]>`；同一项目二轮迭代则继续通过 `change.propose`（支持 `new_tasks`、`edits[].patch` 与 `edits[].retire`，完整嵌套 schema 与三态示例见 `command.contract`）→ `decision.submit` → `change.apply` 推进，或进入候选冻结、人工验收与发布。
- **失败重试、配置来源与交付卫生**：本地验收失败或代码任务受阻后，无需改写计划，直接执行 `task.retry`（可用 `project.brief` 给出的 `RETRY_FAILED_VERIFICATION` / `RETRY_BLOCKED_TASK` 命令）即可将冻结的 `retry_context`（含 `retry_reason` 与失败回执摘要）自动透传给绑定 worktree 的下一轮 Worker；通过 `daemon.health` 可核查当前生效的 `resources_source` 与 `configured_groups`；交付产物严禁提交 `__pycache__/*.pyc` 等字节码/缓存文件，生成文档不得硬编码本机临时目录绝对路径。

```bash
# 1. 初始化私有状态目录（必须 0700）与最小资源配置（推荐 gpt-6-astra / medium，按需可切至 gpt-6.2-sol / high）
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
# 3. 发现公开命令与契约（如 change.propose 的嵌套 schema 与三态示例），核对资源配置来源，并对本机已安装 CLI 宿主执行真实探活（authority 范围）
deliveryctl --home "$COCO_HOME" command.list --payload '{}'
deliveryctl --home "$COCO_HOME" command.contract --payload '{"command":"change.propose"}'
deliveryctl --home "$COCO_HOME" daemon.health --payload '{"scope_id":"authority"}'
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
  --payload '{"scope_id":"demo","request_id":"disp-oracle-1","task_id":"t-oracle","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-oracle","base_commit":"<base_sha>"}}'
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-test-1","task_id":"t-test","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-test","base_commit":"<base_sha>"}}'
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
# 冻结 Oracle 后，调用 task.complete 将 Oracle 分析任务 t-oracle 收尾为 DONE（completed_local）。
# 注意：task.complete 的 expected_revision 须使用任务记录 revision（task.get 返回的 "revision"，而非 task_revision），
# review_ref 复用上方 Leader 审阅意见对象；若暂未收尾，project.brief 的 next_actions 也会自动给出零占位符的 COMPLETE_ORACLE_TASK 命令：
deliveryctl --home "$COCO_HOME" task.get \
  --payload '{"scope_id":"demo","task_id":"t-oracle"}'
deliveryctl --home "$COCO_HOME" task.complete \
  --payload '{"scope_id":"demo","request_id":"complete-oracle-1","task_id":"t-oracle","expected_revision":<task_record_revision>,"review_ref":"<review_ref>"}'

# 6. 派发独立 Develop 任务（自动注入已冻结的 oracle_object_ref），完成后组合验证
deliveryctl --home "$COCO_HOME" task.dispatch \
  --payload '{"scope_id":"demo","request_id":"disp-dev-1","task_id":"t-dev","expected_revision":1,"config_groups":["local"],"workspace_prepare":{"branch":"coco/t-dev","base_commit":"<base_sha>"}}'
# 若目标项目使用独立测试虚拟环境（与 CoCo 运行 .venv 隔离），可传入可选参数 python_executable（如 demo-venv/bin/python）；
# 临时验证目录与 TMPDIR 会自动隔离在 $COCO_HOME/tmp 下并在返回后清理：
deliveryctl --home "$COCO_HOME" verification.local \
  --payload '{"scope_id":"demo","request_id":"verify-1","test_task_id":"t-test","develop_task_id":"t-dev","python_executable":"/path/to/demo-venv/bin/python"}'
# 若验证失败，无需改写计划：执行 task.retry（expected_revision 取记录 revision）后在同一绑定 worktree 重新 task.dispatch，
# 控制器会自动把冻结 retry_context 透传给 Worker：
deliveryctl --home "$COCO_HOME" task.retry \
  --payload '{"scope_id":"demo","request_id":"retry-dev-1","task_id":"t-dev","expected_revision":<task_record_revision>,"reason":"Fix failed local verification case"}'
# 当全部本地任务均 DONE（completed_local）时，project.brief 返回 project_summary.local_delivery_complete=true，
# local_delivery_summary 区分“已验收本地记录”与目标分支（如 main）是否已集成；
# include_details=true 同时提供 Markdown 优先脱敏 oracle_preview 与可追溯 local_verifications（含提交与 stdout_excerpt）：
deliveryctl --home "$COCO_HOME" project.brief \
  --payload '{"scope_id":"demo","include_details":true}'
# 将最新通过的组合树只读物化到隔离可运行目录（不改写用户源码仓库与 main 分支）：
deliveryctl --home "$COCO_HOME" verification.materialize_local \
  --payload '{"scope_id":"demo"}'
coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 0 --project demo

# 7. 同项目二轮迭代（全部本地任务 completed_local 后项目保持 EXECUTING，无需新建项目；
#    切勿对已有计划重复调用 plan.commit，须按 change.propose -> decision.submit -> change.apply 演进计划；
#    change.propose 支持 new_tasks、edits[].patch 与 edits[].retire，详见 command.contract）：
# 先从 project.status 读取当前 plan_revision 与 baseline_revision
deliveryctl --home "$COCO_HOME" project.status \
  --payload '{"scope_id":"demo"}'
deliveryctl --home "$COCO_HOME" change.propose \
  --payload '{"scope_id":"demo","request_id":"chg-prop-2","change_id":"round-2","expected_plan_revision":<plan_revision>,"expected_baseline_revision":<baseline_revision>,"raw_message":"Add round-2 feature tasks in the same project","actor_id":"owner","new_tasks":[{"task_id":"t-test-2","role":"test","kind":"verification","goal":"Write independent tests for round-2 feature","owned_paths":["tests_round2"],"dependencies":[],"deliver_to":"local"},{"task_id":"t-dev-2","role":"develop","kind":"change","goal":"Implement round-2 feature against reviewed oracle","owned_paths":["src_round2"],"dependencies":[],"deliver_to":"local"}]}'
# 将 change.propose 返回的 proposal_digest 填入 decision.submit（kind 固定为 "change_plan"，task_ids 为排序后的受影响/新增任务 ID）
deliveryctl --home "$COCO_HOME" decision.submit \
  --payload '{"scope_id":"demo","request_id":"dec-chg-2","decision_id":"dec-round-2","expected_revision":<baseline_revision>,"kind":"change_plan","change_id":"round-2","proposal_digest":"<proposal_digest>","task_ids":["t-dev-2","t-test-2"],"raw_message":"Approve round-2 plan change","actor_id":"owner"}'
# 应用已批准的变更计划（expected_revision 为 change.propose 返回的变更记录 revision，通常为 1）
deliveryctl --home "$COCO_HOME" change.apply \
  --payload '{"scope_id":"demo","request_id":"chg-apply-2","change_id":"round-2","expected_revision":<change_revision>,"decision_ref":"dec-round-2"}'

# 8. 优雅停止本机守护进程（daemon.stop 仅接受 scope_id 与可选 cancel_running，勿传 request_id）
deliveryctl --home "$COCO_HOME" daemon.stop \
  --payload '{"scope_id":"authority"}'
```
