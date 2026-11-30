---
summary: 说明当前本地 Controller 的安装、连接身份、命令协议和未接通的交付能力。
read_when:
  - 安装或运行当前 CoCo 开发版本
  - 调用 CLI/MCP、配置连接凭据或排查本地执行
---

# 本地运行

当前实现支持 macOS/POSIX 的本地 daemon、SQLite、资源读取与迁移、调度、CLI Runner、CLI/MCP、规格策略和角色 Skill。GitHub 门禁与适配器仍在接入；尚未完成真实仓库从需求到正式 Release 的验收。设计完整范围见[实现交接](Implementation_Handoff.md)。

## 安装与启动

需要 Python 3.12+。在仓库根执行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/deliveryctl daemon start
.venv/bin/deliveryctl doctor --payload '{"scope_id":"authority"}'
```

运行数据默认在 `~/.agent/delivery`，资源只读导入 `~/.agent/resources/orchestrator.json`。`COCO_HOME` 或 `--home` 可改状态目录；启动时 `--resources` 指定资源源。运行状态不进入业务仓库。自动登录启动尚未安装。

`deliveryd --home <目录> --resources <文件>` 前台运行，便于诊断。CLI 的 `daemon start` 后台运行。停止 daemon 不等于取消已委托进程；重新启动会先检查 spool 回执。休眠和关机期间不承诺执行。

## 连接与权限

CLI 默认使用状态目录中的 operator 连接。通过 `credential.issue` 为项目签发 Leader 连接，为当前任务 attempt 签发 Worker 连接。`COCO_TOKEN` 指定连接凭据；角色由 daemon 的绑定确定，不读取 payload 自报的角色。

MCP：运行 `delivery-mcp`，在 Harness 配置中设置 `COCO_HOME` 和已签发的 `COCO_TOKEN`。MCP 不自动使用 operator 凭据；没有 token 时工具调用失败。工具为 `delivery_command`、`delivery_project_status`、`delivery_events_read`，均调用同一 daemon。不要把 token 写进仓库或聊天。

当前为 `identity` 模式。同一 OS 用户可以访问本地状态和凭据，连接 token、角色规则及路径检查不形成强系统隔离。`brokered` 注册明确拒绝。CLI Worker 不继承 daemon 的任意秘密环境变量，使用当前 attempt 的连接凭据。

## 命令协议

```sh
deliveryctl project register --payload @register.json
deliveryctl project status --payload '{"scope_id":"项目ID"}'
```

也可写点号命令，如 `project.register`。JSON 文件适合复杂 Task Brief，避免 shell 引号转义。写命令使用显式 `scope_id` 和唯一 `request_id`；同身份、同请求、同内容重试返回原响应，不重复执行；同 ID 不同内容拒绝。

| 命令 | 预期版本与关键输入 |
| --- | --- |
| `project.register` | operator；`expected_absent=true`、稳定 scope_id、repository_id、name、workspace、target_branch |
| `baseline.confirm` | baseline revision（初始 0）；baseline、raw_message、actor_id；已确认基线暂不支持原地修改 |
| `plan.commit` | plan revision（初始 0）；baseline_ref、tasks；Task 含 task_id/role/kind/goal/owned_paths/dependencies/effective_specs_digest |
| `run.start/pause/resume` | control_revision；暂停不改阶段和运行中名额 |
| `resources.observe` | operator authority scope；observation 含 signal/source 及适用 harness 或 option_id |
| `resources.candidates/diagnose` | role、config_groups；容量和预计可用性分开 |
| `subagent.plan_chain` | task_revision；候选 option IDs、选择理由及有界预算 |
| `subagent.reserve` | task_revision；chain_id、模型/effort 和显式 native 参数或 CLI argv |
| `subagent.begin/start` | attempt record revision；attempt_id、ticket、plan_digest；前者用于原生启动，后者委托 CLI |
| `subagent.bind/cancel/confirm_exit` | attempt record revision；CLI 终态仅由 Runner 确认 |
| `object.put` | content 文本；返回不可变 object_ref |
| `task.submit_result` | task_revision；D.5 manifest、attempt_id；Worker 自报结束不释放名额 |
| `oracle.register` | task_revision；真实 Test 作者 attempt、其输出对象、Leader 审阅对象；记录 ready 事件 |
| `task.complete` | task record revision；analysis/document 的输出审阅对象；change 不接受聊天完成声明 |
| `session.bind/yield`、`events.read/ack` | 显式 session/project；展示与业务消费游标分开 |
| `checkpoint.create/list`、`recover.plan` | 固定对象与引用；未知旧 authority 保持只读恢复 |

普通写响应含 `accepted/result/events_cursor`；异步作业返回 `job_id`，以 `job.status` 查询。`resources.migrate_plan` 只读，`resources.migrate` 要求 operator、源摘要和显式请求，先保存意图，再备份/CAS/原子替换。未知结果先对账，不重放写入。

`specs.validate/snapshot` 从本地 Git 的完整 commit 读取原始文档，使用项目 profile 和维度登记表；长期作业不会在数据库事务内运行 Git。

## 验证和边界

执行 `python -m pytest -q`。测试使用临时状态、合成资源、实际本机子进程、官方 MCP SDK 和合成 GitHub 响应；不调用付费模型或自动写真实 GitHub。远端 CI 结果需实际运行后确认。

完整发布仍需角色 App 凭据接入、保护规则、真实 CI/Review/集成探针、Candidate 与人工验收。当前测试通过不能替代这些退出条件。Windows daemon、真实签名安装及跨设备实机恢复尚未验证。
