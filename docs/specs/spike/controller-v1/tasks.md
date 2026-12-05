---
summary: 保留 CoCo v1.0 切片的 T001-T008 任务状态及已核验的演示仓、CI、Review 与回归测试历史证据。
read_when:
  - 回查 controller-v1 各阶段任务完成情况与既有测试/CI/演示仓证据
  - 核对历史归档提交、NFR 量测结果或待闭合的演示仓项
---

# 实施任务

2026-12-02 换 Harness 的最新现场、未验归档和待批准事项见[接续交接](../../../project/Continuation_Handoff.md)；本清单保留各切片既有证据。

- [x] T001 核对现有实现与授权；建立独立 Oracle 并由 Leader 复核。
- [ ] T002 M0：记录实际 Harness/资源/项目 profile/GitHub Review 能力及人工待办。
- [ ] T003 M1：持久状态、对象、配置/迁移、调度/启动协议、规格门禁和检查点。
- [ ] T004 M2：daemon/CLI/MCP、Runner、角色 Skill、会话/Inbox。
- [ ] T005 M3：GitHub 身份、独立 PR、证据与 Candidate/报告。
- [ ] T006 M4：反馈/验收、同字节发布、迁移与恢复。
- [ ] T007 固定版本独立验证、文档和实际交付证据；等待人工验收。
- [ ] T008 独立 Test 补充 Desktop 合同；Codex Desktop、DSH Desktop 分别完成微型软件交付与证据核验。

并行写入使用独立 Worktree。资源模块、规格模块和核心分别拥有文件；独立 Tester 不改生产代码。所有模拟与真实外部验证分开记录。

