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

Codex 的 VerificationSet 已取得实际观察 `PASS`。Controller 经暂停、配置采用和恢复流程启用获准的用户触发，在当前提交的 CI 通过后由 `secretpot` [发表 Review 请求](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7299625419)，观察到服务由运行中进入完成，并自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7297161630)。Develop 的 CI 与 Review 均为 `PASS`；Test 保留原 `FAIL / EXPECTED_PENDING_IMPLEMENTATION`。原 Test 任务已在运行时 `585291c` 续接最新 phase；独立 Codex Test 执行产生提交 `6969568a63b166d6402f60e34a83f8881ff0c8b4`，新环境安装后的 6 项测试通过，Controller 已接收结果并确认执行结束。向原 PR #2 的推送超时，当前远端仍为旧 head；原作业保持 `UNKNOWN`，只读对账未结清。恢复方案正在准备，尚未重推。

DSH 验收运行时 `757cfbb` 已完成获批的后继续接，固定验证提交 `f33067c` 的[组合 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46590206510)由 Controller 核验为 `PASS`，原操作及历次作业均已对账，批准和尝试历史保留。项目通过暂停、策略采用和恢复流程启用受限用户触发，Controller 在当前 CI 通过后[发表请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7303009120)，自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300229299)。Develop 的 CI 与 Review 均为 `PASS`。

DSH Develop PR #1 已按用户的精确批准通过原生 Merge Queue 合入 `phase/delivery`。实际提交 `38853a00f062ff972eeb32b15fead0ea43c248e4` 的两个父提交对应获批基线与 Develop head，[合并组 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46592606428)及 Integrate App 门禁通过，Controller 已对账为 `MERGED`。DSH Desktop 按用户要求暂停，Test PR 的后继执行待用户方便解锁后继续；独立的 DSH CLI 产品修复与隔离测试继续。Test 合并、main 晋升和发布另行确认。

三仓单仓用户凭据已补齐；受限用户触发沿用已批准的兼容方案。独立保护读取 App 已核验，Integrate 的 Checks 与 Merge queues 写权限及逐仓缩小的令牌已核验。Codex Develop PR #1 已按批准通过原生队列合入 `phase/delivery`，实际提交为 `005e6fface542463dc669beaa0db3eb044d56337`。该提交的[合并组 CI](https://github.com/AMindFlow/CoCo-demo-codex/actions/runs/46582540894)和 Integrate App 门禁通过，Controller 已对账为 `MERGED`；独立只读核验确认 PR、父提交、tree、检查来源和 phase 指向一致，main 仍为原基线。稳定 Bot 身份映射及队列合同集成验证 19 项通过。Test PR、main 晋升和发布不在该批准范围。

CoCo 的集成提交 `679be6f` 的 Candidate 完整比较门禁相关回归通过 65 项测试及 2 个子用例；覆盖专用 PR、只读恢复、完整 B→C 比较和旧 Candidate 缺证明时阻止新增晋升/发布。独立验证来自 `/root/promotion_oracle` 的隔离会话与旧版失败对照。真实 Candidate Review 尚待验收。

DSH Linux Runner 已采用每次 attempt 的专用交换目录。独立测试保留实际 bubblewrap 参数、私有临时目录、结果采纳与清理断言；本地无网 DSH CLI 已验证假 Provider 连通、资源失败分类和 fallback 结果回写，未把 Landlock smoke 当作 bubblewrap 验收。`978aabc` 的[CI](https://github.com/AMindFlow/CoCo/actions/runs/46616977491)中，Linux 的 6 项 DSH 夹具配置失败已定位并修正，其余 445 项及 52 个子用例通过；macOS 因 hosted runner 未获取而取消，未执行测试。新提交仍须完整 CI 与当前 Review。

AC-010 固定格式解析、权威 Schema、随包提示词及固定 Prompt 请求已实现。独立安装 wheel 后解析合同 33 项通过；请求接入与原文对账相关独立回归 58 项通过，根集成含策略边界的回归 31 项通过。真实服务格式、来源关联和单轮裁定仍待完成；结构化模式暂阻断放行。Codex Bot 与 App 身份映射已从实际 GitHub 对象核对，同一原生 Review 的完整报告可作为完成载体，但仍须真实探针证明。整体不得以无发现 Review、受控 Provider 或本地测试代替真实端到端验收。

[策略修订与阶段切换](design.md#策略修订与阶段切换)已获用户批准并实现，独立 Test 的本地合同通过。验证使用实际 CLI、daemon、Git 和加密交接；GitHub 保护、发布及 Native Worker 事实使用受控替身，真实远端阶段切换待验收。固定版本的完整 CI 见 [CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)。整体仍为 `approved / in_progress`。
