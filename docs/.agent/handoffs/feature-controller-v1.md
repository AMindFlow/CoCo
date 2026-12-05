---
summary: 保存 feature/controller-v1 分支在 M6（Beta 3 二轮外部盲测 C01–C10 全量收敛）技术完成、双向异家审查 PASS 并同步远端的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 3 三轮盲测反馈、进行人工 verified 签收或拍板 main 晋升
  - 核对 M6 候选 a65ef2f 的全量 872 项测试（859 passed, 13 skipped, 0 warnings）与双向异家审查 PASS 回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`96dc53b`（M6 代码候选 `a65ef2f` + M6 治理文档与路线图同步 `96dc53b`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[onboarding-and-usability.md](../../specs/spike/onboarding-and-usability.md)、[remote-delivery.md](../../specs/spike/remote-delivery.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M6 / Beta 3 阶段闭环）
- **更新时间**：`2026-12-05 12:35`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0～M5（`COCO-BETA-R1`～`R15`）**：已全部技术完成并同步至 `origin/feature/controller-v1`。
  - **M6 / Beta 3（`COCO-BETA-R16`～`R19`，闭环二轮外部用户盲测全部 C01–C10）**：代码候选 **`a65ef2f`**（规格 `7c0fb8f` + 独立 Oracle `ba95048` + 实现 `f638eab` + 审查收敛 `38104c2` / `a65ef2f`）：
    - **独立契约 Oracle（60 项用例，2,127 行）**：`tests/test_m6_r16_r18_oracle_verification_contracts_contract.py`（44 项，Codex `gpt-6-astra medium`）与 `tests/test_m6_r17_r18_r19_console_brief_docs_contract.py`（16 项，Gemini 4，含 Node 执行真实 `app.js` 验证 `2→3→2` 服务器响应解包、一次性 `/auth?ticket` 与 `project.brief` 五态导航）。
    - **三模型独占 worktree 并行实现与审查收敛至 `a65ef2f`**：
      1. Codex `gpt-6.2-sol (high)`（Track A）：修复 `_new_oracle` 匹配真实 Runner Git 产出条目及 `required_object_refs` 并输出结构化 `ORACLE_NOT_READY`/`STATE_CONFLICT` 详情（C01/C06）；`_fetch_oracle` 自动展开 `git_commit` 回执的 patch 正文传给受管 Develop；`verification.local` 新增 `python_executable`、项目 `.venv` 探测、隔离目录 `pytest` 探活与 `TEST_RUNNER_UNAVAILABLE` 无缓存污染恢复（C08）；补全 `subagent.status` 等 15 条运维命令契约（C05）。
      2. Gemini 4（Track B + 审查收敛）：`console_server.py` 实现严格一次性 `GET /auth?ticket=...` 兑换（`HEAD` 不消费、重放 `403 AUTH_REQUIRED`、保留 Cookie 会话与头认证，C04）；`intent.py` 实现前置条件感知的 `project.brief.next_actions` 五态导航（`REGISTER_ORACLE`、`REVIEW_ORACLE`、带 `workspace_prepare` 的 `DISPATCH_TASK`、Git base 对齐且排除 analysis 的 `VERIFY_LOCAL`、与核心预算对齐的 `RETRY_FAILED_VERIFICATION`），并将 `task.dispatch` 默认重试预算提升至每候选 3 次（避免单候选 `task.retry` 必撞 `RETRY_EXHAUSTED`）；对齐 `skills/` 中 `daemon.stop`、动态 `task_revision`、`python_executable`、默认 `gpt-6-astra/medium` 与 CLI/MCP 字段映射（C03/C06/C07/C09/C10）。
      3. Claude Opus 5.5 (`claude-opus-5-5-high`)（Track C）：`app.js` 通过 `unwrapResult()` 统一解包 `{"accepted": true, "result": {...}}`（兼顾平坦响应），修复真实页面 Dry-Run 差异表与 Apply 新修订/备份展示，并完善 `REGISTER_ORACLE`/`RETRY_FAILED_VERIFICATION` 指引渲染，严格 CSP 零违规（C02）。
    - **双向独立异家只读交叉审查全部通过（绑定确切候选 `a65ef2f`）**：
      - Gemini 4 只读 `research` 审 Track A：`PASS_WITH_MINOR_NOTES`（0 P0–P2，4 项 P3 全部收敛修复）。
      - Codex `gpt-6-astra (medium, read-only)` 审 Track B/C 及最终收敛补丁 `a65ef2f`：**`PASS`**（0 P0–P3）。
    - **全量回归**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q`：**`859 passed, 13 skipped, 52 subtests passed in 726.35s`**（0 失败、0 错误、**0 警告**）。
- **下一步直接动作**：
  1. 构建隔离非可编辑 wheel 试用包 Beta 3（`/tmp/coco-trial-bundle-v3`）并执行完整洁净室端到端自检（覆盖真实 `oracle.register`、`verification.local` 红绿 Bug 门禁、`task.retry`、控制台一次性 ticket 与 `2→3→2` Dry-Run/Apply），随后派发 Codex Desktop 三轮无项目盲测。
  2. 收集三轮盲测报告后，由项目负责人拍板 `verified` 签收、`AMindFlow/CoCo` `main` 晋升档位（L1/L2/L3）、`CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送处置及正式 Release。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（872 项收集：`859 passed, 13 skipped, 52 subtests passed`，0 失败、0 警告）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
