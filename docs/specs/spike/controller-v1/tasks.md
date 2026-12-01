# 实施任务

- [x] T001 核对现有实现与授权；建立独立 Oracle 并由 Leader 复核。
- [ ] T002 M0：记录实际 Harness/资源/项目 profile/GitHub Review 能力及人工待办。
- [ ] T003 M1：持久状态、对象、配置/迁移、调度/启动协议、规格门禁和检查点。
- [ ] T004 M2：daemon/CLI/MCP、Runner、角色 Skill、会话/Inbox。
- [ ] T005 M3：GitHub 身份、独立 PR、证据与 Candidate/报告。
- [ ] T006 M4：反馈/验收、同字节发布、迁移与恢复。
- [ ] T007 固定版本独立验证、文档和实际交付证据；等待人工验收。
- [ ] T008 独立 Test 补充 Desktop 合同；Codex Desktop、DSH Desktop 分别完成微型软件交付与证据核验。

并行写入使用独立 Worktree。资源模块、规格模块和核心分别拥有文件；独立 Tester 不改生产代码。所有模拟与真实外部验证分开记录。

[Codex 演示仓](https://github.com/AMindFlow/CoCo-demo-codex/pulls)和 [DSH 演示仓](https://github.com/AMindFlow/CoCo-demo-dsh/pulls)已独立核验保护，均由 Develop/Test 角色 App 推送独立分支并创建 PR。Leader 的 Checks 读权限和 Integrate 的 Workflows 写权限已生效。Integrate 安装仍缺 Checks 写权限，待用户调整。

两端验收运行时固定为 `54591d5`。Codex 的 VerificationSet 已推送，手动触发的组合 CI 已通过。冻结运行时仍因归档下载 HTTP 415 无法采纳证据，开发分支的 `b44f9a7` 已修正下载路径。[CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)

DSH 的 VerificationSet 已做只读对账，尚未确认远端 ref，原推送结果仍为 `UNKNOWN`。两仓仍缺满足门禁的 PR 事件 CI 和已完成的 Review 证据。真实合并与发布待分别授权和验证。
