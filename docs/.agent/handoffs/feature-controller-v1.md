---
summary: 保存 feature/controller-v1 分支在 M7（Beta 4 三轮外部盲测 P0-01/P1-01/P1-02/P2-01～05 全量收敛）技术完成、双向异家审查 PASS 并同步远端的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 4 四轮盲测反馈、进行人工 verified 签收或拍板 main 晋升
  - 核对 M7 候选 a9d1352 的全量 905 项测试（892 passed, 13 skipped, 0 warnings）与双向异家审查 PASS 回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`db0c32c`（M7 代码候选 `a9d1352` + M7 治理文档与路线图同步 `db0c32c`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[onboarding-and-usability.md](../../specs/spike/onboarding-and-usability.md)、[remote-delivery.md](../../specs/spike/remote-delivery.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M7 / Beta 4 阶段闭环）
- **更新时间**：`2026-12-05 14:30`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0～M6（`COCO-BETA-R1`～`R19`）**：已全部技术完成并同步至 `origin/feature/controller-v1`。
  - **M7 / Beta 4（`COCO-BETA-R20`～`R23`，闭环三轮外部用户盲测全部 P0-01/P1-01/P1-02/P2-01～05）**：代码候选 **`a9d1352`**（规格 `48313c1` + 独立 Oracle `729d269` + 实现 `df2ae33` + 审查收敛 `993b1c3` / `8824fa1` / `9810ccd` / `a9d1352`）：
    - **独立契约 Oracle（33 项用例，1,623 行）**：`tests/test_m7_r20_r21_retry_runner_commit_and_change_contract.py`（23 项，Codex `gpt-6-astra medium`）与 `tests/test_m7_r22_r23_completion_observability_isolation_contract.py`（10 项，Gemini 4，含 Node 执行真实 `app.js` 校验 `COMPLETE_ORACLE_TASK` / `local_delivery_complete` 与脱敏 `oracle_preview` 渲染）。
    - **三模型独占 worktree 并行实现与审查收敛至 `a9d1352`**：
      1. Codex `gpt-6.2-sol (high)` + `gpt-6-astra (medium)`（Track A）：`outputs.py` 允许同一工作区在受控单父线性 prior-chain 上以新提交推进 `task.retry` 的 `runner_commit`（支持前向修复与精确回退基线，仅采信控制器已验 `verified_git_commits`/唯一合格未提交 prior attempt，外部篡改仍报 `WORKSPACE_HEAD_CHANGED`，关闭 P0-01）；`workspaces.py` 对写入 durable `_INTENT` 前的确定性前置校验失败标记 `operation_status="REJECTED"`（`job.status="FAILED"` 而非 `UNKNOWN`，关闭 P1-01）；补全 `change.propose`/`apply`/`get`、`decision.submit`、`feedback.record`/`get` 6 条公开契约及 `plan.commit`/`change.propose` 结构化错误引导（关闭 P1-02）；`core.py` 为 `_attempt_view` 补充 `last_activity_at` 与 `os.lstat` 非符号链接 `spool_logs` 并对齐 `subagent.*` 写回执（保持 `subagent.reserve` 与 `plan_digest` 一致）；`local_verification.py` 改为无污染项目测试 venv 恢复提示，并通过 `O_NOFOLLOW` + `fchmod(0o700)` 将验证临时目录隔离至 `COCO_HOME/tmp`（关闭 P2-02/P2-05）。
      2. Gemini 4（Track B + 审查收敛）：`intent.py` 将本地 `workspace.prepare` `UNKNOWN` 路由至 `UNKNOWN_LOCAL_WORKSPACE_RECONCILIATION_REQUIRED`；为已冻结 Oracle 的 `OUTPUT_READY` 任务生成零占位符 `COMPLETE_ORACLE_TASK`（关闭 P2-01）；新增 `project_summary.local_delivery_complete` 与清晰本地完成态 `markdown`（关闭 P2-04）；在 `project.brief(include_details=True)` 暴露全量先行脱敏（含 CRLF/转义引号未闭合凭据）的 `oracle_preview` 与 `oracle_document_ref`（关闭 P2-03）；同步更新 `skills/` 技能文档。
      3. Claude Opus 5.5 (`claude-opus-5-5-high`)（Track C）：`console_static/{app.js,styles.css}` 增加 `COMPLETE_ORACLE_TASK` 说明、绿色本地完成横幅（`✓ 本地已完成 · EXECUTING`）与纯文本截断 `oracle_preview` 展示（引导通过 `object.get` 读取完整 `oracle_document_ref`），严格 CSP 零违规。
    - **双向独立异家只读交叉审查全部通过（绑定确切候选 `a9d1352`）**：
      - Gemini 4 只读 `research` 审 Track A：发现的 2 项 P1 / 1 项 P2 / 2 项 P3 全数在 `993b1c3` 关闭并复核 `PASS`。
      - Codex `gpt-6-astra (medium, read-only)` 审 Track B/C 及 `993b1c3` / `8824fa1` / `9810ccd` / **`a9d1352`**：最终 verdict **`PASS`**（0 P0–P3）。
    - **全量回归**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q`：**`892 passed, 13 skipped, 52 subtests passed in 824.32s`**（0 失败、0 错误、**0 警告**）。
- **下一步直接动作**：
  1. 构建隔离非可编辑 wheel 试用包 Beta 4（`/tmp/coco-trial-bundle-v4`）并执行完整洁净室端到端自检（覆盖 `COMPLETE_ORACLE_TASK`、`task.retry` 同工作区修复往返、`workspace.prepare` 前置确定 `FAILED`、同项目二轮迭代保留双回执、`COCO_HOME/tmp` 隔离、控制台一次性 ticket 与 Dry-Run），随后派发 Codex Desktop 四轮无项目盲测。
  2. 收集四轮盲测报告后，由项目负责人拍板 `verified` 签收、`AMindFlow/CoCo` `main` 晋升档位（L1/L2/L3）、`CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送处置及正式 Release。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（905 项收集：`892 passed, 13 skipped, 52 subtests passed`，0 失败、0 警告）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
