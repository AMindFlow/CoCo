---
summary: 保存 feature/controller-v1 在 Milestone #1（v0.2-beta18，候选 00afc96 / 文档 690e2b6）收口与 A/B #12 验收后的跨会话交接，指向下一阶段 M22（dsh 与 agy 深度适配及防滞后唤醒）。
read_when:
  - 新会话在 feature/controller-v1 接手 CoCo 开发并启动 M22（dsh & agy 宿主深度适配与防滞后唤醒）
  - 核对 Milestone #1（v0.2-beta18）收口基线、A/B #12 结论、Codex 协议笔记与未决人工门禁
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：代码候选 `00afc96`（M21 Beta 18，`COCO-BETA-R79`～`R82`）；交付与文档同步 `534d106`（面向未接入 Agent 的分步接入 [README.md](../../../README.md)、先冻结再部署与让出 turn 技能引导、[Codex 宿主笔记](../../workflow/codex-harness-notes.md) A/B #12 三项待办、`coco-console` 按钮样式修正，经 `gpt-6-astra medium` `PASS`）；`managit` 独立仓库 `feature/frontend-conventions`（`2112a24` / `9153b29`）已重装至 `~/.local/bin/managit`
- **关联 Issue / PR / Milestone**：
  - 收口基线：[Milestone #1 · v0.2-beta18](https://github.com/AMindFlow/CoCo/milestone/1)、[PR #1](https://github.com/AMindFlow/CoCo/pull/1)
  - 下一阶段追踪：[Milestone #2 · M22](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（历史接续入口：[Issue #2](https://github.com/AMindFlow/CoCo/issues/2)）
- **Checkpoint 来源**：手工提炼（Milestone #1 收口与交接准备）
- **更新时间**：`2026-12-10 15:08`

## 即时接手

- **Milestone #1（G0 + M0–M21 `COCO-BETA-R1`～`R82`）已完成并验证**：
  - **全量并行回归**：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider` → **`1,216 passed, 13 skipped, 52 subtests passed`**（0 失败）。
  - **文档治理校验**：`~/.local/bin/managit check --root .` → **`0 error(s)`**（5 条历史长基线软告警）。
  - **A/B #12 实证（`Release Inspector` + OpenAI Sites + iPhone 15 Pro 自然语言追改）**：
    - 首轮建项 + 部署 CoCo Beta 18 墙钟 **`17m04s`** 优于 `managit` `20m47s`（-17.8%），总加权算力基本打平（`3.288M` vs `3.292M`）；R79 代理透传使 5 次 `agy_exec` 0 次挂死且 Hydrogen + GPT 核心 + GPT 测试三路真并发；产出的 Master–Detail 工作台在 `coco-ui-probe --strict-ergonomics` 双视口（`1440x900` / `393x852`）均 0 告警（`hidden_overridden_count = 0`）。
    - 二轮自然语言移动端追改顺利冻结 `rc2-mobile` 并更新线上；全程总墙钟 CoCo `30m34s` 优于 `managit` `32m14s`（-5.2%），总加权算力 `6.423M` vs `5.920M`（+8.5%，去 5 次滞后唤醒后 +6.5%）。
- **已沉淀复用知识与 3 项待办不足**：[codex-harness-notes.md](../../workflow/codex-harness-notes.md) 已记录实机验证过的两项协议结论（无分叉 `app-server` 建链、`turn/steer` vs Desktop `stdio` 隔离边界）以及 A/B #12 待下一会话推进的 **3 项不足**：
  1. 滞后 `queue` 僵尸唤醒浪费（5 次连发 `1.12M` raw / `115.3K` weighted）→ M22 补过期唤醒抑制、通知模式区分与可控端点 `turn/steer`；
  2. 二轮自然语言追改跨基线拒派摩擦（二轮 `+2m03s` / `+507K` weighted）→ M22 增强共享基线引导与重绑；
  3. `coco-ui-probe` 对 `sr-only` 隐藏文件输入（`H3_SMALL_TARGET`）与打开 `<dialog>` 背景遮挡（`H2_OCCLUDED_CTA`）的边界误报 → M22 细化豁免。
- **下一会话直接动作（启动 M22 · [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)）**：
  1. 调研并冻结 M22 规格（`docs/specs/spike/`），覆盖：`dsh` 与 `agy` 宿主深度适配（受管派发、会话发现、进度可观测、双向异步唤醒与能力分级 `steer / queue / resume`）、CoCo 侧过期唤醒抑制与去重（消除 A/B #12 中 5 次滞后僵尸通知）及 `wave.start` 通知模式区分、以及二轮追改跨基线对齐与 `ui_probe` `sr-only`/弹窗遮挡边界收敛。
  2. 先由独立 Test 冻结红测 Oracle，再并行实现、双向异家只读复核与全量回归。
- **验证入口**：
  - 文档治理：`~/.local/bin/managit check --root .`
  - 全量回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`

## 未决风险与阻塞

- **主分支与发版硬门禁**：`main` 仍停留在初始化基线 `6e0c559`；将 `feature/controller-v1`（[PR #1](https://github.com/AMindFlow/CoCo/pull/1)）合入 `main`、打 Tag 或发布 GitHub Release 均须等人类明确授权（目前以 [Milestone #1](https://github.com/AMindFlow/CoCo/milestone/1) 完成阶段收口）。
- **既有演示仓遗留项**：`CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结（严禁重推或清空 `UNKNOWN`）；AC-010 结构化 Review 模式保持阻断；触发远端评论仅用 `@codex review` 与操作标记。
