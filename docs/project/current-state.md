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
- **活跃开发主分支**：`feature/controller-v1`，已合并 G0 治理基线 `8202242`、M0–M1 候选 `28c4fc0` 与 M2 技术完成候选 `41cc259`（58 项 M2 新契约 + 全量 644 项测试实测 `631 passed, 13 skipped, 52 subtests passed`，0 失败；实机 Mac `codex exec` `textproc` 端到端 `76.11s` `26/26` `completed_local`；Codex `gpt-6-astra (medium, read-only)` 与 Gemini 4 只读 `research` 双向复核均 `PASS`），关联 draft [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（状态 `approved / in_progress`，内测包 `coco-delivery 0.1.0`）。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），已合入 `feature/controller-v1`（技术完成，待最终人审）。

## 阶段焦点

- **当前聚焦（M3）**：M0–M1（`28c4fc0`）与 M2（`41cc259`，`COCO-BETA-R4`～`R7`）均已技术完成（`approved / complete`，待人工试用与 `verified`）；现按 [项目路线图](roadmap.md) 推进 **M3（`COCO-BETA-R8`～`R10`）**：意图接口（`task.dispatch`、`project.wait`、`project.brief`）与本地资源工作台控制台 UI（Claude Opus 5.5 负责前端审美设计与实现）。
- **M2 人工试用最短命令**：离线脚本验证 `.venv/bin/python examples/textproc/run_local_demo.py`（约 2 秒，`26/26`）；真机 Mac `codex exec` + `runner_commit` + `verification.local` 端到端试用 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（实测 `76.11s`，`26/26`，`completed_local`）。
- **下一产品焦点（M4）**：M3 完成后推进 M4（`COCO-BETA-R11`，渐进式 GitHub 标准 PR/CI、原生 Merge Queue 与同字节 Release）。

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
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场与证据：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
