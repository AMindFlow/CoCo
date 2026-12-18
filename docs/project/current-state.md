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

- **默认分支与发版基线**：`main`（`v0.3.0` 交付已于 2026-12-18 获人类验收与发版授权，由 `feat/v0.3.0-m22-and-enhancements` / [PR #13](https://github.com/AMindFlow/CoCo/pull/13) 经远端检查与原生 Merge Queue 合入并打 `v0.3.0` Tag 发布；合入前 `main` 位于 `30ca054` / `v0.2.0`；禁止直推 `main` 或未经授权修改分支保护）。
- **交付版本基线（`v0.3.0` / [Milestone #2](https://github.com/AMindFlow/CoCo/milestone/2)）**：在 `v0.2.0`（G0 + M0–M21 `COCO-BETA-R1`～`R82`）基线上整合 5 个工作包（`COCO-BETA-R83`～`R96`，对应 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)、[Issue #6](https://github.com/AMindFlow/CoCo/issues/6)，随 [PR #13](https://github.com/AMindFlow/CoCo/pull/13) 合入自动关闭）并完成 A/B #13（三宿主六实例）与 A/B #14（Codex Desktop 同宿主单变量对照）真机实测闭环；代码候选 `7dea14a` 本地全量并行回归 `1,288 passed, 13 skipped, 118 subtests passed`（0 失败）、双平台 GitHub Actions CI（`ubuntu-latest` / `macos-latest` / `checkout-evidence` `3/3 PASS`；收口文档提交随 PR #13 复跑 CI）、隔离 `0.3.0` wheel/sdist 与 `managit check --root .`（0 错误）全部通过。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），随 `v0.2.0` / `v0.3.0` 持续生效。

## 阶段焦点

- **下一聚焦（`v0.3.1` 待启动，[Milestone #3](https://github.com/AMindFlow/CoCo/milestone/3) / [Issue #15](https://github.com/AMindFlow/CoCo/issues/15)）**：基于 A/B #14 真机验收复盘并获人类确认延后至 `v0.3.1` 的 4 项高内聚收口：① `t-oracle` UX“即开即用”契约防窄化与富格式/协议解析模块必选红测门禁及首屏零输入主路径核查；② `project.wait` 支持 `dispatch_id` / `dispatch_terminal` 消除 `harness.dispatch` 外部审查轮询；③ `wave.start` `timeout_seconds`（`1..1800`）契约标注与 `t-oracle` `existing_task_ids` 注入防冲突；④ 前端因功能/代码审查已重开重试波次时顺带消化同轮低风险视觉 `Advisory`（中长期演进见 Backlog [Issue #7](https://github.com/AMindFlow/CoCo/issues/7)～[#12](https://github.com/AMindFlow/CoCo/issues/12)、[#14](https://github.com/AMindFlow/CoCo/issues/14)）。
- **`v0.3.0` 交付能力基线（G0 + M0–M22 + WP1～WP5，`COCO-BETA-R1`～`R96`）**：覆盖 [Milestone #2](https://github.com/AMindFlow/CoCo/milestone/2) 与 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)～[#6](https://github.com/AMindFlow/CoCo/issues/6)，并在便携状态层（`visual_review`/`local_candidate` 纳入 `recovery._PORTABLE_KINDS` 与可移植 `output_ref`/`evidence_ref`）保持与 [Issue #7](https://github.com/AMindFlow/CoCo/issues/7) 的架构兼容：
  - **WP1（Issue #3 / M22，`COCO-BETA-R83`～`R86`）**：补齐 `dsh` & `agy` 受管派发/会话发现/`live_progress`/双向唤醒、无分叉 `codex_app_server` JSON-RPC 建链、统一 `WakeupAdapter` 能力分级（`turn/steer` / `codex queue` / `resume`）、过期唤醒抑制 `suppressed_stale` 与 `notify_on`（`failed_only`/`none`）、二轮追改跨基线对齐、`coco-ui-probe` `sr-only`/`<dialog>` 误报收敛，并在 [本地运行](Local_Runtime.md) 补充仅文档的 `CoCo 自举切回 Tier 3 门禁核验清单`（未改动远端保护）。
  - **WP2（Issue #5，`COCO-BETA-R87`～`R88`）**：新增 `harness.dispatch`/`harness.status`（CLI + MCP）受限白名单代派发，auxiliary attempt 纳入 `maxConcurrent`/`hostReserve` 统一控流且零 DAG 污染，采用私有 `0700` spool 不可变附件快照与脱敏可移植 `output_ref`，并收紧 `task.dispatch` `invocation` 白名单（非受托 `operator` 保留受控兼容边界）。
  - **WP3（Issue #4，`COCO-BETA-R89`～`R90`）**：支持 `resources.json` 可选 `visual_review` 槽位与 `infer_model_family`、`review.evaluate_visual` 异家优先上下文隔离只读视觉复核与双轴 JSON 解析、溯源字段与策略门禁，以及 `coco-console` 独立审美复核卡片与 `?demo=1` 预览。
  - **WP4（Issue #6，`COCO-BETA-R91`～`R92`）**：在 `controller/data/design_references/` 落盘 6 份静态资产与 JSON Schema 校验，随 `wheel`/`sdist` 打包分发并懒加载 `jsonschema`，扩充至 13 项纯 HCI 哲学维度（覆盖 7 视角）与 8 类原型权威样例，支持按原型/视角渐进过滤并严守零过拟合与 M16 Opt-out 边界。
  - **WP5（A/B #13 实测摩擦收口，`COCO-BETA-R93`～`R96`）**：补齐 `agy` `RUN_STATE_CANCELLING` 忙态退避、`ANTIGRAVITY_MODEL` 自动继承、`agy`/`dsh` 同会话唤醒互斥锁与 `PROJECT_WAIT_CONSUMED` 抑制，`wave.start` `start_cursor` 与 `project.wait` `wave_job_id`/`verification_id`/`verification_terminal` 精确等待，Codex `remote: "auto"` 无端点回退 `codex queue`，以及 `review.evaluate_visual` 严重度标尺/`polish_history` 收敛与 `NODE_USE_ENV_PROXY`/`GRPC_PROXY` 代理透传（已在 A/B #14 真机复验生效：总耗时 `-15.4%`、Leader 活跃推理 `-73.4%`、等效加权算力 `-51.3%`）。
  - **历史 A/B #4～#14 基线对照**：见 [项目路线图](roadmap.md)。
- **M2 / M3 / M4 人工试用入口**：
  - M2 `textproc` 本地交付：`.venv/bin/python examples/textproc/run_local_demo.py`（离线 2 秒）或 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（真机 Codex `76.11s`）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅限 `127.0.0.1` 回环，终端输出一次性 `/auth?ticket=...` 链接，浏览器 `?demo=1` 支持离线预览）。
  - M4 渐进式 GitHub 基线只读预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run`（零写回读，已实测检出现有经典保护 `strict` 差异并拒绝静默改写）。

## 未决决策与已知风险

- **严格保留既有授权边界**（详见 [接续交接](Continuation_Handoff.md) 与 [权限与人工硬门槛](../workflow/security.md)）：
  - 无未经显式授权的分支保护或凭据权限变更权限；`verified` 与正式发版始终由人类拍板（`v0.2.0` 已于 2026-12-12 获批发布，`v0.3.0` 已于 2026-12-18 获人类验收与发版授权，按原生 Merge Queue 门禁合入 [PR #13](https://github.com/AMindFlow/CoCo/pull/13) 并打 `v0.3.0` Tag 发布）。
  - `CoCo-demo-codex` PR #2 存在 1 个 `UNKNOWN` 推送作业，补偿推送仍待明确批准，**严禁重推或清空 `UNKNOWN`**。
  - `CoCo-demo-dsh` Candidate PR #3 可继续既定只读/冻结准备，晋升 `main` 与发布需另行授权；历史已消费的一次性恢复批准不可重放。
  - AC-010 结构化 Codex Review 机器块与固定 Prompt 平台能力尚未在真实服务确认，结构化模式继续阻断；触发评论仅发 `@codex review` 与操作标记。
  - 历史归档引用 `archive/handoff-20261202/*` 仅作源码保全，不得批量合入。
- **规范迁移边界**：CoCo 自身采用 `managit` 治理与产品运行时 `controller/specs.py`（`dimension-sdd-v1`）保持分开版本化，本阶段未改动运行时解析器或存量夹具；`v0.2.0` 前历史需求以 [PR #1](https://github.com/AMindFlow/CoCo/pull/1) 为批准锚点，`v0.3.0+` 需求与 Backlog 已统一同步至 GitHub Issues（`#3`～`#12`、`#14`～`#15`）及 Milestones（`#1`～`#3`）。
- **未闭合产品验收**：NFR 完整验收、跨 boot 无零证路径、物理双设备/休眠/断网恢复、Windows daemon 与真实签名同字节 Release 尚未闭合。

## 验证入口

- **文档防漂移检查**：`managit check --root .`（推送前须 0 错误；历史长基线文档的 150 行软预算告警单列）
- **本地单元测试与集成回归**：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`tests/conftest.py` 自动封顶 8 worker + `--dist loadfile`；单进程调试用 `.venv/bin/python -m pytest -q`；远端 CI：`.github/workflows/test.yml` 同用 `pytest -n auto -q -p no:cacheprovider`；Tag 发版流水线：`.github/workflows/release.yml`）
- **可选本地性能量测**：`python -m pytest -q -s tests/measure_local_performance.py --tb=short`（默认 CI 不收集）

## 下一步建议阅读

- 跨会话即时续作：[主线交接](../.agent/handoff.md) 与特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`
- 路线图与需求入口：[项目路线图](roadmap.md)、[需求总览](../requirements/overview.md)
- 多 Harness 与 Codex 唤醒笔记：[Codex 宿主笔记](../workflow/codex-harness-notes.md)（无分叉会话创建、`turn/steer` 插队边界与 M22 唤醒分级参考）
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/resource-workbench.md`、`docs/specs/spike/remote-delivery.md`、`docs/specs/spike/onboarding-and-usability.md`、`docs/specs/spike/retry-observability-and-delivery.md`、`docs/specs/spike/integration-runner-mcp-hardening.md`、`docs/specs/spike/brief-idempotency-and-oracle-preview.md`、`docs/specs/spike/low-friction-qa-loop.md`、`docs/specs/spike/parallel-decomposition-and-composition.md`、`docs/specs/spike/autonomous-wave-and-aesthetic-gate.md`、`docs/specs/spike/world-knowledge-design-and-pruned-qa.md`、`docs/specs/spike/design-exemplars-and-visual-qa.md`、`docs/specs/spike/async-lease-and-aesthetic-philosophy.md`、`docs/specs/spike/multi-harness-wakeup-and-xdist.md`、`docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`、`docs/specs/spike/home-paths-recovery-locale-and-resume.md`、`docs/specs/spike/philosophy-reference-prompt-and-friction-reduction.md`、`docs/specs/spike/runner-proxy-hidden-dom-and-responsiveness.md`、`docs/specs/spike/m22-multi-harness-wakeup-and-ergonomics.md`、`docs/specs/spike/managed-harness-dispatch.md`、`docs/specs/spike/visual-aesthetic-review-slot.md`、`docs/specs/spike/static-hci-design-assets.md`、`docs/specs/spike/wakeup-wait-and-polish-convergence.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场、证据与 Tier 3 自举切回核验清单：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
