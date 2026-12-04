---
summary: 保存 feature/controller-v1 分支在 M2（textproc 本地端到端交付）技术完成与转入 M3（意图接口与资源工作台 UI）阶段的跨会话即时交接状态。
read_when:
  - 在 feature/controller-v1 分支续作 M3～M4 产品开发
  - 核对 M2 候选 41cc259 的全量测试、真机 textproc 试用回执、双向复核证据与 M3 下一步入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`f53f1ec`（M2 代码候选 `41cc259` + M2 文档与路线图同步 `f53f1ec`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../../specs/spike/controller.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **Checkpoint 来源**：手工提炼（M2 阶段闭环）
- **更新时间**：`2026-12-05 05:55`

## 即时接手

- **已完成进展**：
  - **M0–M1（`COCO-BETA-R1`～`R3`、`COCO-GH-001/003`）**：技术完成（`28c4fc0`，待人工 `verified`）。
  - **M2（`COCO-BETA-R4`～`R7`）技术完成（`approved / complete`，候选 `41cc259`，待人工试用与 `verified`）**：
    - 独立 Test 先行编写 58 项新契约测试（R4 16 项、R5 7 项、R6 15 项、R7 20 项，2,210 行），于 `f8800fd` 验证 `EXPECTED_RED`（54 failed, 4 passed）并经 Leader 审定通过（全流程零改动 `tests/test_m2_*.py`）。
    - 三路独占 worktree 并行实现（`gpt-6.2-sol high` ×2 + Gemini 4 Native `self`）并合入 `41cc259`：本地组合验证与层级隔离（`controller/local_verification.py`、`controller/{context,recovery,planned_handoff,stages,github_flow,serial_integration,merge_queue}.py`）、共享 Oracle 草案/审阅与 `oracle_object_ref` 双端透传（`controller/core.py`）、macOS Seatbelt 受控代提交 `runner_commit` 与 `.gitattributes` 路径编码/外置 clean filter 阻断（`controller/outputs.py`）、内置 `codex_exec`/`dsh_headless`/`stdio_file` CLI 适配与 `harness.probe`（`adapters/cli_harnesses.py`、`controller/{runner,dsh_headless,daemon,command_contracts}.py`）及 26 用例 `textproc` 试用套件（`examples/textproc/`）。
    - **双向独立只读交叉审查（绑定 `41cc259` / `597bffd`）**：两轮迭代闭环全部 16 项问题后，Gemini 4 只读 `research` 子代理对 `597bffd` 返回 `PASS_WITH_MINOR_NOTES`（0 P0/P1/P2，P3 `-p no:cacheprovider` 已于 `41cc259` 采纳），Codex `gpt-6-astra (medium, read-only)` 对 `41cc259` 返回 `PASS`（0 问题）。
    - **全量回归与实机 Mac 试用证据**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q` 实测 **`631 passed, 13 skipped, 52 subtests passed in 641.26s`**（0 失败、0 错误）；离线 demo `.venv/bin/python examples/textproc/run_local_demo.py` 通过（`1.83s`，`26/26`，`completed_local`）；真机 Mac `codex exec`（`0.174.0`，`gpt-6-astra medium`）+ `runner_commit`（`893eb61c`）+ `verification.local` 实测通过（**`76.11s`**，远低于 5 分钟目标，`26/26`，`completed_local`）；`managit check --root .` 返回 **0 错误**。
- **M2 人工试用最短命令**：
  - 离线快速验收：`.venv/bin/python examples/textproc/run_local_demo.py`
  - 真机 Codex 端到端验收：`.venv/bin/python examples/textproc/run_local_demo.py --codex`
- **已确认决策**：
  - 仅在 `feature/controller-v1` 推进，技术交付最高为 `complete`；`verified`、`main` 晋升与正式 Release 仍由人工确认。
  - 核实本机 `agy --model claude-opus-5-5-high --output-format json -p "..."` 可稳定直调（`2.59s` 探活成功），M3 资源工作台控制台前端审美与实现按规则派给 `claude-opus-5-5-high` 独占 worktree，经 `gpt-6-astra (medium, read-only)` 复核。
- **下一步直接动作**：
  - 按 SDD 推进 **M3（`COCO-BETA-R8`～`R10`）**：写入 `task.dispatch`、`project.wait`（零轮询事件等待）、`project.brief` 与本地 HTTP/Web 资源工作台控制台 UI 规格至 `docs/specs/spike/controller.md` → 独立 Test 写 Oracle/Tests → Leader 复核 → 多路独占 worktree 并行实现（含 Claude Opus 5.5 前端工作台）→ 双向交叉审查 → 回归合入，随后推进 M4。
- **待按需读取路径**：
  - [当前状态](../../project/current-state.md)
  - [项目路线图](../../project/roadmap.md)
  - [需求总览](../../requirements/overview.md)
  - [controller.md](../../specs/spike/controller.md)
  - [textproc 试用说明](../../../examples/textproc/README.md)
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（644 项收集：`631 passed, 13 skipped, 52 subtests passed`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
