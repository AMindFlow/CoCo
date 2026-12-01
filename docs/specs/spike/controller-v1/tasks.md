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

Codex 的 VerificationSet 已取得实际观察 `PASS`。Controller 经暂停、配置采用和恢复流程启用获准的用户触发，在当前提交的 CI 通过后由 `secretpot` [发表 Review 请求](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7299625419)，观察到服务由运行中进入完成，并自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7297161630)。Develop 的 CI 与 Review 均为 `PASS`；Test 保留原 `FAIL / EXPECTED_PENDING_IMPLEMENTATION`。更新原 Test 任务到最新 phase 并继续使用原 PR 的执行路径尚待补齐，历史记录和升级前快照保留。

DSH 验收运行时已升级至 `4096635`，显式本机 Git HTTPS 代理已通过角色 App 的只读连通验证，相关集成回归 38 项及 2 个子用例通过。宿主 Leader 已用获准单仓用户凭据在 CI 后[发表请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300223580)，服务返回[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300229299)；项目尚未采用相应策略，不能宣称 Controller Review 通过。首次获批续接已执行，Git 退出失败，原 ref 仍未确认，保留 `UNKNOWN` 和已消费决定。用户已另行批准经代理再一次仅创建续接，追加尝试记录正在实现；尚未执行这次新写入。原运行环境、配置、数据库快照和账本保留。

三仓单仓用户凭据已补齐；受限用户触发沿用已批准的兼容方案。独立保护读取 App 已核验，Integrate 的 Checks 与 Merge queues 写权限及逐仓缩小的令牌已核验。Codex Develop PR #1 已按批准通过原生队列合入 `phase/delivery`，实际提交为 `005e6fface542463dc669beaa0db3eb044d56337`。该提交的[合并组 CI](https://github.com/AMindFlow/CoCo-demo-codex/actions/runs/46582540894)和 Integrate App 门禁通过，Controller 已对账为 `MERGED`；独立只读核验确认 PR、父提交、tree、检查来源和 phase 指向一致，main 仍为原基线。稳定 Bot 身份映射及队列合同集成验证 19 项通过。Test PR、main 晋升和发布不在该批准范围。

CoCo 提交 `ff7b89d` 的[完整 CI](https://github.com/AMindFlow/CoCo/actions/runs/46584072971)已通过 Linux、macOS 和证据汇总，并在 CI 后[请求该提交的审阅](https://github.com/AMindFlow/CoCo/pull/1#issuecomment-7302131631)。该次 Review 的晋升只读作业误留 `UNKNOWN` 问题已修复：独立测试在旧版复现 4 项失败，修复后通过，集成相关回归 21 项通过；真实外部写入不确定性仍保留。官方 DSH CLI 的 Linux 分类与批准链回退使用受控 Provider 独立验证，集成复验 13 项通过；不代表真实模型推理。新提交仍需完整 CI 和 Review。含发现的结果解析、最终 Candidate 的 Review 覆盖和真实发布仍未完成；不得以无发现切片通过代替整体验收。

[策略修订与阶段切换](design.md#策略修订与阶段切换)已获用户批准并实现，独立 Test 的本地合同通过。验证使用实际 CLI、daemon、Git 和加密交接；GitHub 保护、发布及 Native Worker 事实使用受控替身，真实远端阶段切换待验收。固定版本的完整 CI 见 [CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)。整体仍为 `approved / in_progress`。
