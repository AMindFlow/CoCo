---
summary: 使用自带 wrapper 将非交互 CLI 接入 CoCo 的受托 Worker，观察已验结果和退出。
read_when:
  - 希望使用现有 CLI Worker 接口接入自己的可执行程序
---

# 接入自己的 CLI Worker

[样例 wrapper](worker.py) 用 Python 标准库把冻结任务的 `goal` 交给 CLI 的 stdin，将 UTF-8 stdout 保存为 CoCo 对象。传入任意明确的可执行文件和 argv。CLI 须以前台非交互方式运行并退出。演示使用 `tr` 转换文本，无需模型或第三方账号。接入实际模型时，由你在 argv 写明获准的模型和 effort，资源标签本身不会选择厂商模型。

## 准备本机资源

按[本地运行](../../docs/project/Local_Runtime.md)安装 CoCo，使用独立状态目录及以下资源文件启动 daemon。复制 `worker.py` 到项目工作树外，并使用它的绝对路径。示例假设已按本地命令准备 `demo` 项目及已批准的 `work` 任务，任务为 `test` 角色的 `analysis`，当前项目可派发且任务为 `READY`。可把目标设为 `mixed Case`。

```json
{"schemaVersion":1,"groups":{"local-cli":{"maxConcurrent":1,"pool":{"test":[{"harness":"local-wrapper","model":"fixture","effort":"high"}]}}}}
```

先在 operator 的本机环境启动样例 daemon。保留该 `COCO_HOME` 用于后续命令。

```sh
export COCO_HOME="<私有状态目录>"
deliveryctl daemon.start --resources "<资源JSON路径>"
```

由 operator 确认可执行文件并执行下方第一条命令。项目 Leader 接着以项目凭据连接 CLI 或 stdio MCP，查询任务和候选并执行派发命令。项目连接与 Worker 启动相互独立。

```sh
deliveryctl resources.observe --payload '{"scope_id":"authority","request_id":"observe-local-cli","observation":{"signal":"HOST_EXPOSED","source":"local executable check","harness":"local-wrapper"}}'
deliveryctl task.get --payload '{"scope_id":"demo","task_id":"work"}'
deliveryctl resources.candidates --payload '{"scope_id":"demo","task_id":"work","role":"test","config_groups":["local-cli"]}'
```

所有命令使用同一 `COCO_HOME`。以下命令使用当前返回值替换占位符。写入请求需要唯一 `request_id`，后续阶段还要提供当前 `run_id`。如果项目约束要求核验 Harness 家族，operator 另用 `harness.observe` 如实登记 `harness`、`family`、`version` 与 `source`。

## 预留、启动和查看结果

```sh
deliveryctl subagent.plan_chain --payload '{"scope_id":"demo","request_id":"plan-local-cli","task_id":"work","expected_revision":1,"config_groups":["local-cli"],"ordered_option_ids":["<option_id>"],"selection_reason":"运行本地文本分析"}'
deliveryctl subagent.reserve --payload @reserve.json
deliveryctl subagent.start --payload @start.json
deliveryctl subagent.status --payload '{"scope_id":"demo","attempt_id":"<attempt_id>"}'
```

`plan_chain` 与 `reserve` 的 `expected_revision` 使用任务的 `task_revision`。将以下内容保存为 `reserve.json`，替换相应路径与执行链 ID。真实任务使用当前获准的资源选项与适用工作树。

```json
{
  "scope_id": "demo",
  "request_id": "reserve-local-cli",
  "task_id": "work",
  "expected_revision": 1,
  "chain_id": "<chain_id>",
  "requested_model": "fixture",
  "requested_effort": "high",
  "invocation": {
    "mode": "cli",
    "argv": ["<python3绝对路径>", "<worker.py绝对路径>", "--deliveryctl",
             "<deliveryctl绝对路径>", "--", "<tr绝对路径>", "a-z", "A-Z"]
  }
}
```

`start.json` 从预留回执取 `attempt_id`、`revision`、`ticket` 与 `plan_digest`。其中 `revision` 填入 `expected_revision`，与预留使用的任务修订不同。

```json
{"scope_id":"demo","request_id":"start-local-cli","attempt_id":"<attempt_id>","expected_revision":1,"ticket":"<ticket>","plan_digest":"<plan_digest>"}
```

成功时 attempt 为 `SUCCEEDED` 且 `terminal_confirmed=true`，任务为 `OUTPUT_READY`，对象内容为 `MIXED CASE`。使用 `task.get` 查询任务，再用 `object.get` 读取 `output_manifest_ref` 与其中的输出对象。Leader 审阅后可按现有 `task.complete` 完成分析任务。

Wrapper 读取 `COCO_CONTEXT_PATH`，用当前任务的连接调用 `object.put`，再向 `COCO_RESULT_PATH` 写入格式完整的 manifest。第三方 CLI 的环境只保留运行所需的基本变量，CoCo 任务凭据只用于 `deliveryctl`。此例沿用同一 OS 用户的 identity 边界。CLI 非零退出按普通执行失败处理，不授予资源 fallback。实际适配须按业务要求消费 Context 中的规则、任务和输入引用。此例只验证接入契约，不证明其他 Harness 的认证、交互、运行时模型或沙箱能力。
