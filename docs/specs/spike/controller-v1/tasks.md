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

[Codex 演示仓](https://github.com/AMindFlow/CoCo-demo-codex/pulls)和 [DSH 演示仓](https://github.com/AMindFlow/CoCo-demo-dsh/pulls)已独立核验保护，均由 Develop/Test 角色 App 推送独立分支并创建 PR。启用 Actions 后，角色 App 分别重开原 PR 并触发原生 `pull_request` CI。两仓 Develop PR 均在 Linux 和 macOS 通过，Test PR 均在两平台因尚缺实现而按预期失败。

Codex 验收运行时已通过独立 venv 升级至 `ee2bc08`，旧运行时和作业记录均保留。Controller 已采纳 Develop PR 的 `PASS` 与 Test PR 的 `FAIL / EXPECTED_PENDING_IMPLEMENTATION`。Codex 的 VerificationSet 已取得 `b888789` 运行时的实际观察 `PASS`。[Develop 的 Review 请求](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7297042509)已发出，等待服务完成证据。

DSH 验收运行时已升级至 `ee2bc08`，Controller 已采纳 Develop PR 的 `PASS` 和 Test PR 的 `FAIL`。[Develop App 的 Review 请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7297150689)已发出，等待服务完成证据。其 VerificationSet 只读对账未确认远端 ref，原推送结果仍为 `UNKNOWN`，未重推。Integrate 安装仍缺 Checks 写权限，待用户调整。真实合并与发布待分别授权和验证。

普通账号对照在固定 PR head 上获得机器完成摘要。两个角色 App 请求均未观察到服务接收或完成，App Review 门禁仍阻塞。

[策略修订与阶段切换](design.md#策略修订与阶段切换)已获用户批准并实现，独立 Test 的本地合同通过。验证使用实际 CLI、daemon、Git 和加密交接；GitHub 保护、发布及 Native Worker 事实使用受控替身，真实远端阶段切换待验收。固定版本的完整 CI 见 [CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)。整体仍为 `approved / in_progress`。
