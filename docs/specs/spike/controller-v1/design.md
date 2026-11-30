# 实现与验证合同

## 架构

采用系统设计 A.3 的 Python 3.12+ / asyncio / SQLite / 官方 MCP SDK。模块位于 `controller/`，`cli/` 和 MCP facade 只经受控本机 IPC 调用同一 daemon。资源和规格策略为纯逻辑模块；持久化、调度与命令处理器统一持有事务。运行数据存仓库外。

## 前置 Oracle

独立 Test 会话 `/root/oracle`（GPT-6.2 Sol，High；Codex 原生子任务）只从 v1.0 需求和公开契约制定 Oracle，未读取实现。Leader 在实现前复核并接受以下合同。独立性采用本仓库允许的独立 Codex 会话，未声称 DSH 验证。

| AC | Fixture / Pass-Fail Oracle |
| --- | --- |
| AC-001 | 临时 DB、两个同名不同 repo 项目。相同 request 返回原响应且事件一次；同键不同输入/旧相关 revision 拒绝；无关事件不失效结果。循环/缺依赖/写冲突拒绝。故障重开不丢已确认命令。 |
| AC-002 | 临时 legacy/v1 文件；规范化及 option 身份等价，原字节不变；OR 信号各自足够，负面优先。多项目竞争不超额，未知启动/取消不放额；业务失败不 fallback。格式错误保留有效版；迁移 CAS 失败不覆盖，成功可恢复原字节。 |
| AC-003 | 临时 Git/Markdown；围栏无假标题、只加载适用局部规则。official 固定 ref 加批准 delta，冲突拒绝。Oracle 缺失、旧基线、相同 attempt 拒绝；跨 Harness 仅显式策略要求。 |
| AC-004 | 临时进程双流大量输出、非零退出、坏结果、取消进程树；断开 facade 后另一连接查同任务。项目 Inbox 分离、游标可恢复；真实 Harness 等待/完成观察单列。 |
| AC-005 | 合成 GitHub 事件测旧 SHA/缺 Review/违规 P2/未合 Test 阻断；真实 App/CI/Review/集成另行演示。模拟门禁不能作为真实平台证明。 |
| AC-006 | A 的批准不能发 B，hold 不发布；main 改 SHA 即阻断；逐文件摘要不符拒绝。发布回执丢失先对账。迁移只含单项目、不带秘密或活跃权利，旧设备未隔离只读。 |

## 命令与证据

测试入口落实后使用 `python -m pytest`；重点测试先执行对应文件。CLI/daemon/MCP 做临时目录集成；测试均不调用真实付费模型。最终独立核验固定提交，记录实际命令、退出状态与边界。

NFR 验证使用空载及 20 项目/100 任务，记录 submit/status/inbox p95；低于 1 秒为阈值。写事务 50ms 为目标。真实 GitHub App、用户 steer、MFA、签名和最终 Candidate 人工验收不以模拟替代。
