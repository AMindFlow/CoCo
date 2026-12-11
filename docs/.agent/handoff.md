---
summary: 保存 CoCo 主线跨会话与跨设备交接基线、v0.2.0 交付状态、M22 及后续 Backlog 路由与硬安全边界。
read_when:
  - 新会话接手 CoCo 主线开发或从零启动 M22（dsh & agy 深度适配与防滞后唤醒）
  - 跨设备接管 CoCo 时核对 Git 可携带状态与本机专有凭据/演示仓边界
  - 准备 git push 前核对主线跨会话交接基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段原始终端日志或无关本地绝对路径。并行分支与独立工作树使用 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护，避免争用本文件。

## 基线信息

- **当前分支**：`feature/controller-v1`（[PR #1](https://github.com/AMindFlow/CoCo/pull/1) 合入 `main` 前的最终收口交接；合入前 `main` 仍位于 `6e0c559`，合入后本文件即为主线交接基线）
- **关联工作提交**：M21 Beta 18 代码候选 `00afc96`；交付说明与部署空隙收敛 `534d106`；双平台 CI 修复与 xdist 并行 `27c95eb` / `1814db8` / `8f213d2`；`v0.2.0` 版本同步与确定性发版流水线 `9ed2aa9`；分支收口基线 `176a484`
- **关联 Issue / PR / Milestone**：
  - `v0.2.0` 收口：[Milestone #1 · v0.2-beta18](https://github.com/AMindFlow/CoCo/milestone/1)、[PR #1](https://github.com/AMindFlow/CoCo/pull/1)
  - 下一阶段主线：[Milestone #2 · M22](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)
  - 已建档 Backlog 增强项：[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)（独立审美复核槽位）、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)（受限参数化外部 Harness 代派发接口）、[Issue #6](https://github.com/AMindFlow/CoCo/issues/6)（仓库纳管定期更新的静态 HCI 哲学与参考库）
- **Checkpoint 来源**：手工提炼（无原生 compact；`v0.2.0` 正式交付与跨会话/跨设备交接收口）
- **更新时间**：`2026-12-12 00:05`

## 即时接手

- **已完成进展**：
  - **CoCo `v0.2.0` 交付工程收口（G0 + M0–M21 `COCO-BETA-R1`～`R82`）**：根 [README.md](../../README.md) 提供 6 步 Agent 可执行接入 + 人工 GitHub 配置指引；`.github/workflows/test.yml` 启用 `pytest -n auto` 双平台并行回归（提交 `176a484` 在 [Run 48583498254](https://github.com/AMindFlow/CoCo/actions/runs/48583498254) `ubuntu-latest` / `macos-latest` / `checkout-evidence` 3/3 绿，最终收口提交由 PR #1 触发新一轮 CI）；`.github/workflows/release.yml` 基于 `SOURCE_DATE_EPOCH` 输出字节级确定性 wheel、sdist、`coco-skills.tar.gz` 与 `SHA256SUMS`。
  - **独立上游 `AMindFlow/managit` 已发 `v0.2.0`**：含独立前端渐进式规范 `frontend.md` 与 HCI 感知响应哲学，本机 `~/.local/bin/managit` 已更新至 `0.2.0`。
  - **A/B #12 实证（`Release Inspector` + OpenAI Sites + iPhone 15 Pro 自然语言追改）**：首轮 CoCo 墙钟 `17m04s` 优于 `managit` `20m47s`（-17.8%），双视口（`1440x900` / `393x852`）`coco-ui-probe --strict-ergonomics` 0 告警；全程含二轮追改总墙钟 `30m34s` vs `32m14s`（-5.2%），加权算力 `6.423M` vs `5.920M`（+8.5%，去 5 次滞后唤醒后 +6.5%）。
  - **多 Harness 实机协议结论已入库**：[Codex 宿主笔记](../workflow/codex-harness-notes.md) 记录无分叉 `codex app-server --stdio` 建链、`turn/steer` vs Codex Desktop 私有 `stdio` 隔离边界及 A/B #12 沉淀的 3 项不足。
- **已确认决策（无需重复讨论）**：
  - 根 [AGENTS.md](../../AGENTS.md) 保持英文，项目自有文档使用中文；`managit check --root .` 须 0 错误；PR 合入前移除临时分支交接文件。
  - 坚守 Oracle-first SDD 与异家独立只读复核（Gemini/Claude → `GPT-6 Astra medium`，GPT → `Gemini 4 Neon high`）；代理技术完成最多到 `complete`，仅人类可标记 `verified` 或批准 `main`/Release/分支保护变更。
  - **设计哲学原则**：CoCo 仅提供纯 HCI 设计哲学（激发世界知识）与权威样例参考，不内置固定布局/风格处方；已采纳“方案 B”（大段 Oracle 落盘只读参考文件，取代生硬字符截断）；技能保留“全部开发验证并冻结后再做外部部署，以扩大交出 turn 空隙”。
  - **下一阶段排期**：优先执行 **M22（[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)）**，其后按需排期 [Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)、[Issue #6](https://github.com/AMindFlow/CoCo/issues/6) 以及 `coco-console` Agent 池子代理行可选的完整增删改 UI。
- **下一步直接动作（新会话启动 M22 · [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)）**：
  1. 确认 [PR #1](https://github.com/AMindFlow/CoCo/pull/1) 已合入 `main` 且 `v0.2.0` 已打标后，从最新 `main` 切新特性分支（如 `feat/m22-dsh-agy-wakeup`），按需先读 [Codex 宿主笔记](../workflow/codex-harness-notes.md) 与 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)，在 `docs/specs/spike/` 冻结 M22 规格：覆盖 `dsh` & `agy` 深度宿主适配（受管派发、会话发现、进度可观测、双向异步唤醒）、Codex `app-server` 无分叉会话启动、统一 `WakeupAdapter` 能力分级（支持端点 `turn/steer` 插队 + 默认 Desktop 过期唤醒抑制 `suppressed_stale` / `notify_on` 模式）、二轮演进跨基线对齐以及 `coco-ui-probe` 对 `sr-only` 输入与 `<dialog>` 背景遮挡的边界误报收敛。
  2. 先由独立 Test 编写红测 Oracle，经 Leader 复核后并行实现、双向异家只读复核并跑通全量并行回归。
  3. 若在全新设备接手：先重登 `gh` / `codex` / `agy` 并按需从原机加密备份恢复 `~/.agent/delivery` 私有凭据（严禁入库）。
- **待按需读取路径**：
  - [当前状态](../project/current-state.md)、[项目路线图](../project/roadmap.md)
  - [Codex 宿主笔记](../workflow/codex-harness-notes.md)（启动 M22 必读）
  - [接续交接](../project/Continuation_Handoff.md)（仅在核查 2026-12-02 历史演示仓 `CoCo-demo-codex` / `CoCo-demo-dsh` 时按需读取）
- **验证入口**：
  - 文档治理：`managit check --root .`（须 0 error）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（基线 `1,219 passed, 13 skipped, 52 subtests passed`）
  - 本地控制台预览：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅 `127.0.0.1` 回环）

## 未决风险与阻塞

- **本机专有状态不可通过 Git 传递**：GitHub App 私钥、Review PAT 与历史演示运行态位于原 Mac 本机私有目录（已与脱敏跨机清单分开打包于仓库外），换机须通过加密离线渠道导入并重新完成宿主 CLI 登录。
- **既有历史硬门禁（严禁违背）**：`CoCo-demo-codex` PR #2 存在 1 个历史 `UNKNOWN` 推送作业待人工明确批准补偿（**严禁重推或清空 `UNKNOWN`**）；`CoCo-demo-dsh` Candidate PR #3 晋升与发布须另行授权；AC-010 结构化 Review 模式在真实服务尚未确认，保持阻断；`archive/handoff-20261202/*` 归档分支仅作历史保全，严禁批量合入或删除。
- **`AMindFlow/CoCo` 远端保护**：`main` 经典保护含历史配置的 `CoCo promotion gate [refs/heads/main]`（App `5993706`）且启用 `enforce_admins: true` 与 Ruleset `CoCo native merge queue main`；任何远端保护调整均须人类显式授权。
