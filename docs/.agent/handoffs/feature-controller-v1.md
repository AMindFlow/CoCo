---
summary: 保存 feature/controller-v1 在 M20（Beta 17，候选 3790640）纯哲学引导、方案 B 渐进引用与工程摩擦清零后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 M20（Beta 17）交付成果、双轨跨家族复核、全量回归与 A/B #11 准备状态
  - 核对 COCO-BETA-R75～R78 落地证据及 managit 前端哲学同步基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M20（Beta 17）代码候选 `3790640`（冻结 `COCO-BETA-R75`～`R78` 与 12 项独立红测 Oracle `7e73fd4` → Track A `gpt-6.2-sol high` + `gemini-4-neon-high` R2 `PASS` 与 Track B Gemini 4 + `gpt-6-astra medium` R3 `PASS` 双轨集成 `3790640`）；`managit` 侧独立分支 `feature/frontend-conventions`（`c32dda0`）已重装至 `~/.local/bin/managit`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[philosophy-reference-prompt-and-friction-reduction.md](../../specs/spike/philosophy-reference-prompt-and-friction-reduction.md)、[desktop-wakeup-stream-and-hci-craft.md](../../specs/spike/desktop-wakeup-stream-and-hci-craft.md)、[home-paths-recovery-locale-and-resume.md](../../specs/spike/home-paths-recovery-locale-and-resume.md)
- **Checkpoint 来源**：手工提炼（M20 Beta 17 代码与治理同步完成，准备 Beta 17 洁净室打包与 A/B #11 口语化实测）
- **更新时间**：`2026-12-09 23:35`

## 即时接手

- **已完成进展（G0～M20 `COCO-BETA-R1`～`R78` 全部达成 `approved / complete`）**：
  - **M20（Beta 17，`3790640`）**：
    - `R75` 方案 B 渐进式引用与增量续聊：`controller/intent.py` 与 `adapters/cli_harnesses.py` 剥离冗余 `coco-workpacks` 围栏后对超 8000 字符 Oracle 经 `dir_fd` + `O_NOFOLLOW` 无 TOCTOU 落盘 `0600` 引用文件（替代正文硬截断 `...`）；`agy_exec --resume` 使用紧凑 `_build_resume_delta_prompt`（超 2000 字符 `retry_context` 键感知脱敏后落盘引用文件，含驼峰与大小写敏感键匹配），失败自动回退完整 `_build_prompt`；`task.retry` 支持显式 `effort`（与 `escalate_effort` 互斥、保留 `effort_oracle_binding`、`max` 升档不回退）。
    - `R76` 纯设计哲学引导与重复卡片降噪：`controller/design_references.py` 与 `adapters/cli_harnesses.py` 彻底清除 4 项硬编码具体 UI 处方，升级完整空间与动作分层哲学（空间留给信息，高频留主层、低频进次层）与 Return-to-Origin 导航连续性；`controller/architect.py` 支持可选 `design_brief.view_archetypes`；`controller/ui_probe.py` 区分内容条目与导航/图标按钮列表，对重复卡片/行级高频按钮折叠 `A4_FOCAL_COUNT` 并输出 `repeated_item_action_count`/`effective_focal_count`。
    - `R77` 契约自描述与波次容错：`command.contract` 返回全量 `response_shape`；`wave.start` 显式 `task_ids` 容错接管在飞 `cli_sandbox` 并跳过已终态任务（非法任务仍 fail-closed）；`coco-architect validate` 兼容位置参数与 `--file`；修正 `baseline.approve` 笔误并在 `skills/` 补充 `managit` 目标仓 `spike/` 与特性分支边界（`SKILL.md + leader.md = 21,159 B <= 22,000 B`）。
    - `R78` 原生已提交采纳与测试重开：`_prepare_native_output` 安全采纳干净已提交原生工作树（混合脏改动仍报 `WORKSPACE_HEAD_CHANGED`，越界路径仍拒收）；`task.retry(reopen_completed_local=true)` 扩展支持已完成本地 `test/verification` 任务。
    - **双轨跨家族审查与全量验证**：Track A（`ae415ef`，`gpt-6.2-sol high`）→ `gemini-4-neon-high` R2 **`PASS`**；Track B（`37d374a`，Gemini 4）→ `gpt-6-astra medium` R3 **`PASS`**；全量回归 **`1,211 passed, 13 skipped, 52 subtests passed`**（更新 3 处被 M20 显式替代/瘦身的历史断言后复验 `43 passed`）。
  - **`managit` 同步（独立仓 `feature/frontend-conventions` `c32dda0`）**：更新 `project-template/{zh,en}/docs/.agent/conventions/frontend.md` 纳入完整空间/动作分层哲学、Return-to-Origin 与纯世界知识启发，经 `cargo fmt`/`clippy`/`test`（13/13）与 `gpt-6-astra medium` `PASS` 并重装 `~/.local/bin/managit`。
- **下一步**：
  1. 构建并自检洁净室 Beta 17 试用包 `/tmp/coco-trial-bundle-v17`（非 editable wheel）；
  2. 执行 A/B #11（`ResourceHub · 共享设备预约管理系统`，简化口语化首轮提示词）`managit` 臂无头对照实验，并向人类交付配套简化口语化 CoCo Beta 17 臂提示词。
- **验证入口**：
  - 文档治理检查：`~/.local/bin/managit check --root .`（0 错误，历史长基线软告警单列）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`1,211 passed, 13 skipped`，约 `3m30s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
