---
summary: 保存 feature/controller-v1 在 M12/M13（Beta 9/10，候选 05e7e4a）技术完成及跨领域 A/B #3/#4 对照实测后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 9/10 交付成果、A/B #3/#4 对照数据或规划下一轮优化（如压缩壁钟耗时）
  - 核对 M13 候选 05e7e4a 的 20 项契约与加固测试、全量 1,089 passed 实测、双向异家只读复核与 A/B #4 实证
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M13 代码候选 `05e7e4a`（规格 `664d70b` → 独立 Oracle `9dc6f2f` → 双轨集成 `adf9947` → 审查加固 `0ce4a00` / `05e7e4a` → 文档 `ae4b2d8`）；M12 基线 `05d5eb5`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[autonomous-wave-and-aesthetic-gate.md](../../specs/spike/autonomous-wave-and-aesthetic-gate.md)、[parallel-decomposition-and-composition.md](../../specs/spike/parallel-decomposition-and-composition.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M12/M13 两轮优化与 A/B #3/#4 对照闭环交付）
- **更新时间**：`2026-12-08 04:27`

## 即时接手

- **已完成进展（G0～M13 `COCO-BETA-R1`～`R47` 全部达成 `approved / complete`）**：
  - **M13 / Beta 10（`05e7e4a`）**：11 项独立契约 + 9 项加固回归 + 全量 **`1089 passed, 13 skipped, 52 subtests passed in 1087.27s`**（0 失败）；双向异家只读审查（`gemini-4-neon-high` + `gpt-6-astra medium`）与全量防过拟合审计一致签发 **`PASS`**；`/tmp/coco-trial-bundle-v10` 非编辑 wheel 洁净室自检全通过。
  - **跨领域 A/B #3（`Reconcile Lite`，Beta 9）与 A/B #4（`PromptLab Arena`，Beta 10）实测结果**：
    - **A/B #3（Beta 9）**：CoCo `23.25M`（`4,543.0K` 加权，`37m46s`，58 测试；Worker 仅 `2.08M`）vs `managit` `11.26M`（`2,388.1K` 加权，`9m58s`，9+7 测试），暴露外层 3 项通用瓶颈导入 M13。
    - **A/B #4（Beta 10，跨领域全栈 oMLX）**：CoCo **`11.41M` Token**（8 会话、167 API、加权算力 **`2,719.2K`**、`33m48s`、37/37 零依赖测试、双视口 `ui_probe` PASS、首轮 `t-oracle` 一次直出、单调用 `wave.advance` 合并验证一次全绿、69s `reopen_completed_local` 原地修复线上 `502`）vs `managit` **`20.48M` Token**（6 会话、270 API、加权算力 **`3,896.6K`**、`16m52s`、19+4 测试、双视口 PASS）；**CoCo 总 Token 低于 `managit` 44.3%、加权算力低 30.2%、API 调用少 38.1%**，两仓及 Git 历史均通过零密钥泄露扫描，4 个 OpenAI Sites 私有站点匿名访问均 `401`，零残留后台进程。
- **下一步待人类决策**：
  1. 人类远程体验 A/B #3 与 A/B #4 共 4 个私有 OpenAI Sites 站点，评估交互细节与视觉体验；
  2. 决定是否针对剩余壁钟耗时（`t-oracle` 5m 串行 + 重 Worker 12.7m + 35 次 PTY `wait` 重入）与原子拆解任务名对齐摩擦继续推进 M14，或对 `feature/controller-v1`（`05e7e4a`）进行人工 `verified` 与晋升审阅。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q -p no:cacheprovider`（`1089 passed, 13 skipped, 52 subtests passed`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
