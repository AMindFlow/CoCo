---
summary: 介绍 CoCo 的多 Agent 交付目标、当前实现状态及 v1.0 文档入口。
read_when:
  - 首次了解 CoCo 的用途和组件
  - 查找需求、系统设计或实施起点
---

# CoCo

CoCo 是本地多 Agent 软件交付协调工具。用户在受支持的 Harness 中启动 Leader，由 Leader 协调 Test、Integrate 和 Develop，利用 GitHub 的 PR、CI 和 Review 流程交付可验收的候选版本。

CoCo 由角色 Skill、独立运行的本地 Controller、CLI/MCP 和 Harness 适配器组成。Leader 负责任务规划、协调和交付产物及报告。Controller 负责持久状态、资源调度、并发控制、确定性门禁与恢复。CLI 和 MCP 共用同一内核。

## 当前状态

当前开发版本已有本地 Controller、CLI/MCP、资源与规格模块、受控进程 Runner 和四角色 Skill。安装及公开命令见[本地运行](docs/project/Local_Runtime.md)。项目可用 `verification.prepare` 和 `verification.observe` 核验独立 Test 与 Develop PR 的组合结果。命令参数及未知推送的对账方式见[组合验证](docs/project/Local_Runtime.md#组合验证)。GitHub 工程闭环、迁移和真实端到端验收仍在实施，尚未达到 v1.0 完成定义。

## 开发入口

- **换 Harness 接手请先读[接续交接](docs/project/Continuation_Handoff.md)**：最新事实、归档源码、脱敏证据与必须停住的事项。

- [实现交接](docs/project/Implementation_Handoff.md) 提供启动步骤、职责分工与里程碑。
- [需求规格](docs/project/Multi_Agent_Delivery_Requirements.md) 定义产品范围、行为和验收条件。
- [系统设计](docs/project/Multi_Agent_Delivery_Design.md) 定义组件、状态协议、工程门禁与恢复策略。
- [开发规则](AGENTS.md) 说明在本仓库工作的约定。
