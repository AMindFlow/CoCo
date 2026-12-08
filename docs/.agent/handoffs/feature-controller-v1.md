---
summary: 保存 feature/controller-v1 在 M15（Beta 12，候选 da99b4a）技术完成、洁净室自检及 A/B #6 PromptLab Arena v3 对照实测后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 12 交付成果、A/B #6 对照数据（视觉工艺、真图复核闭环与成本归因）或规划下一轮优化
  - 核对 M15 候选 da99b4a 的全量回归、双向异家只读复核、防过拟合审计与 A/B #6 实证
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M15 代码候选 `da99b4a`（规格 `1c4f18c` → 独立 Oracle `22abfb6` → 双轨集成 `5135ef5` → 双向审查加固 `59e9029` → FIFO 非阻塞加固 `da99b4a`）；M14 基线 `8278c3f`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[design-exemplars-and-visual-qa.md](../../specs/spike/design-exemplars-and-visual-qa.md)、[world-knowledge-design-and-pruned-qa.md](../../specs/spike/world-knowledge-design-and-pruned-qa.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M15 Beta 12 交付与 A/B #6 对照闭环完成）
- **更新时间**：`2026-12-08 14:15`

## 即时接手

- **已完成进展（G0～M15 `COCO-BETA-R1`～`R55` 全部达成 `approved / complete`）**：
  - **M15 / Beta 12（`da99b4a`）**：10 项独立契约 + 5 项加固回归；`da99b4a` 全量 **`1132 passed, 13 skipped, 52 subtests passed in 1526.03s`**（0 失败）；双向异家只读审查（`gemini-4-neon-high` 双切片 + `gpt-6-astra medium` `5135ef5`/`59e9029`/`da99b4a` 复审）及防过拟合审计一致签发 **`PASS`**（0 P0–P3）；`/tmp/coco-trial-bundle-v12` 非编辑 wheel 洁净室自检全通过（验证目录/提示、真图脱敏持久化与 `0600` 权限、未复核/`NEEDS_POLISH` 拦截、重试带图重开与 `PASS` 冻结，零残留 daemon）。
  - **A/B #6（`PromptLab Arena` v3，远端 `gpt-6.2-sol ultra` 双臂盲测）**：
    - **CoCo Beta 12（`ab6-arena-coco @ b5ba3ae`）**：`36m18s`、9 会话、297 API、`25.28M` 总 Token（`5,266.7K` 加权；其中实际 7 路 CoCo Worker 仅 **`4.86M`**，外层 PTY 41 次 `wait` 占 `17.83M` 另派生 1 个外层 Chromium 子代理 `2.59M`）；`t-oracle` 冻结 `workbench` 原型 + Linear/Vercel/Refactoring UI/Radix Themes `design_brief`、7 `"behavior"` + 1 `"craft"` 决策与 6 项验证计划（**7 项剪枝 Node 测试 `282ms`、0 运行时依赖**）；Leader 调用 `verification.screenshots` + `view_image` 检视真实渲染图并签发 `NEEDS_POLISH`，重开 1 轮 UI 打磨（重试 Worker 实测看图修复全部 4 项问题），最终双视口 `1440×900` 与 `390×844` **`strict_ergonomics` 零阻断零告警（`signals=[]`、`column_bottom_gap_px=0`、`max_border_nesting=1`）** 并签发 `PASS` 冻结。
    - **`managit`（`ab6-arena-managit @ 42eff40`）**：`19m45s`、5 会话、209 API、`17.98M` 总 Token（`3,297.2K` 加权；4 路子代理 `4.09M`）；`managit check` 0 错误、12 项 Node 测试（`215ms`）+ 3 项 Chromium 测试；真机双视口实测暴露首次加载变量框全空、未样式化原生 `<select>`、顶栏绿灯与配置卡报错状态矛盾、遮挡页面内容的提示条及移动端 `A4_FOCAL_COUNT` 与非吸顶 CTA，且本地无环境变量启动直接 `exit 1`。
    - **安全与部署核验**：两仓及全 Git 历史均通过 10 项凭据零泄露扫描，双 OpenAI Sites 私有站点首页与 `/api/models` 匿名访问均 `401`，零残留后台进程。
- **下一步待人类决策**：
  1. 人类远程体验 A/B #6 两个私有 OpenAI Sites 站点，裁定 Beta 11 → Beta 12 的 UI 美术风格、易用性与工艺跃升；
  2. 决定是否针对 CoCo 外层远端 PTY `wait` 重入与多余外层 QA 子代理做成本瘦身，或对 `feature/controller-v1`（`da99b4a`）进行人工 `verified` 与晋升审阅。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q -p no:cacheprovider`（`da99b4a`: `1132 passed, 13 skipped, 52 subtests passed in 1526.03s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
