---
summary: 向其他 Harness 交接 CoCo 的已验基线、未完工作、授权边界及可执行入口。
read_when:
  - 从新的 Harness 或会话接手 CoCo
  - 恢复暂停的实现或核对待批准交付
---

# CoCo 接续交接（2026-12-02）

> **历史快照说明**：自 `docs/adopt-managit` 治理迁移起，持续性的跨会话交接已迁至主线 [docs/.agent/handoff.md](../.agent/handoff.md) 与分支 `docs/.agent/handoffs/`，阶段基线见 [current-state.md](current-state.md)；本文件作为 2026-12-02 换宿主现场与授权边界的历史快照只读保留，不再叠加新进度。

本文件保留换宿主时的交接快照；项目仍为 `approved / in_progress`，不是产品完成报告。2026-12-02 用户通知 Codex 额度重置并明确恢复开发；DSH Desktop 因 Mac 锁屏暂不操作，先推进其他部分。可拆卸、用户可扩展 Harness 的方向仍有效，源码及证据归档保留。没有新 main 合并、tag、Release、保护或权限变更授权；未知外部写入只读对账。

## 新 Harness 启动提示词

```text
接手 AMindFlow/CoCo。先取得 feature/controller-v1，阅读 AGENTS.md、
docs/project/Continuation_Handoff.md 和其中路由的材料。
先核对实际 Git、远端 PR、Controller 作业与凭据可用性；不把归档分支当已验版本。
保持 Skill + Controller + CLI/MCP 的宿主中立性；后续把厂商适配做成可拆卸、用户可扩展的边界。
本次交接未实现这个新方向，先制定必要的规格/Oracle，不直接扩大为所有第三方产品适配。
优先收束 DSH Candidate、处置 Codex UNKNOWN 的待批准恢复、完成跨 boot 独立验证与验收缺口。
不要自动合并、发布、改保护；不要重放已消费的单次批准；不要绕过结构化 Review 门禁。
Review 只发 @codex review 与 marker，固定 Prompt 由用户配置，不再贴 Prompt。
当前工作尚未完成。按本文的可继续/待验证/必须停住边界执行并报告真实证据。
```

远端 `main` 仍是 `6e0c55912ced9e658480e749fce981a1451d932e`，不能从 main 假设已有实现。安装入口是[本地运行](Local_Runtime.md)。在新目录取得开发分支，或对已有工作区先检查改动，不能强制切换覆盖。

```sh
git clone --branch feature/controller-v1 https://github.com/AMindFlow/CoCo.git
cd CoCo
git status --short
```

## 事实与资料入口

