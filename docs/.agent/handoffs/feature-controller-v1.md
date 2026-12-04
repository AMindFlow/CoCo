---
summary: 保存 feature/controller-v1 分支在 G0 治理迁移同步与 M0–M1 内测整改前的跨会话即时交接状态。
read_when:
  - 在 feature/controller-v1 分支续作 M0–M1～M4 产品开发
  - 核对 G0 治理提交 8202242 推送基线与分支未决边界
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`8202242`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../../specs/spike/controller.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **Checkpoint 来源**：手工提炼（无原生 compact）
- **更新时间**：`2026-12-05 01:25`

## 即时接手

- **已完成进展**：
  - G0 治理迁移提交 `8202242` 已并入 `feature/controller-v1`，通过 `managit check --root .`（0 错误，5 历史长基线软告警）及独立只读 `GPT-6 Astra (medium)` 复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2）。
  - 本机 `.venv`（含 `deliveryctl` / `deliveryd` / `delivery-mcp`，`cli.github_setup` 可通过模块入口运行）与三模型协作环境（Gemini 4 + Claude Opus 5.5 + Codex MCP）均已核验就绪。
- **已确认决策**：
  - 根 [AGENTS.md](../../../AGENTS.md) 保持英文，其余项目自有文档使用中文；`docs/specs/spike/*.md` 采用目录与文件名路由，不写 YAML frontmatter。
  - 实质产品改动严格按“规格写入 `spike/` → 独立 Test 编写 Oracle/Tests → Leader 复核 → 独占 worktree 并行实现 → 异家独立只读审查 → 全量回归与 `managit check`”推进。
  - 连续推进路线为 M0–M1 → M2 → M3 → M4；代理交付最高为 `complete`，`verified`、`main` 晋升与正式 Release 均由人类确认。
- **下一步直接动作**：
  - 推送 `feature/controller-v1`（含 `8202242` 与本交接提交）同步 PR #1。
  - 在 [controller.md](../../specs/spike/controller.md) 与 [github-baseline.md](../../specs/spike/github-baseline.md) 细化 M0–M1（R1/R2/R3）可观察验收合同并同步项目基线。
  - 启动三路独立 Test Oracle 工作树（`WP-M1-R1-Test`、`WP-M1-R2-Test`、`WP-M1-R3-Test`）验证 `EXPECTED_RED` 后交 Leader 复核。
- **待按需读取路径**：
  - [当前状态](../../project/current-state.md)
  - [项目路线图](../../project/roadmap.md)
  - [controller.md](../../specs/spike/controller.md)
  - [github-baseline.md](../../specs/spike/github-baseline.md)
- **验证入口**：
  - 文档治理检查：`managit check --root .`（最近实测 0 错误，5 软告警）
  - 基线测试套件：`.venv/bin/python -m pytest -q`（当前收集 522 条基线用例）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
