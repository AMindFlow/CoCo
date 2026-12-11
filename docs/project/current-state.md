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

- **默认分支与发版基线**：`main`（`v0.2.0` 交付由 `feature/controller-v1` / [PR #1](https://github.com/AMindFlow/CoCo/pull/1) 经远端检查与合入队列推进；禁止直推或未经授权修改分支保护）。
- **交付版本基线（`v0.2.0` / Milestone #1）**：已整合 G0（`8202242`）、M0–M21（`COCO-BETA-R1`～`R82`，代码候选 `00afc96`）、根 [README.md](../../README.md) 6 步 Agent 可执行接入与人工 GitHub 配置指引（`534d106`）、双平台 CI 并行修复（`27c95eb` / `1814db8` / `8f213d2`，提交 `176a484` 本地全量并行回归 `1,219 passed, 13 skipped, 52 subtests passed`，GitHub Actions `controller-tests` [Run 48583498254](https://github.com/AMindFlow/CoCo/actions/runs/48583498254) 3/3 绿；收口文档提交随 PR #1 复跑 CI）与确定性发版流水线 `.github/workflows/release.yml`（`9ed2aa9`，`SOURCE_DATE_EPOCH` wheel/sdist/`coco-skills.tar.gz`/`SHA256SUMS`）；独立上游治理工具 `AMindFlow/managit` 已同步发布 `v0.2.0`。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），已合入 `feature/controller-v1`（技术完成，待最终人审）。

## 阶段焦点

- **当前聚焦（`v0.2.0` 交付收口，下一会话启动 M22 `dsh` & `agy` 深度适配）**：G0 与 **M0–M21（`COCO-BETA-R1`～`R82`）** 已全部达成技术完成并完成 `v0.2.0` 发版工程收口（归口 [Milestone #1](https://github.com/AMindFlow/CoCo/milestone/1) 与 [PR #1](https://github.com/AMindFlow/CoCo/pull/1)）；下一阶段 **M22（`dsh` & `agy` 宿主深度适配与防滞后唤醒）** 已建档于 [Milestone #2](https://github.com/AMindFlow/CoCo/milestone/2) 与 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)，后续 Backlog 增强项追踪于 [Issue #4](https://github.com/AMindFlow/CoCo/issues/4)（独立审美复核槽位）、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)（受限参数化外部 Harness 代派发接口）与 [Issue #6](https://github.com/AMindFlow/CoCo/issues/6)（仓库纳管定期更新的静态 HCI 哲学与参考库）：
  - **A/B #12（`Release Inspector · 发布候选体检台`，口语化首轮提示词 + OpenAI Sites 私有部署 + iPhone 15 Pro 自然语言追改，双臂验收与全量取证完成）**：
    - **首轮建项 + 验证 + OpenAI Sites 部署**：CoCo Beta 18 墙钟 **`17m04s`**（对比 `managit` `20m47s`，快 **17.8%**），总加权算力 **`3.288M`**（去僵尸唤醒 `3.249M` vs `managit` `3.292M`，基本打平）；R79 代理透传使 5 次 `agy_exec` 0 次挂死，三路（Hydrogen 前端 + GPT 核心 + GPT 独立测试）实现真并发，产出的 Master–Detail 工作台在 `coco-ui-probe --strict-ergonomics` 双视口（`1440x900` & `393x852`）均 **`audit_passed: True` / 0 告警**（`hidden_overridden_count = 0`）。
    - **二轮自然语言追改（iPhone 15 Pro 适配 + 线上更新）**：CoCo 组 `13m30s` / `3.135M` weighted 冻结 `rc2-mobile` 并更新线上；全程总墙钟 CoCo **`30m34s`** 优于 `managit` **`32m14s`**（-5.2%），总加权算力 `6.423M` vs `5.920M`（+8.5%，去 5 次滞后僵尸唤醒后 +6.5%）。
    - **沉淀至 M22 的明确改进项**：CoCo 侧过期 `queue` 唤醒抑制与支持端点 `turn/steer` 插队、Codex `app-server` 无分叉原生建链（详见 [Codex 宿主笔记](../workflow/codex-harness-notes.md)）、二轮演进基线对齐与 `ui_probe` `sr-only`/弹窗遮挡误报收敛。
  - **历史基线对照（A/B #4～#11）**：见 [项目路线图](roadmap.md) 与分支交接记录。
- **M2 / M3 / M4 人工试用入口**：
  - M2 `textproc` 本地交付：`.venv/bin/python examples/textproc/run_local_demo.py`（离线 2 秒）或 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（真机 Codex `76.11s`）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅限 `127.0.0.1` 回环，终端输出一次性 `/auth?ticket=...` 链接，浏览器 `?demo=1` 支持离线预览）。
  - M4 渐进式 GitHub 基线只读预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run`（零写回读，已实测检出现有经典保护 `strict` 差异并拒绝静默改写）。

## 未决决策与已知风险

- **严格保留既有授权边界**（详见 [接续交接](Continuation_Handoff.md) 与 [权限与人工硬门槛](../workflow/security.md)）：
  - 无未经显式授权的分支保护或凭据权限变更权限；`verified` 与正式发版仍由人类拍板（`v0.2.0` 交付已获 2026-12-12 显式授权，仍严格遵守远端保护门禁）。
  - `CoCo-demo-codex` PR #2 存在 1 个 `UNKNOWN` 推送作业，补偿推送仍待明确批准，**严禁重推或清空 `UNKNOWN`**。
  - `CoCo-demo-dsh` Candidate PR #3 可继续既定只读/冻结准备，晋升 `main` 与发布需另行授权；历史已消费的一次性恢复批准不可重放。
  - AC-010 结构化 Codex Review 机器块与固定 Prompt 平台能力尚未在真实服务确认，结构化模式继续阻断；触发评论仅发 `@codex review` 与操作标记。
  - 历史归档引用 `archive/handoff-20261202/*` 仅作源码保全，不得批量合入。
- **规范迁移边界**：CoCo 自身采用 `managit` 治理与产品运行时 `controller/specs.py`（`dimension-sdd-v1`）保持分开版本化，本阶段未改动运行时解析器或存量夹具；`docs/requirements/overview.md` 尚待同步正式 GitHub Issue 编号。
- **未闭合产品验收**：NFR 完整验收、跨 boot 无零证路径、物理双设备/休眠/断网恢复、Windows daemon 与真实签名同字节 Release 尚未闭合。

## 验证入口

- **文档防漂移检查**：`managit check --root .`（推送前须 0 错误；历史长基线文档的 150 行软预算告警单列）
- **本地单元测试与集成回归**：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`tests/conftest.py` 自动封顶 8 worker + `--dist loadfile`；单进程调试用 `.venv/bin/python -m pytest -q`；远端 CI：`.github/workflows/test.yml` 同用 `pytest -n auto -q -p no:cacheprovider`；Tag 发版流水线：`.github/workflows/release.yml`）
- **可选本地性能量测**：`python -m pytest -q -s tests/measure_local_performance.py --tb=short`（默认 CI 不收集）

## 下一步建议阅读

- 跨会话即时续作：[主线交接](../.agent/handoff.md) 与特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`
- 路线图与需求入口：[项目路线图](roadmap.md)、[需求总览](../requirements/overview.md)
- 多 Harness 与 Codex 唤醒笔记：[Codex 宿主笔记](../workflow/codex-harness-notes.md)（无分叉会话创建、`turn/steer` 插队边界与 M22 唤醒分级参考）
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/resource-workbench.md`、`docs/specs/spike/remote-delivery.md`、`docs/specs/spike/onboarding-and-usability.md`、`docs/specs/spike/retry-observability-and-delivery.md`、`docs/specs/spike/integration-runner-mcp-hardening.md`、`docs/specs/spike/brief-idempotency-and-oracle-preview.md`、`docs/specs/spike/low-friction-qa-loop.md`、`docs/specs/spike/parallel-decomposition-and-composition.md`、`docs/specs/spike/autonomous-wave-and-aesthetic-gate.md`、`docs/specs/spike/world-knowledge-design-and-pruned-qa.md`、`docs/specs/spike/design-exemplars-and-visual-qa.md`、`docs/specs/spike/async-lease-and-aesthetic-philosophy.md`、`docs/specs/spike/multi-harness-wakeup-and-xdist.md`、`docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`、`docs/specs/spike/home-paths-recovery-locale-and-resume.md`、`docs/specs/spike/philosophy-reference-prompt-and-friction-reduction.md`、`docs/specs/spike/runner-proxy-hidden-dom-and-responsiveness.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场与证据：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