- [需求规格](Multi_Agent_Delivery_Requirements.md)、[系统设计](Multi_Agent_Delivery_Design.md)、[实施交接](Implementation_Handoff.md)是 v1.0 基线。
- [Spec 与批准](../specs/spike/controller-v1/spec.md)、[验证合同](../specs/spike/controller-v1/design.md)、[任务与既有证据](../specs/spike/controller-v1/tasks.md)。Material 工作遵循 [SDD](../workflow/sdd.md) 和[独立验证](../.agent/conventions/validation.md)。
- 主开发 [PR #1](https://github.com/AMindFlow/CoCo/pull/1) 保持 draft。最近完整 CI 通过的提交是 `c454ad8c780793f095c3f7e1978612162de9b1a8`，覆盖跨 boot 正零证重放；后续 CLI 适配与等待边界改动另验。
- [最近完整 CI](https://github.com/AMindFlow/CoCo/actions/runs/46802184486)的 Linux、macOS 测试及 wheel、checkout producer 成功。[原交接时 CI 快照](handoff/2026-12-02/integrated-ci.json)保留旧固定版本证据。
- [源码保全清单](handoff/2026-12-02/repository-inventory.json)逐工作区记录原 HEAD、分支、未提交文件快照及远端归档 ref。`archive/handoff-20261202/*` 只是保全，不是推荐合并；旧测试变体常已被后继取代，先检查 PR 历史和 `cherry-pick -x` 来源。
- [证据目录](handoff/2026-12-02/README.md)包含脱敏原始测试输出、真实 GitHub 只读交接、DSH 候选字节及摘要。私密状态和本地绝对路径清单由用户单独保留，不上传凭据或 SQLite。

## 用户已确认的新方向与设计建议

**已确认方向**：保留 Skill + Controller + CLI/MCP 的宿主中立性；特定 Harness 的依赖、调用与协议适配应可拆卸，并允许正式投产后由用户扩展。换 Leader 不应重写 Controller 的交付逻辑。不是现在实现所有第三方产品的授权。

现状：D.8 / C.5 已有 generic native / CLI 路径，`harness` 不是 Codex/DSH 白名单。native 的 tool/arguments/handle 仍由 Leader/Host 调用与回报；原生 subagent 存在不证明 wait/cancel/终止/恢复全部可用。显式执行时限目前仅 managed CLI。MCP 当前 stdio，本地 IPC 是 Unix socket；GUI 要有实际连接能力或桥接，不能宣称任意聊天 GUI 即插即用。活动 native 句柄不得无证据跨宿主或跨设备接续。

DSH 固定版本识别、事件协议、错误分类及目录参数已集中到 `controller/dsh_headless.py`，静态选择入口为 `cli_protocol.py`；交换目录、凭据和整树证明仍由 Runner 管理。GitHub 审阅触发/解析含 Codex 专用逻辑（`adapters/github.py`、`codex_review.py`）。执行 Harness 与审阅服务应分开；换 Leader 不必同时换 Review 服务。

[用户 CLI Worker 样例](../../examples/cli-worker/README.md)复用现有 Context/Result、显式 argv 和本机 CLI，不加载第三方 Controller 模块。专用协议扩展和第三种 Harness 的真实交付仍待后继验证；资源标签不证明实际调用的模型。新接口与验收先按现行 SDD 确定，不能把样例当真实 Harness 已通过。

## 当前结果与下一步

| 工作 | 当前事实 | 接手动作与界限 |
| --- | --- | --- |
| Controller 与角色流程 | CLI/MCP、持久状态、资源与规格、独立 PR、CI/Review、Candidate/发布门禁及恢复已有实现 | 从已验代码继续，仍须逐项核对 MUST/NFR；接口存在不等于真实端到端通过 |
| 便携计划交接 | 源端先交权再签名，目标预配公钥、重读 GitHub 后原子接管。独立候选 10 项、根集成 29 项通过；真实 GitHub 只读双 home 接管通过 | 两个 home 在同一 Mac；物理双设备、网络分区仍未验。旧凭据可能继续有效，不得声称 epoch 撤销 token |
| macOS 同 boot | 独占 coalition、取消/超时、缺 wrapper 原回执后收束已整合 | 已证零成员才放额；缺业务结果记 LOST、仅显式重试，不制造退出码 |
| macOS 跨 boot | 候选 `e8e97e9` 与独立测试 `608ff8e` 已整合为 `76700a1`、`35ca418`。旧版有效证明恢复为 SUSPECT，固定候选四项独立检查通过 | 覆盖原结果保留、内部一致但 epoch 错绑、缺证明及缺 raw→LOST；测试模拟 boot 切换，未重启机器。整合回归33项通过、1项补齐CLI后单独通过；无零证的重启恢复仍未实现 |
| DSH 演示 | Develop #1、Test #2 已按各自批准经原生队列合入 phase=`5e0ff1b43fbe5478252cc1127ddef6e4fa22c4f8`；main 仍 `e43da35a52434a1aed6805c98370e72f9248ee63` | [Candidate PR #3](https://github.com/AMindFlow/CoCo-demo-dsh/pull/3)精确 B→G，可信普通 Review 同 G 通过；继续下面的冻结准备，不合入 main |
| Codex 演示 | Develop 已合入 phase=`005e6fface542463dc669beaa0db3eb044d56337`。Test 期望提交 `6969568a63b166d6402f60e34a83f8881ff0c8b4` 本地安装 6 项通过 | [PR #2](https://github.com/AMindFlow/CoCo-demo-codex/pull/2)仍 draft/open，远端旧 head=`786f5f69eefe1e485baa8cf3fd54f2eaab558ab7`。push job/outbox UNKNOWN；一次补偿推送待用户批准，**禁止重推** |
| AC-010 | 固定格式解析、短触发及结构化阻断已实现；真实同轮来源关联、处置与正向放行尚未完成。真实短触发取得普通可信无发现摘要，未取得服务生成的 CoCo JSON 块 | 结构化模式继续阻断。待用户说明固定 Prompt 配置页面/字段，核验服务能力；不能再次把 Prompt 贴到评论或伪造报告 |
| NFR 与最终交付 | 未完成完整验收 | NFR-01负载和NFR-02常规写事务量测已通过，见[当前证据](../specs/spike/controller-v1/evidence/local-runtime-20261202.json)；NFR-02受控外部等待边界已验，真实模型和人工输入未由该夹具覆盖；跨 boot 无零证路径、休眠/断网/双设备、非原生队列原子保护适配、真实签名安装等未闭合。Windows daemon 未验；最终范围依需求支持矩阵，不能自动扩大平台 |

跨 boot 候选只重放已 fsync 的有效零成员证明，绑定 authority/home/project/run/epoch/attempt；不访问旧 boot 的 CID/PID/launchd label。旧记录无新 binding 只保留 same-boot 兼容；无证明仍 SUSPECT。它不是完整重启恢复。开发者成功环境说明仅作线索：已有 setuptools 的 Python 3.12 venv、`PIP_NO_INDEX=1 PIP_NO_BUILD_ISOLATION=0`；该环境取值 0 曾成功；应核对实际 pip 行为，不把 setup 失败报成 EXPECTED_RED。

## DSH Candidate 可继续的具体准备

1. 保持候选 G 与 main B，重新读取当前远端后再操作。运行时固定 `dbeec4f`；独立核验截至交接：project revision 7，effective `policy.github.contract_ref` 为空，仅有 `candidate_review`，没有 report 或 Candidate，build-input/wheel 尚未入 CAS。
2. 从本端原已批准需求和 Oracle/Contract 查找权威对象。先核对已有批准是否覆盖该笔准确 policy 采用；`project.policy.apply` 需要对应当前 revision、完整替换 policy、受影响任务及实际用户原话的有效 `decision_ref`，没有就停在准备并提交具体差异给用户。新增要求/AC 必须先批准，不得补造合同或挪用 Codex 端产物。
3. [构建安装 run 46641375489](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46641375489)成功。wheel artifact `15484054494`、build-input `15484722697`。待验收 wheel SHA256=`0bf8deb27b764cc632650461b356b3990453bae5fcd79529eeff1f9faacfe918`；[保存字节](handoff/2026-12-02/coco_add_fixture-0.0.0-py3-none-any.whl)与[构建清单](handoff/2026-12-02/build-input.json)已校验。它不是本地 AC007 另一次构建的 `05cf99eb…` wheel，不能混用。
4. [集成 CI 46642360257](https://github.com/AMindFlow/CoCo-demo-dsh/actions/runs/46642360257)实际 checkout 同 G；Review [触发](https://github.com/AMindFlow/CoCo-demo-dsh/pull/3#issuecomment-7310632809)和[完成摘要](https://github.com/AMindFlow/CoCo-demo-dsh/pull/3#issuecomment-7310638195)已核验。[精确清单](handoff/2026-12-02/remote-delivery.json)含 run/attempt/check/artifact/App/摘要。
5. 依公开接口完成 `artifacts.fetch`、`report.submit`、`candidate.freeze`，这些属于已授权准备；对外发布前让用户审阅具体 Candidate 和验收材料，再申请 main 晋升/发布。任何 UNKNOWN 先对账，不能重派或改策略绕过。

## 不可丢失的授权边界

- 本仓库子 Agent 限 GPT-6.2 Sol / GPT-6 Luna，High 及以下。用户换宿主方向允许后继 Leader 迁移，但没有自动扩大子 Agent 模型范围；需其他 Worker 模型时明确问用户。DSH 原微型验收 Leader 的 Qwen3.8-Flash Medium 指定仍是该验收的事实要求。
- Review 请求仅 `@codex review` + marker；固定 Prompt 由用户配置，不能断言服务已应用。CoCo 自己仍在当前 CI 通过后请求；已有可信 CI/Review 均绑定完整提交时，不以运行先后或是哪条评论触发为采纳条件。
- secretpot 单仓评论权限仅已授权的 CoCo、CoCo-demo-codex、CoCo-demo-dsh；凭据缩到单仓，角色 App 安装可覆盖组织但 Controller 令牌仍逐仓缩小。不要用个人身份替代角色写入。
- DSH 先前两次恢复批准已经消费；DSH Develop/Test phase 批准也已执行。它们不授权其他 PR、main、tag 或 Release。
- Codex Test 一次补偿推送方案仍待明确批准；若未来获准必须重新核对精确 head/phase/原树/原操作、原发送进程树确已退出、代理配置与单次决定；原 120 秒超时不证明退出。远端已到目标提交只走 `branch.push.reconcile`，仍可发送的原进程或任何绑定漂移则停止。换宿主不清空或重置 UNKNOWN，不升级覆盖该恢复方案固定运行时后直接运行旧脚本。
- CoCo 自身 main 尚无已批准的 CI workflow 基线；不能直推绕开。人工才可把 Spec 置 `verified`。

## 运行状态与本地恢复

长期目标现已恢复，DSH Desktop 操作暂缓；此前暂停会话不等于 Controller 项目字段已 PAUSED。交接时两个真实演示 daemon 仍运行：Codex `585291c`，DSH `dbeec4f`；两个旧 Desktop acceptance daemon 也保留。只读盘点没有活跃本地 attempt/job，Codex 保留 1 个 UNKNOWN 作业。不要再启动同 home 的第二个 daemon。

同一 Mac 换 Harness：保留原 home 和 daemon，只更换 CLI/MCP 连接及规则加载；先健康检查和只读状态，不重新注册演示项目。换设备：活动 SQLite/WAL 不可直接复制后双端启动；停妥/对账、显式私有导出与配对/交权，再恢复原有事实和资源。新设备 token、模型、签名身份由用户安全配置。原始密钥、PAT、connections、DB/WAL/spool、恢复脚本与完整日志的位置见用户持有的 `LOCAL_ONLY.md`，不从 GitHub 寻找秘密。

## 最后验收与停点

本次仅保证交接可检索、源码/草稿/安全证据已保全，未代替产品验收。先读归档清单再选择内容，勿批量 cherry-pick 归档。后继须逐项覆盖 MUST/NFR，并完成真实、可下载、同字节、可追溯 Release；两端 Desktop 的独立交付约定仍保留。主分支合并、候选验收、发布和物理重启/休眠等干扰用户机器的动作在具体结果出来后交人工决定。
