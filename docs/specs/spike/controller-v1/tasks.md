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

Codex 的 VerificationSet 已取得实际观察 `PASS`。Controller 经暂停、配置采用和恢复流程启用获准的用户触发，在当前提交的 CI 通过后由 `secretpot` [发表 Review 请求](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7299625419)，观察到服务由运行中进入完成，并自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7297161630)。Develop 的 CI 与 Review 均为 `PASS`；Test 保留 `FAIL / EXPECTED_PENDING_IMPLEMENTATION`。历史记录和升级前快照保留，尚未合并或发布。

DSH 验收运行时已升级至 `bd91a6c`，四条有确定证据的旧派发前失败已收束。宿主 Leader 已用获准单仓用户凭据在 CI 后[发表请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300223580)，服务返回[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300229299)；项目尚未采用相应策略，不能宣称 Controller Review 通过。VerificationSet 一次仅创建续接的独立合同和集成复验均为 7 项通过。真实续接已执行，Git 退出失败，原 ref 仍未确认，保留 `UNKNOWN`。该次批准已消费，不再重推；原运行环境、快照和账本保留。

三仓单仓用户凭据已补齐；受限用户触发沿用已批准的兼容方案。独立保护读取 App 已核验，Integrate 的 Checks 与 Merge queues 写权限及逐仓缩小的令牌已核验。Codex Develop PR #1 的指定提交合入 `phase/delivery` 已获批准。直接 GraphQL 入队的独立与集成合同 18 项通过，真实条目已建立，合并组 `005e6ff` 的 [CI 已通过](https://github.com/AMindFlow/CoCo-demo-codex/actions/runs/46582540894)。Controller 尚因 REST 与 GraphQL 的 Bot 登录名表示差异保留未知状态；稳定身份映射待验证，未合并。Test PR、main 晋升和发布不在该批准范围。

CoCo 提交 `815aae0` 的完整 CI 已通过（Linux 334 项；macOS 330 项、4 项跳过，均含 50 个子用例），并在 CI 后[请求审阅](https://github.com/AMindFlow/CoCo/pull/1#issuecomment-7300986714)。该次发现的退休任务阻止 Candidate 冻结问题已修复，独立旧版预期失败与修复版通过均已验证。提交 `71c7a05` 的[完整 CI](https://github.com/AMindFlow/CoCo/actions/runs/46582206863)中 macOS 通过，Linux 的新恢复测试缺少隔离 Git 提交身份；该 fixture 已修复，并在禁用全局 Git 配置后通过 7 项定向合同，完整 CI 待新提交重验。含发现的结果解析、最终 Candidate 的 Review 覆盖和真实发布仍未完成；不得以无发现切片通过代替整体验收。

[策略修订与阶段切换](design.md#策略修订与阶段切换)已获用户批准并实现，独立 Test 的本地合同通过。验证使用实际 CLI、daemon、Git 和加密交接；GitHub 保护、发布及 Native Worker 事实使用受控替身，真实远端阶段切换待验收。固定版本的完整 CI 见 [CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)。整体仍为 `approved / in_progress`。
