---
summary: 记录 CoCo 当前开发基线、阶段焦点、待决授权边界、已知风险与验证入口，日常续作指向活跃 handoff。
read_when:
  - 了解 CoCo 当前所处阶段、活跃分支/PR 基线或阶段性风险
  - 查找 CoCo 当前已确认的文档检查、构建或测试命令入口
  - 阶段或里程碑切换后同步项目现状基线
---

# 当前状态

> 本文件按阶段/里程碑缓更新，不复述 [项目概述](overview.md) 中的长期信息。日常在途断点与直接下一步请先读活跃交接文档（主线见 [跨会话交接](../.agent/handoff.md)，特性分支/并行 worktree 见 `docs/.agent/handoffs/<branch-or-workpack>.md`；2026-12-02 历史换宿主快照留存于 [接续交接](Continuation_Handoff.md)）。

## 基线状态

- **默认分支**：`main`（远端仍停留在初始化基线 `6e0c55912ced9e658480e749fce981a1451d932e`，尚无已批准的 CI workflow 基线，禁止直推或未经授权合入）。
- **活跃开发主分支**：`feature/controller-v1`，已合并 G0（`8202242`）、M0–M1（`28c4fc0`）、M2（`41cc259`）、M3（`fa105b5`）、M4（`c1bf8f6`）、M5（`39d5c31`）、M6（`a65ef2f`）、M7（`a9d1352`）、M8（`ba1a386`）、M9（`da3eec4`）、M10（`6a747b2`）与 **M11（Beta 8）技术完成候选 `7d6909e`**（14 项 M11 独立契约 + 8 项加固回归；最终候选 **`7d6909e`** 全量测试 **`1036 passed, 13 skipped, 52 subtests passed in 1014.77s`**，0 失败；双向异家只读复核 `gemini-4-neon-high` 审 Codex Track A、`gpt-6-astra (medium)` 审 Track B 及加固链终版 **`7d6909e`** 均收敛至 **`PASS`** 0 P0–P3），关联 draft [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（状态 `approved / complete`，Beta 8 试用包 `/tmp/coco-trial-bundle-v8` 洁净室自检与 A/B #2 对照试验均已完成）。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），已合入 `feature/controller-v1`（技术完成，待最终人审）。

## 阶段焦点

- **当前聚焦（M11 Beta 8 A/B #2 对照结果与人工验收）**：G0 与 **M0–M11（`COCO-BETA-R1`～`R38`）** 已全部达成技术完成（`approved / complete`，最终代码候选 **`7d6909e`**）；Beta 8 在高难度新 Demo（AI 角色工坊与多会话工作台）A/B #2 对照中较 Beta 7 降低总 Token 44.8%（`35.43M → 19.55M`）、会话数 64%（`14 → 5`）、Worker 嵌套派生 0 次、并实测 `oracle.bind` 热修仅耗时 `64.6s`；同时暴露出下阶段可继续压缩至低于 `managit` 的关键瓶颈（单一大 `t-dev` 串行耗时 14m20s vs 并行拆分、Codex `exec_command` 60s PTY 截断导致外层 14+ 次重入、`candidate.freeze` 本地模式要求数字 GitHub 仓库 ID）。等待人类体验两套私有站点并决定是否推进下一轮低摩擦优化或签收 `verified` / `main` 合并档位。
- **M2 / M3 / M4 人工试用入口**：
  - M2 `textproc` 本地交付：`.venv/bin/python examples/textproc/run_local_demo.py`（离线 2 秒）或 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（真机 Codex `76.11s`）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅限 `127.0.0.1` 回环，终端输出一次性 `/auth?ticket=...` 链接，浏览器 `?demo=1` 支持离线预览）。
  - M4 渐进式 GitHub 基线只读预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run`（零写回读，已实测检出现有经典保护 `strict` 差异并拒绝静默改写）。

## 未决决策与已知风险

- **严格保留既有授权边界**（详见 [接续交接](Continuation_Handoff.md) 与 [权限与人工硬门槛](../workflow/security.md)）：
  - 无 `main` 合并、tag、Release、分支保护或凭据权限变更授权；`verified` 仅由人类设置。
  - `CoCo-demo-codex` PR #2 存在 1 个 `UNKNOWN` 推送作业，补偿推送仍待明确批准，**严禁重推或清空 `UNKNOWN`**。
  - `CoCo-demo-dsh` Candidate PR #3 可继续既定只读/冻结准备，晋升 `main` 与发布需另行授权；历史已消费的一次性恢复批准不可重放。
  - AC-010 结构化 Codex Review 机器块与固定 Prompt 平台能力尚未在真实服务确认，结构化模式继续阻断；触发评论仅发 `@codex review` 与操作标记。
  - 历史归档引用 `archive/handoff-20261202/*` 仅作源码保全，不得批量合入。
- **规范迁移边界**：CoCo 自身采用 `managit` 治理与产品运行时 `controller/specs.py`（`dimension-sdd-v1`）保持分开版本化，本阶段未改动运行时解析器或存量夹具；`docs/requirements/overview.md` 尚待同步正式 GitHub Issue 编号。
- **未闭合产品验收**：NFR 完整验收、跨 boot 无零证路径、物理双设备/休眠/断网恢复、Windows daemon 与真实签名同字节 Release 尚未闭合。

## 验证入口

- **文档防漂移检查**：`managit check --root .`（推送前须 0 错误；历史长基线文档的 150 行软预算告警单列）
- **本地单元测试与集成回归**：`.venv/bin/python -m pytest -q`（远端 CI：`.github/workflows/test.yml` 的 `controller-tests` / `behavior` + `checkout-evidence`，双平台 Linux/macOS）
- **可选本地性能量测**：`python -m pytest -q -s tests/measure_local_performance.py --tb=short`（默认 CI 不收集）

## 下一步建议阅读

- 跨会话即时续作：[主线交接](../.agent/handoff.md) 与特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`
- 路线图与需求入口：[项目路线图](roadmap.md)、[需求总览](../requirements/overview.md)
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/resource-workbench.md`、`docs/specs/spike/remote-delivery.md`、`docs/specs/spike/onboarding-and-usability.md`、`docs/specs/spike/retry-observability-and-delivery.md`、`docs/specs/spike/integration-runner-mcp-hardening.md`、`docs/specs/spike/brief-idempotency-and-oracle-preview.md`、`docs/specs/spike/low-friction-qa-loop.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场与证据：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