[Codex 演示仓](https://github.com/AMindFlow/CoCo-demo-codex/pulls)和 [DSH 演示仓](https://github.com/AMindFlow/CoCo-demo-dsh/pulls)已独立核验保护，均由 Develop/Test 角色 App 推送独立分支并创建 PR。启用 Actions 后，角色 App 分别重开原 PR 并触发原生 `pull_request` CI。两仓 Develop PR 均在 Linux 和 macOS 通过；初始 Test PR 对 stub 的验证均按预期失败，后继状态见下文。

Codex 的 VerificationSet 已取得实际观察 `PASS`。Controller 经暂停、配置采用和恢复流程启用获准的用户触发，在当前提交的 CI 通过后由 `secretpot` [发表 Review 请求](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7299625419)，观察到服务由运行中进入完成，并自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-codex/pull/1#issuecomment-7297161630)。Develop 的 CI 与 Review 均为 `PASS`；Test 保留原 `FAIL / EXPECTED_PENDING_IMPLEMENTATION`。原 Test 任务已在运行时 `585291c` 续接最新 phase；独立 Codex Test 执行产生提交 `6969568a63b166d6402f60e34a83f8881ff0c8b4`，新环境安装后的 6 项测试通过，Controller 已接收结果并确认执行结束。向原 PR #2 的推送超时，当前远端仍为旧 head；原作业保持 `UNKNOWN`，只读对账未结清。一次受控恢复方案已独立复核，等待用户对该次补偿推送的明确批准，尚未重推。

DSH 验收运行时 `757cfbb` 已完成获批的后继续接，固定验证提交 `f33067c` 的[组合 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46590206510)由 Controller 核验为 `PASS`，原操作及历次作业均已对账，批准和尝试历史保留。项目通过暂停、策略采用和恢复流程启用受限用户触发，Controller 在当前 CI 通过后[发表请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7303009120)，自动采纳[同一完整提交的无发现摘要](https://github.com/AMindFlow/CoCo-demo-dsh/pull/1#issuecomment-7300229299)。Develop 的 CI 与 Review 均为 `PASS`。

DSH Develop PR #1 已按用户的精确批准通过原生 Merge Queue 合入 `phase/delivery`。实际提交 `38853a00f062ff972eeb32b15fead0ea43c248e4` 的两个父提交对应获批基线与 Develop head，[合并组 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46592606428)及 Integrate App 门禁通过，Controller 已对账为 `MERGED`。DSH Desktop 已按用户通知恢复，原 Qwen3.8-Flash Leader 经 `585291c` 运行时续接原 Test 任务，并派真实 GPT-6 Luna/high 子 Agent。独立安装后的 6 项黑盒测试及 CLI 用例通过，双父同步提交 `23122d119863531ca2093b652ba0db204c58530e` 已由 Test App 更新原 PR #2。Controller 核验[当前 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46629787319)通过并去 draft，随后以获准用户发出一次[短 Review 请求](https://github.com/AMindFlow/CoCo-demo-dsh/pull/2#issuecomment-7308923813)，Controller 已采纳同一完整提交的可信无发现摘要为 `PASS`。最新组合 `d586cc015fe58237f056bdd27a001c65e868d041` 的[CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46634005579)与实际 checkout 证据也已采纳为 `PASS`；独立会话复核当前 PR、phase、保护和组合绑定。Test PR #2 已按用户的精确批准通过原生队列合入 phase，实际提交 `5e0ff1b43fbe5478252cc1127ddef6e4fa22c4f8` 的父提交为获批 `38853a0…` 与 `23122d1…`。[合并组 CI](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46638387461)、实际 checkout 和 Integrate 门禁均通过，Controller 已对账为 `MERGED`，Test 任务为 `DONE`；独立只读会话核验远端父提交、tree、phase 指向及检查来源一致。main 晋升和发布另行确认。

三仓单仓用户凭据已补齐；受限用户触发沿用已批准的兼容方案。独立保护读取 App 已核验，Integrate 的 Checks 与 Merge queues 写权限及逐仓缩小的令牌已核验。Codex Develop PR #1 已按批准通过原生队列合入 `phase/delivery`，实际提交为 `005e6fface542463dc669beaa0db3eb044d56337`。该提交的[合并组 CI](https://github.com/AMindFlow/CoCo-demo-codex/actions/runs/46582540894)和 Integrate App 门禁通过，Controller 已对账为 `MERGED`；独立只读核验确认 PR、父提交、tree、检查来源和 phase 指向一致，main 仍为原基线。稳定 Bot 身份映射及队列合同集成验证 19 项通过。Test PR、main 晋升和发布不在该批准范围。

CoCo 的集成提交 `679be6f` 的 Candidate 完整比较门禁相关回归通过 65 项测试及 2 个子用例；覆盖专用 PR、只读恢复、完整 B→C 比较和旧 Candidate 缺证明时阻止新增晋升/发布。独立验证来自 `/root/promotion_oracle` 的隔离会话与旧版失败对照。真实 Candidate Review 尚待验收。

DSH Linux Runner 已采用每次 attempt 的专用交换目录。独立测试使用实际 bubblewrap 和固定 DSH CLI，覆盖资源失败、fallback、私有临时目录及结果采纳与清理。固定提交 `04dceb4` 的[完整 CI](https://github.com/AMindFlow/CoCo/actions/runs/46640157569)通过：Linux 457 项及 15 项跳过、macOS 459 项及 13 项跳过，两侧各 52 个子用例；两侧构建与实际 checkout 汇总证据也已通过。旧版同测试对照按预期失败。macOS CLI 的 coalition 退出证明修复已集成；独立安装包验证 7 项通过，旧版同测试 7 项失败。普通 editable pytest 入口会自行构建并安装当前 wheel。取消和持久时限届满后的脱组后代主动终止已实现；独立真机 12 项通过，根集成连同恢复状态共 25 项通过。原始退出回执缺失的同 boot 恢复已补齐：独立真机固定候选 `dc60cbe` 共 15 项通过，旧版新增 3 项按预期失败。测试在确认 wrapper 已退出后移走其回执，覆盖取消、原时限届满和自然提前结束；未实际触发 wrapper 崩溃。可靠零成员证明后才释放容量，缺业务结果时记录 `LOST` 且只允许显式重试，不捏造退出码；根集成覆盖 macOS、调度、变更与交接的 49 项检查通过。跨开机已持久零成员证明的重放已整合；独立基线行为失败，固定候选四项通过，根集成33项通过、另1项缺CLI的setup错误补装后单项通过。测试模拟boot切换，未真实重启；无证明仍保额。

AC-010 固定格式解析、Schema 与平台配置参考已实现。按用户纠正，今后任务和 Candidate 都只发送 `@codex review` 与操作标记，固定 Prompt 由用户在 Codex Desktop 配置；历史长正文只读对账，不能再次发送。该纠正独立回归 59 项、根集成相关回归 71 项通过。`82b882c` 的[真实服务回执](https://github.com/AMindFlow/CoCo/pull/1#issuecomment-7308780208)给出无重大问题的人类可读结论，但未产生约定机器块，摘要发现标志为 null；格式、来源关联和单轮裁定仍未完成，结构化模式继续阻断放行。`2de92ea` 在当前 CI 通过后仅发送[短请求](https://github.com/AMindFlow/CoCo/pull/1#issuecomment-7309506594)，可信摘要现为同完整提交 completed 且两项发现标志均 false；独立全分页两次观察稳定，但三类来源仍无服务产出的 CoCo 结构化报告。该现象不证明平台 Prompt 配置是否生效，后续不在评论附加 Prompt。整体不得以人类可读结论、受控 Provider 或局部测试代替真实端到端验收。

[策略修订与阶段切换](design.md#策略修订与阶段切换)已获用户批准并实现，独立 Test 的本地合同通过。验证使用实际 CLI、daemon、Git 和加密交接；GitHub 保护、发布及 Native Worker 事实使用受控替身，真实远端阶段切换待验收。固定版本的完整 CI 见 [CoCo PR #1](https://github.com/AMindFlow/CoCo/pull/1)。整体仍为 `approved / in_progress`。

AT-33 的只读恢复及交权源状态已补齐旧 GitHub 凭据可能仍有效的边界提示，独立真实 CLI 原版 2 项失败、修复版相关 14 项通过。便携计划交接已补齐预配 Ed25519 公钥、源端先交权再签名冻结快照、目标重新读取 GitHub 后原子接管。独立固定测试在原版 4 项按预期失败，候选 `05062e6` 的 10 项检查通过；根集成 `7129ba3` 的交接与恢复 29 项检查通过。测试使用隔离私有 home、真实 CLI/daemon/Git 和受控 GitHub 响应，关闭源 daemon 并隔离其原目录，覆盖错目标、签名伪造、远端漂移、崩溃重导与接管竞争。导入前确定校验失败记录 `FAILED`，可能已提交仍保留 `UNKNOWN`。真实双物理设备及其 GitHub 交接尚未验收。

NFR-01 的可选量测已实现并独立、根集成各4项通过。根满载20项目/100任务、每项100个串行socket请求的p95：submit 1.091ms、status 0.291ms、inbox 0.273ms；三类长操作在工作未完成时返回句柄。NFR-02常规写事务p95 0.791ms；已补充 GitHub 请求、进程退出、native 启动及审批等待的受控边界检查，根集成11项通过。模型与人工输入使用生命周期夹具；[测量方法与原始数值](evidence/local-runtime-20261202.json)。命令：`python -m pytest -q -s tests/measure_local_performance.py --tb=short`，默认CI不收集。

用户 CLI Worker [接入样例](../../../../examples/cli-worker/README.md)已实现，沿用现有 Context/Result 和显式 argv；独立安装包正负用例通过，根整合连同 DSH 入口及协议检查11项通过。验证真实本地 `tr` 输出、结果对象、凭据环境边界及失败不自动轮换；未调用第三方模型。[固定版本与范围](evidence/local-runtime-20261202.json)。

NFR-07 首次数据库 v1→v2 的备份前置已补齐，三个入口及故障、并发、重放由独立旧版5例失败和候选24项通过验证，根整合7项通过。实际运行库未升级；已补同一私有环境从旧 wheel 换装当前 wheel 的真实安装升级，基线及规格 CAS、资源原字节不变，根整合连同共用夹具4项通过。[固定提交与边界](evidence/local-runtime-20261202.json)。

NFR-08 持续提交时的一致导出已补验，根恢复用例10项通过；两个演示部署的 SQLite/WAL 均只读确认为本机文件。AT-55 已修复同一实例中大小写路径别名绕过迁移锁的问题，独立旧版确定复现、候选及根整合各15项与8个子用例通过。CI 已按 `pyproject.toml` 补齐构建依赖；`da5894b` 双平台全套通过：Linux 469项、20跳过，macOS 476项、13跳过，两侧各52个子用例，构建及checkout证据通过。[版本与限制](evidence/local-runtime-20261202.json)。

AT-27 已补真实 daemon 在远端草稿提交后、回执前骤停的隔离验证，相关10项通过；同一请求不重写，只读对账收束同一Release ID。远端为持久替身。[固定版本与边界](evidence/local-runtime-20261202.json)。恢复 Skill 默认入口已改为 Leader 先读受预算限制的摘要，再按需详查；独立静态复核完成，真实模型遵循未验。

`da5894b` 在当前 CI 后发出短 Review 请求，可信服务完成并新增资源失败恢复 P1、可选 Oracle 派发 P2，未产出结构化报告。两项代码修复已完成：执行临时失败有限冷却、operator精确持久解除；按任务冻结Profile决定Oracle前置且保留Issue约束。独立旧版失败对照及根整合53项、8个子用例通过，新提交仍须CI与Review。用户已批准同机重启新停止证的实现与隔离测试，合同已登记，尚未声明实现或物理验收通过。[审阅与固定验证](evidence/local-runtime-20261202.json)。
