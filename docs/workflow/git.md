---
summary: 定义 GitHub Flow 分支策略、分支命名与提交格式、两段式推送/合入门禁、CoCo 审阅与合入策略及 Git 安全规则。
read_when:
  - 创建或命名分支、切分 PR、组织 worktree 并行开发或合并到 main
  - 编写提交信息、执行推送前自检或处理交接文档收口
  - 配置或执行 PR Review 降级审查，或按 Merge Policy 推进合入
  - 调整仓库分支保护、Direct/Staged 集成或 PR 验收发布流程
---

# GitHub Flow

遵循 [GitHub Flow](https://docs.github.com/en/get-started/using-github/github-flow)。

`main` 是唯一长期交付基线，所有改动走 PR；采用双轨合并策略：默认使用 `Merge commit`（`--no-ff`）保留清晰的阶段提交历史与 PR 边界（主线概览可通过 `git log --first-parent main` 查看），仅对单一目的、过程琐碎的小改动 PR 可选 `Squash and merge`。历史遗留的 `dev` 分支不再作为源或合并目标，且不自动删除历史分支、远端分支、worktree 或恢复记录。

**禁止**直推或强推 `main`（仅全新空远端经批准的初始化基线除外），不对 `main`、集成分支或共享分支执行 rebase / force-push。紧急修复同样从 `main` 切短分支经 PR 合入，不得跳过门禁。

## 分支命名与提交信息

- **分支命名**：常规分支采用 `<type>/<short-slug>`（小写字母、数字与连字符），常用 `<type>` 为 `feat`、`fix`、`docs`、`refactor`、`chore`、`spike`；当耦合工作必须采用 Staged 集成时，允许使用 `task/<run>` 集成分支与 `work/<run>/<package>` 独立工作树分支（详见下方“并行开发与集成”）。
- **提交信息**：采用精简 Conventional Commits 格式 `<type>: <简明摘要>` 或 `<type>(<scope>): <简明摘要>`，常用类型包括 `feat`、`fix`、`docs`、`refactor`、`test`、`chore`、`ci`、`build`、`revert`；破坏性接口变更标注 `!` 或 `BREAKING CHANGE:`。精确移植已提交修复使用 `cherry-pick -x`。

## 两段式门禁（推送前左移 + 合入前确认）

1. **推送前门禁（Pre-push Gate）**：
   - 优先在本地 `git fetch origin main`（获取失败时不得声称本地 `main` 最新），需要时先在特性分支对齐目标基线；
   - 在本地跑通 `managit check --root .` 与受影响的构建/测试，不推送明显损坏的提交；
   - 日常开发或提审推送前，以单独提交 `docs: update handoff for <short-sha>` 更新对应交接文档（`<short-sha>` 为本批待推送最后一个工作提交短哈希，本地多轮中间提交无需逐次更新）；
   - 当本轮属于已获批准的**合并前最终收口推送**时，先将长期结论沉淀到 `docs/specs/` 或 [current-state.md](../project/current-state.md)，并移除分支临时交接文件（`docs/.agent/handoffs/<branch-or-workpack>.md`）且不再重建，避免临时交接文件进入 `main` 工作树。
2. **合入前门禁（Pre-merge Gate）**：
   - 确认 PR 审阅意见已闭环，高风险变更已完成人工风险复核，且均对应当前 HEAD SHA；
   - 确认分支临时交接文件已从待合入提交中移除；
   - 确认必需检查与 CI（响应 `pull_request` 与 `merge_group`）基于**最新 `main`** 全部通过（若审阅或等待期间 `main` 已前进，须按下方 Merge Policy 重新对齐并复验后再合入）。

## 审阅方式配置与降级链路

- **当前项目审阅配置**：`@codex review + operation marker after required CI (local cross-family fallback: Gemini -> GPT-6 Astra medium, GPT -> Gemini 4 Neon high)`（固定 Review 提示词由用户在平台配置，触发评论仅含 `@codex review` 与操作标记，不再贴长 Prompt）。
- **在线审阅与降级阶梯**：
  1. 在线 PR 审阅（当前提交必需 CI 通过后由获准单仓身份发表 `@codex review` + 标记）：发起后最多等待 10 分钟，失败或无响应可重发一次，总计 20 分钟未成功则进入本地异家降级审查。**Codex 无评论不等于通过，Code Review 不等于 GitHub 正式 Approval。**
  2. **降级审查（异家独立只读会话）**：在线审阅不可用、超时或未配置时，按 [验证与风险分级规则](../.agent/conventions/validation.md) 使用独立只读异家会话审查（Gemini 产出交 `GPT-6 Astra medium`，GPT 产出交 `Gemini 4 Neon high`；仅传入规格、固定 SHA diff 与原始产物，不传入实现者主观结论）。降级审查须如实标注来源，不能冒充远端正式 Approval。
  3. **超时阻断与人工豁免（严禁静默跳过）**：若总计 30 分钟仍无法完成必需的自动或异家独立审阅，则停止自动重试，**必需审阅门禁保持阻断（BLOCKED）**，并在 PR 描述或评论中如实记录超时、尝试过的降级方式、缺证范围与确切提交 SHA；**未经人类显式豁免（记录缺失审阅范围与接受的残余风险）不得越过必需独立审阅继续合入**，高风险变更的人工风险复核与独立验证豁免门槛见 [验证与风险分级规则](../.agent/conventions/validation.md)。
- **意见闭环**：审阅触发后在审阅线程或 PR 评论逐项回复处理结果。P0/P1 及验收违反必须修复并复验；非阻断延期须关联有效承接 Issue 或交人工决定。

## 合入策略配置与能力阶梯（Merge Policy）

- **当前项目合入策略**：`human-gated L1/L2/L3 (probe GitHub Merge Queue -> pr-update-and-merge -> local-verify-and-merge; block unless degraded tier and main merge are explicitly human-authorized)`。不因具备 admin 凭据而绕过保护规则、直接合并或伪造审批。
- **三层能力探测与受控降级规则（遵循 [权限与人工硬门槛](security.md)）**：
  - 仅执行只读能力探测；当目标仓库或交付档位要求的较高层级不可用（例如未启用原生 Merge Queue 或缺少必需远端检查）时，**默认报告阻塞，严禁静默自动降级执行**；只有在存在针对该具体降级能力与差异范围的**明确、可追溯人工授权**时，方可按获批的较低层级执行并在交付报告中如实记录实际路径与偏差。
  1. **L1 `merge-queue`（原生合并队列）**：远端仓库已启用 GitHub Merge Queue 且 CI 配置 `merge_group` 时，满足合入前门禁并获合入授权后原生入队，不自建队列冒充 GitHub。
  2. **L2 `pr-update-and-merge`（对齐主线后 PR 合入）**：未启用 Merge Queue 且已获人工明确批准接受该降级验收路径时，合入前先对齐最新 `origin/main`，待最新 SHA 必需检查全绿后按双轨策略合入。
  3. **L3 `local-verify-and-merge`（本地集成验证合入）**：无远端 CI 或尚未配置远端仓库的本地阶段，仅在获用户明确授权接受本地降级路径时，在特性分支整合目标基线并跑通全量本地验证后执行受控本地收口并记录偏差。

## 并行开发、集成与安全

- 默认 **Direct**：独立可交付 PR 直接指向目标交付分支。仅在耦合工作无法独立保持目标分支可交付时采用 **Staged**：冻结 Base SHA 建 `task/<run>`，各 Implementer 独占 `work/<run>/<package>` worktree，由唯一 Integration Owner 按 DAG 集成并在固定集成 SHA 完成整体验证后再提最终 PR。
- Worktree 共享 `.git` 元数据，索引、refs 与集成分支写操作须有明确归属；遇到冲突先保留现场，不机械 `ours`/`theirs` 覆盖。
- 发布须从已验收的 `main` SHA 出发，tag、晋升、发布与保护规则变更均须显式人工授权；已合并变更采用独立 revert PR 撤销。远端保护与凭据边界见 [权限与人工硬门槛](security.md)。
