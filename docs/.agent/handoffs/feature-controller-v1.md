---
summary: 保存 feature/controller-v1 在 M14（Beta 11，候选 8278c3f）技术完成、洁净室自检及 A/B #5 PromptLab Arena 对照实测后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 11 交付成果、A/B #5 对照数据（体验、测试剪枝与成本归因）或规划下一轮优化
  - 核对 M14 候选 8278c3f 的全量回归、WCAG 2.5.8 加固、双向异家只读复核与 A/B #5 实证
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M14 代码候选 `8278c3f`（规格 `772a1d8` → 独立 Oracle `b6a0feb` → 双轨集成 `1132555` → 审查加固 `75f53fa`/`17be0cd` → WCAG 2.5.8 加固 `50ac96b`/`3a8837d`/`8278c3f`）；M13 基线 `05e7e4a`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[world-knowledge-design-and-pruned-qa.md](../../specs/spike/world-knowledge-design-and-pruned-qa.md)、[autonomous-wave-and-aesthetic-gate.md](../../specs/spike/autonomous-wave-and-aesthetic-gate.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M14 Beta 11 交付与 A/B #5 对照闭环完成）
- **更新时间**：`2026-12-08 11:52`

## 即时接手

- **已完成进展（G0～M14 `COCO-BETA-R1`～`R51` 全部达成 `approved / complete`）**：
  - **M14 / Beta 11（`8278c3f`）**：11 项独立契约 + 17 项加固回归；`17be0cd` 全量 **`1117 passed, 13 skipped, 52 subtests passed in 1435.79s`** + `8278c3f` M11–M14 **`103 passed in 183.97s`**（0 失败）；双向异家只读审查（`gemini-4-neon-high` 双切片 + `gpt-6-astra medium` `17be0cd` & `8278c3f` 复审）及防过拟合审计一致签发 **`PASS`**（0 P0–P3）；`/tmp/coco-trial-bundle-v11` 非编辑 wheel 洁净室自检全通过（零残留 daemon）。
  - **A/B #5（`PromptLab Arena` v2，远端 `gpt-6.2-sol ultra` 双臂盲测）**：
    - **CoCo Beta 11（`ab5-arena-coco @ 11d113e`）**：`30m58s`（较 Beta 10 降 `2m50s`）、10 会话、309 API、`26.02M` 总 Token（`5,245.6K` 加权；其中 8 路 Worker 仅 **`5.63M` / `1,604.7K`**，外层因远端 PTY 45 次 `wait` 重入占 `18.90M`）；`t-oracle` 冻结 7 条世界知识 `design_decisions` 与 6 项 `verification_plan`，测试由 37 项精准剪枝至 **9 项表驱动 Node 测试（-75.7%）**且成功拦截 1 次真实 API 结构变更；托管 `ui_probe.server` + `strict_ergonomics` 首轮自动捕获 `A9_DISABLED_NO_REASON` 并定向修复，最终 **双视口 `strict_ergonomics` `PASS`（0 阻断）**，首屏即开箱预填变量示例、带本地隐私信任提示与 `oMLX 未配置/重试连接` 恢复操作、无往返滚屏。
    - **`managit`（`ab5-arena-managit @ 1a7b13c`）**：`16m25s`、5 会话、252 API、`17.89M` 总 Token（`3,504.2K` 加权；4 路子代理 **`5.94M` / `1,207.7K`**）；`managit check` 0 错误、15+3 测试；但客观 `strict_ergonomics` 审计在 `1440×900` 触发 **`A9_DISABLED_NO_REASON`（`FAIL`）** 且默认示例模板未展示动态变量表单；优势为桌面首屏主 CTA 位于 900px 折线内（CoCo 主 CTA 超出折线 32px）。
    - **安全与部署核验**：两仓及全 Git 历史均通过 10 项凭据零泄露扫描，双 OpenAI Sites 私有站点首页与 `/api/models` 匿名访问均 `401`，零残留后台进程。
- **下一步待人类决策**：
  1. 人类远程体验 A/B #5 两个私有 OpenAI Sites 站点，对比 Beta 10 → Beta 11 实际交互与视觉提升；
  2. 决定是否进一步压缩 CoCo 外层远端 PTY `wait` 重入开销与首屏 CTA 折线余量，或对 `feature/controller-v1`（`8278c3f`）进行人工 `verified` 与晋升审阅。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q -p no:cacheprovider`（`17be0cd`: `1117 passed, 13 skipped`；`8278c3f` M11–M14: `103 passed`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
