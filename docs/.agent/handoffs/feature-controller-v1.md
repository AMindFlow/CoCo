---
summary: 保存 feature/controller-v1 分支在 M8（Beta 5 四轮外部盲测 P1-01/P1-02/P2-01～03 与体验项全量收敛）技术完成、双向异家审查收敛并同步远端的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 5 五轮盲测反馈、进行人工 verified 签收或拍板 main 晋升
  - 核对 M8 候选 ba1a386 的 53 项 M8 契约、基线 1f6b030 全量 957 项测试、ba1a386 79 项定向回归与 Beta 5 洁净室全链路自检回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`6434eed`（M8 代码候选 `ba1a386` + M8 治理文档与路线图同步 `6434eed`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[retry-observability-and-delivery.md](../../specs/spike/retry-observability-and-delivery.md)、[onboarding-and-usability.md](../../specs/spike/onboarding-and-usability.md)、[remote-delivery.md](../../specs/spike/remote-delivery.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M8 / Beta 5 阶段闭环）
- **更新时间**：`2026-12-05 19:20`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0～M7（`COCO-BETA-R1`～`R23`）**：已全部技术完成并同步至 `origin/feature/controller-v1`（四轮盲测 0 P0、首轮 217/二轮 298/Bug 门禁/4 回执/控制台/MCP 全绿）。
  - **M8 / Beta 5（`COCO-BETA-R24`～`R27`，闭环四轮外部用户盲测全部 P1-01/P1-02/P2-01～03 与体验项）**：代码候选 **`ba1a386`**（规格 `ea592e1` + 独立 Oracle `0dbc409` + 实现 `05723f6` + 审查收敛与洁净室修复 `cbbd304` / `6c2d2d1` / `2bf7a75` / `1f6b030` / `2a747bd` / `b554ad8` / `f166342` / `ba1a386`）：
    - **独立契约 Oracle（53 项用例，2,750+ 行）**：`tests/test_m8_r24_r25_retry_context_and_no_git_output_contract.py`（29 项，Codex `gpt-6-astra medium` + 加固用例）与 `tests/test_m8_r26_r27_contracts_observability_hygiene_delivery_contract.py`（24 项，Gemini 4，含实机 `controller.daemon` `materialize_local` 线程安全、多提交/DAG cherry-pick 去重与 Node 实测 `app.js`）。
    - **三模型独占 worktree 并行实现与审查收敛至 `1f6b030`**：
      1. Codex `gpt-6.2-sol (high)` + `gpt-6-astra (medium)`（Track A1/A2）：`core.py`/`context.py`/`adapters/cli_harnesses.py` 落地 `task.retry` 冻结 `retry_context`（含密钥脱敏与预算动态裁剪、`failed_verification` 回执/用例/摘要）及 Worker Prompt 自动透传，打通连续 3 次原生 `FAILED → task.retry → 同工作区 dispatch → PASSED`（关闭 P1-01）；代码/测试任务零 Git 产出 fail-closed（`BLOCKED`/`RESULT_INVALID`/`diagnostic_ref`/`error`）且 `task.retry` 区分 `OPERATION_UNKNOWN`/`STATE_CONFLICT`/缺 Git 产出恢复（关闭 P1-02）；`_run_streamed` 改为非阻塞 `selectors.DefaultSelector` + `stop_event` 逐块 UTF-8 增量流式落盘与有界超时关闭，`runner.py` 逐行 `flush()` 且 `_attempt_view` 读取 `heartbeat.json` 与 `spool_bytes` 分层活动语义（关闭 P2-02）；`changes.py` 输出 `/edits/<idx>/...` 精确错误指针；`resources.py`/`doctor.py`/`core.py` 统一 `daemon.health`、`doctor["runtime"]` 与 `RESOURCE_GROUP_UNKNOWN` 的 `resources_source`/`configured_groups` 透明化；`outputs.py` 注入 `PYTHONDONTWRITEBYTECODE=1` 并零 `.pyc`/`__pycache__` 卫生过滤（兼容幂等 replay）；`local_verification.py` 新增只读物化 `verification.materialize_local` 并严守 checkout/`COCO_HOME`/符号链接与 `RECOVERY_READ_ONLY` 防护（关闭 P2-03）。
      2. Gemini 4（Track B + 审查收敛）：`command_contracts.py` 为 `change.propose` 展开 `edits`/`new_tasks` 嵌套 `item_schema` 与增/改/退三态可执行示例（关闭 P2-01），并补充 `verification.materialize_local` 契约；`intent.py` 提供 `RETRY_BLOCKED_TASK`、`oracle_preview` Markdown 正文优先提取、`local_verifications` 可追溯摘要与 `local_delivery_summary`（只读检测 `integrated_into_target_branch`）；同步更新 `skills/` 技能文档。
      3. Claude Opus 5.5 (`claude-opus-5-5-high`)（Track C）：`console_static/{app.js,styles.css}` 渲染 `local_delivery_summary` 集成状态徽章、可复制物化/集成命令与 hunk 感知的纯文本 Markdown `oracle_preview`，严格 CSP 零违规。
    - **双向独立异家只读交叉审查收敛（绑定确切候选 `ba1a386`）**：
      - Gemini 4 只读 `research` 审 Track A1/A2（`05723f6`）：1 P0 / 5 P1 / 5 P2 / 5 P3 全部在 `cbbd304` 收敛并通过加固测试。
      - Codex `gpt-6-astra (medium, read-only)` 审 Track B/C 及全部收敛提交：`1f6b030`、`2a747bd`（守护进程 `materialize_local` 主线程 SQLite 解耦）与 **`ba1a386`**（O(n) 保序 commit-set `recommended_integration_commands` 去重）均为 **`PASS`**（0 P0–P3）。
    - **回归与洁净室实测**：主工作区不设 `PYTHONPATH` 全量回归（基线 `1f6b030`）**`944 passed, 13 skipped, 52 subtests passed in 893.41s`**；最终候选 **`ba1a386`** M8/M7/M6 79 项定向回归 **`79 passed in 154.63s`**（0 失败、0 警告）；隔离非可编辑 wheel 试用包 `/tmp/coco-trial-bundle-v5` 洁净室端到端自检 **`BETA5_CLEANROOM_SELFTEST_PASSED`**。
- **下一步直接动作**：
  1. 构建隔离非可编辑 wheel 试用包 Beta 5（`/tmp/coco-trial-bundle-v5`）并执行完整洁净室端到端自检，随后派发 Codex Desktop 五轮无项目盲测（全新 Demo）。
  2. 收集五轮盲测报告后，由项目负责人拍板 `verified` 签收、`AMindFlow/CoCo` `main` 晋升档位（L1/L2/L3）、`CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送处置及正式 Release。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（957 项收集：`944 passed, 13 skipped, 52 subtests passed`，0 失败、0 警告）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
