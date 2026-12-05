---
summary: 保存 CoCo 主线跨会话交接基线、活跃开发与治理分支路由以及未决授权边界。
read_when:
  - 新会话接手 CoCo 主线或查找当前活跃分支的交接文档
  - 准备 git push 前核对主线跨会话交接基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)。并行分支与独立工作树使用 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护，避免争用本文件。

## 基线信息

- **当前分支**：`main`（初始化基线 `6e0c559`，尚无产品源码合并）；活跃开发分支为 `feature/controller-v1`（`34b7200`，draft [PR #1](https://github.com/AMindFlow/CoCo/pull/1)）；特性分支与并行工作树按 [交接与续作规范](conventions/handoff.md) 维护各自 `docs/.agent/handoffs/<branch-or-workpack>.md`。
- **关联工作提交**：`34b7200`（`feature/controller-v1` 开发基线）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../specs/spike/controller.md)、[github-baseline.md](../specs/spike/github-baseline.md)。
- **Checkpoint 来源**：手工提炼（G0 治理迁移初始化）
- **更新时间**：`2026-12-05 00:20`

## 即时接手

- **已完成进展**：
  - CoCo 开发基线位于 `feature/controller-v1@34b7200`（原 2026-12-02 换宿主现场完整保留于 [接续交接](../project/Continuation_Handoff.md)）。
  - G0 治理迁移已按 `AMindFlow/managit@9f44dbe` 建立英文根入口、项目基线、需求总览、维度规格映射、安全受控的审阅/合入门禁与双路径交接规范。
- **已确认决策**：
  - 根 [AGENTS.md](../../AGENTS.md) 保持英文，项目自有文档使用中文；`managit check --root .` 须 0 错误。
  - PR 审阅采用 `@codex review` + 标记（本地异家降级：Gemini → `GPT-6 Astra medium`，GPT → `Gemini 4 Neon high`；超时保持阻断，未经人工显式豁免不跳过）；合入策略采用 `human-gated L1/L2/L3`（能力不足默认阻塞，降级及 `main` 合入均须明确人工授权）。
  - 代理技术完成最多到 `complete`，只有人工可标记 `verified`；未知外部写入必须先只读对账。
- **下一步直接动作**：
  - 若当前在特性分支或并行 worktree 工作，先检查该分支对应的 `docs/.agent/handoffs/<branch-or-workpack>.md`（存在时优先加载，不存在时以本文件与 [当前状态](../project/current-state.md) 为冷启动回退）。
  - 后续实质产品工作从已复核的治理基线派生，按 [项目路线图](../project/roadmap.md) 进入 M0–M1 内测整改。
- **待按需读取路径**：
  - [当前状态](../project/current-state.md)
  - [项目路线图](../project/roadmap.md)
  - [接续交接](../project/Continuation_Handoff.md)（查 2026-12-02 历史演示仓与授权细节时按需读取）
- **验证入口**：
  - 文档防漂移检查：`managit check --root .`
  - 产品测试套件：`.venv/bin/python -m pytest -q`

## 未决风险与阻塞

- `main` 尚无已批准的 CI workflow 基线，且无自动合入 `main`、tag、Release 或修改远端保护的授权。
- `CoCo-demo-codex` PR #2 存在 1 个 `UNKNOWN` 推送作业待明确批准补偿推送（严禁重推）；AC-010 结构化 Review 输出在真实服务尚未确认，保持阻断。
- `docs/requirements/overview.md` 中历史需求的 GitHub Issue 链接尚待后续同步。
