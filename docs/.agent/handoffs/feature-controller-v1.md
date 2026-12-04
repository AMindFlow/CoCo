---
summary: 保存 feature/controller-v1 分支在 M0–M1 技术完成与转入 M2（textproc 本地端到端交付）阶段的跨会话即时交接状态。
read_when:
  - 在 feature/controller-v1 分支续作 M2～M4 产品开发
  - 核对 M0–M1 候选 28c4fc0 的全量测试、双向复核证据与 M2 下一步入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`bfe4df2`（M0–M1 代码候选 `28c4fc0` + 文档基线同步 `bfe4df2`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../../specs/spike/controller.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **Checkpoint 来源**：手工提炼（M0–M1 阶段闭环）
- **更新时间**：`2026-12-05 04:05`

## 即时接手

- **已完成进展**：
  - **M0–M1（`COCO-BETA-R1`～`R3`、`COCO-GH-001/003`）技术完成（`approved / complete`，待人工 `verified`）**：
    - 独立 Test 先行编写 64 项新契约测试（R1 30 项、R2 14 项、R3 20 项）并在 `2ef5f49` 验证 `EXPECTED_RED`（55 failed, 9 passed）。
    - 三路独占 worktree 并行实现并合并至 `28c4fc0`：私有目录共用检查与四崩溃窗口恢复（`controller/home_security.py`、`controller/{runner,core,daemon,doctor,storage}.py`）、结构化字段级输入错误与 `command.contract`（`controller/command_contracts.py`、`controller/observability.py`、`cli/client.py`、`mcp_facade.py`）、`delivery-mcp --help` / `daemon.health` / `daemon.stop` / `coco-github-setup` Esc 回退与 `--dry-run` 差异（`cli/{main,github_setup,github_baseline}.py`）。
    - **双向独立只读交叉审查（绑定 `28c4fc0`）**：Codex `gpt-6-astra (medium, read-only)` 返回 `PASS`（0 问题）；Gemini 4 只读 `research` 子代理（因嵌套 `agy -p` 触发 print timeout 按 `validation.md` 降级）确认 9 项前期问题全部闭环（8 项修复 + 1 项 Leader 裁定 `runner.py:115` 保留 Option A 并补全全平台 `blocking=True` 锁），返回 `PASS`（0 新问题）。
    - **全量回归与治理检查**：`.venv/bin/python -m pytest -q`（不设 `PYTHONPATH`，含 23 项真实 wheel 打包与 macOS launchd 用例）实测 **`573 passed, 13 skipped, 52 subtests passed in 573.46s`**（0 失败、0 错误）；`managit check --root .` 返回 **0 错误**。
- **已确认决策**：
  - 仅在 `feature/controller-v1` 推进，技术交付最高为 `complete`；`verified`、`main` 晋升与正式 Release 仍由人工确认。
  - 跨家复核中嵌套 `agy --model gemini-4-neon-high -p` 在带工具/大 diff 场景存在 print timeout，复核 GPT 产出改用独立只读 Gemini 4 `research` 子代理并如实记录调用来源。
  - 在 `/tmp` worktree 运行非 wheel 用例时可用 `PYTHONPATH=<wt>:<wt>/tests`，但 4 个 wheel 打包测试文件必须在主工作区不设 `PYTHONPATH` 运行以避免 `.egg-info` 遮蔽 temp venv 安装。
- **下一步直接动作**：
  - Leader 按需读取设计包 `02-delivery-and-interfaces.md`、`08-reuse-decision.md`、`09-harness-capabilities.md`，拆解 **M2（`COCO-BETA-R4`～`R7`）**：本地验证终点、独立 Test/Develop 组合验收、macOS Seatbelt 受控代提交、`oracle_object_ref` 透传与真实 Mac `textproc` 本地端到端结单。
  - 按 SDD 流程先写入 `docs/specs/spike/controller.md` → 独立 Test 写 Oracle/Tests → Leader 复核 → 独占 worktree 并行实现 → 双向交叉审查 → 产出 M2 人工试用候选。
- **待按需读取路径**：
  - [当前状态](../../project/current-state.md)
  - [项目路线图](../../project/roadmap.md)
  - [需求总览](../../requirements/overview.md)
  - [controller.md](../../specs/spike/controller.md)
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（586 项收集：`573 passed, 13 skipped`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
