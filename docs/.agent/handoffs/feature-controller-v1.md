---
summary: 保存 feature/controller-v1 分支在 M9（Beta 6 五轮外部盲测 2 P1 + 3 P2 + 2 体验项全量收敛）技术完成、双向异家审查收敛并同步远端的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 6 六轮盲测反馈、进行人工 verified 签收或拍板 main 晋升
  - 核对 M9 候选 da3eec4 的 50 项 M9 契约、全量 1,009 项测试（996 passed, 13 skipped）与双向异家只读复核回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`6ded237`（M9 代码候选 `da3eec4` + M9 治理文档与路线图同步 `6ded237`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[integration-runner-mcp-hardening.md](../../specs/spike/integration-runner-mcp-hardening.md)、[retry-observability-and-delivery.md](../../specs/spike/retry-observability-and-delivery.md)、[onboarding-and-usability.md](../../specs/spike/onboarding-and-usability.md)、[remote-delivery.md](../../specs/spike/remote-delivery.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M9 / Beta 6 阶段闭环）
- **更新时间**：`2026-12-06 04:15`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0～M8（`COCO-BETA-R1`～`R27`）**：已全部技术完成并同步至 `origin/feature/controller-v1`（五轮盲测 0 P0、1,636 passed、5 份不可变回执，并暴露 2 P1 + 3 P2 + 2 体验项转入 M9）。
  - **M9 / Beta 6（`COCO-BETA-R28`～`R31`，闭环五轮外部用户盲测全部反馈）**：代码候选 **`da3eec4`**（规格 `842d9f9` + 独立 Oracle `6b9a476` + 三轨并行实现 `1460cee` + 双向异家审查加固 `639265d` / `e28eac6` / `da3eec4`）：
    - **独立契约 Oracle 与加固用例（50 项用例）**：`tests/test_m9_r28_r29_integration_and_runner_reliability_contract.py`（22 项，Codex `gpt-6-astra medium` + 加固用例）与 `tests/test_m9_r30_r31_mcp_baseline_diagnostics_isolation_contract.py`（28 项，Gemini 4，含真实 `LocalDelivery` + stdio MCP JSON-RPC、二轮基线对齐防呆、`handoff.export`/`recover.plan` 便携性与 `PR_TREE_MODE_UNSUPPORTED` 路径回归）。
    - **三轨独占 worktree 并行实现与审查收敛至 `da3eec4`**：
      1. Codex `gpt-6.2-sol (high)`（Track A1）：`controller/runner.py` 捕获 macOS XNU zombie 导致的 `killpg` `PermissionError`、超时/取消退化直杀 `process.kill()` 并加 5s 回收上限、新增 `stage` 阶段脱敏 `runner-fault.json`、裸密钥脱敏与 `main()` 脱敏退出；`controller/macos_runner.py` 配置私有 `StandardErrorPath`（`runner-stderr.log`）；`controller/daemon.py` 在 `missing_receipt` `LOST` 路径以 `O_NOFOLLOW` + `st_nlink == 1` + 丢弃首条残行的 64 KiB 尾部读取并脱敏持久化 `diagnostic_ref` 与可读 `error`；`controller/core.py` 补齐 `credential.issue` operator 权限前置与 `session.yield` 结构化字段类型校验。
      2. Codex `gpt-6-astra (medium)`（Track A2）：`controller/intent.py` 基于 `git cherry <target_head> <commit>` 计算目标分支感知的无冲突跨轮 `recommended_integration_commands`、`project.brief` 自动推断二轮共享 `base_commit` 与非冲突分支名 `coco/<task_id>-r{rev}`、`task.dispatch` 派发前拦截错基线（`DEPENDENCY_UNSATISFIED`）、首屏 `RETRY_BLOCKED_TASK` 与任务 `last_error` 透传 `result_error`/`diagnostic_ref` 并防悬空凭据标签破坏 JSON；`controller/context.py` 保留 pytest 收集/导入/语法根因行；`controller/local_verification.py` 输出结构化 `isolation` 与 `required_cases_mode` 且便携对象剥离宿主绝对路径，保持 `handoff.export`/`recover.plan` 零违规；`controller/outputs.py` 在 `PR_TREE_MODE_UNSUPPORTED` 中显式指明冲突路径。
      3. Gemini 4（Track B + 审查收敛）：`mcp_facade.py` 支持 `--home <PATH>`（拒绝空值、覆盖 `COCO_HOME` 并严格保留 `COCO_TOKEN` 鉴权与作用域隔离）；`controller/command_contracts.py` 为 `credential.issue`/`session.bind`/`session.yield` 补齐完整公开契约与示例，精确描述 `verification.local` 的 AST `test_*` 自动发现语义；同步更新 `skills/{common.md,roles/leader.md,roles/test.md}` 与 `adapters/cli_harnesses.py` 的 Worker Runner 提交/`$TMPDIR`/禁符号链接指引。
    - **双向独立异家只读交叉审查收敛（绑定确切候选 `da3eec4`）**：
      - Gemini 4 只读 `research` 审 Codex Track A1+A2（`1460cee`）：2 P1 + 3 P2 + 3 P3 全部在 `639265d` 收敛并通过新增回归测试。
      - Codex `gpt-6-astra (medium, read-only)` 审 Gemini Track B（`1460cee`）及加固提交（`639265d` → `e28eac6` → **`da3eec4`**）：全部发现逐一关闭，最终复审 **`da3eec4`** 为 **`PASS`**（0 findings）。
    - **全量回归实测**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q`（候选 **`da3eec4`**）实测 **`996 passed, 13 skipped, 52 subtests passed in 961.37s`**（0 失败、0 警告）。
- **下一步直接动作**：
  1. 构建隔离非可编辑 wheel 试用包 Beta 6（`/tmp/coco-trial-bundle-v6`）并执行完整洁净室端到端自检，随后通过远程 Codex CLI（`--remote`）发起六轮盲测（工作区隔离在已备份清空的 `CoCo-deprecated` 新建子目录内）。
  2. 收集六轮盲测报告：若 Codex 判定已达“可由人类进行实际核验”标准则提前收尾汇报；否则按授权上限继续推进至多 3 轮开发-测试循环。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（1,009 项收集：`996 passed, 13 skipped, 52 subtests passed`，0 失败、0 警告）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
