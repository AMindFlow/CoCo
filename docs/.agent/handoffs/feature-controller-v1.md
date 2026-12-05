---
summary: 保存 feature/controller-v1 分支在 G0 与 M0–M4（COCO-BETA-R1～R11）全部技术完成、双向异家审查 PASS 并进入人工最终试用与 main/Release 决策阶段的跨会话即时交接状态。
read_when:
  - 在 feature/controller-v1 分支进行 M0–M4 人工试用、verified 签收或 main 晋升决策
  - 核对 M4 候选 c1bf8f6 的全量 773 项测试（760 passed, 13 skipped）、双向异家交叉审查 PASS 回执与 M2/M3/M4 试用入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`fc9960c`（M4 代码候选 `c1bf8f6` + M4 治理文档与路线图同步 `fc9960c`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../../specs/spike/controller.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[remote-delivery.md](../../specs/spike/remote-delivery.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **Checkpoint 来源**：手工提炼（M4 阶段闭环 / M0–M4 全里程碑技术交付就绪）
- **更新时间**：`2026-12-05 09:16`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0（治理迁移）**：`8202242` / `8d05492`（`managit 0.1.0` 迁移 0 错误，`GPT-6 Astra` 复核通过）。
  - **M0–M1（`COCO-BETA-R1`～`R3`、`COCO-GH-001/003`）**：`28c4fc0` / `29b36a0`（64 项新契约 + 全量回归 + 双向复核 `PASS`）。
  - **M2（`COCO-BETA-R4`～`R7`）**：`41cc259` / `8984388`（58 项新契约 + 实机 `codex exec` `76.11s` `26/26` `completed_local` + 双向复核 `PASS`）。
  - **M3（`COCO-BETA-R8`～`R10`）**：`fa105b5` / `b7b4280`（58 项新契约 + Claude Opus 5.5 严格 CSP `coco-console` UI + 三路异家复核 `PASS`）。
  - **M4（`COCO-BETA-R11`，渐进式 GitHub Tier 2/Tier 3 与统一候选发布门禁）**：代码候选 **`c1bf8f6`**（规格 `41b9a92` + 独立 Oracle `cb0f663`）：
    - 独立 Test 先行编写 **71 项**参数化契约测试（1,134 行）：`tests/test_m4_r11_progressive_github_contract.py`（46 项，含 Leader 裁定 `tier2` 夹具修订与 2 处过期 `expected_revision` CAS 断言）与 `tests/test_m4_r11_candidate_release_gate_contract.py`（25 项，覆盖 P01–P04 / N01–N27 全部 31 场景）。
    - 双路独占 worktree 并行实现并集成至 `c1bf8f6`：
      1. Codex `gpt-6.2-sol (high)`（Track A）：`github.capabilities` 只读能力探测、`coco-github-setup --tier tier2|tier3`、显式降级硬门禁与 `shared_app` Tier 2 披露/Tier 3 阻断、`L2_pr_merge`（含 `local_cross_family_fallback` 且不掩盖 `REVIEW_BLOCKED`、`pr["revision"]` CAS、`UNKNOWN` 对账）与 `L2_ready_pr`（`pr.complete_ready` 零合并收口）。
      2. Gemini 4 Native `self`（Track B）：`controller/candidate_gate.py`（`candidate.evaluate` 与 `mcp_facade.delivery_candidate_evaluate`）、`policy.release` 元数据扩展、`project.brief` `HUMAN_PR_MERGE_REQUIRED` 与 `candidate_evaluations`，以及再次 hold 撤回既有 `release.approve` 与 `release.status` 阻断 `shared_app`。
    - **双向独立异家只读交叉审查全部 `PASS`（绑定确切候选 `c1bf8f6`，0 P0/P1/P2/P3）**：
      - Codex `gpt-6-astra (medium, read-only)` 审 Gemini Track B 及共享边界（`c1bf8f6`）：**`PASS`**。
      - Gemini 4 只读 `research` 审 Codex Track A（`c1bf8f6`）：**`PASS`**。
    - **全量回归与离线/只读实测**：
      - 主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q`：**`760 passed, 13 skipped, 1 warning, 52 subtests passed in 690.49s`**（0 失败、0 错误）。
      - 离线 Neon 合同校验：`check_examples.py` **`31/31 matched`**、`check_neon_cases.py` **`54/54 matched`**。
      - 真仓只读预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run` 零写回读确认 `AMindFlow/CoCo` 现有经典保护 `strict required status checks` 差异并拒绝静默改写。
- **人工最终试用入口**：
  - M2 `textproc` 本地端到端：`.venv/bin/python examples/textproc/run_local_demo.py`（离线）或 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（真机 Codex）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（`127.0.0.1` 回环一次性 ticket 链接；`?demo=1` 可离线体验）。
  - M4 GitHub Tier 2 只读基线预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run`。
- **下一步直接动作（人类专属决策）**：
  1. 项目负责人实机试用 M2 / M3 / M4 并确认是否将相关需求/规格签收为 `verified`。
  2. 拍板 `AMindFlow/CoCo` `feature/controller-v1` → `main` 合并策略（L1 Merge Queue / L2 PR Merge / L3 本地校验合入）与正式 Release 授权。
  3. 明确是否解除 `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送冻结，以及 `CoCo-demo-dsh` PR #3 晋升与 AC-010 真仓能力核验安排。
- **待按需读取路径**：
  - [当前状态](../../project/current-state.md)、[项目路线图](../../project/roadmap.md)、[需求总览](../../requirements/overview.md)
  - [remote-delivery.md](../../specs/spike/remote-delivery.md)、[controller.md](../../specs/spike/controller.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（773 项收集：`760 passed, 13 skipped, 52 subtests passed`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
