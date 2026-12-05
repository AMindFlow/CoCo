---
summary: 指导角色从持久检查点恢复，校验执行与远端结果，并接续当前版本的任务。
read_when:
  - 重新进入已有 CoCo 项目、迁移设备或接管交付
  - 出现执行失联、迟到结果或外部操作结果未知
---

# 恢复与对账

1. Leader 确定目标项目后，默认以该项目的 `scope_id` 先调用 `resume.brief`，读取受项目上下文预算限制的摘要。需要核对当前 run 或 revision 时查 `project.status`，需要核对会话、Inbox cursor 或等待原因时，以同一 `scope_id` 和具体 `session_id` 查 `session.status`。
   仅在需要盘点检查点时调用 `checkpoint.list`，需要选择恢复点或明确重做范围时调用 `recover.plan`。恢复上下文只纳入摘要和当前问题所需的字段与引用证据。
2. 按需核对恢复所依据的规格、决策、任务、执行句柄与外部操作引用。暂不可证明的工作保留阻塞和所需输入；对无法恢复的派生状态，从最近可验证的基线重做受影响任务。
3. 按宿主实际句柄核实 worker 存活、取消与退出。按 operation ID 核实远端 PR、候选资产或发布结果后，再决定能否安全重试。旧权威仍未隔离时按 Controller 要求保持只读。
4. 读取 Inbox 后，使用 Controller 分别记录展示和业务处理的游标。重复或迟到的事件须与原 attempt、当前 revision 和 authority epoch 对照。接续使用具体 session ID，维持同一 Leader 会话的单一执行归属。
5. 处理仍有效的下一步。认证或权限等待保留解除条件；会话存活与自动接续以实际宿主能力为准。
