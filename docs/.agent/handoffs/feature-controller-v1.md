---
summary: 保存 feature/controller-v1 在 M17 / M17.1（Beta 14.1，候选 1440bc7）技术完成、洁净室自检及 A/B #8 ResourceHub 多 Harness 对照实测后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 14.1 交付成果、A/B #8 多 Harness 异步唤醒与渐进式前端规范实证或规划 M18
  - 核对 M17 / M17.1 候选 0439983 与 1440bc7 的 pytest-xdist 并行回归、双向异家只读复核与防过拟合审计
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M17.1 代码候选 `1440bc7`（冻结规格与 11 项红测 Oracle `b6949ab` → M17 实现与 `pytest-xdist` 并行回归 `0439983` → 真实宿主符号链接 socket / 持锁 `fork` 回退 / 混合波次挂接与 `session.yield` 修复 `1440bc7`）；同步完成 `managit` 独立分支 `feature/frontend-conventions @ c9d4bda`（`372cbff` 拆分 `frontend.md`）；M16 基线 `4a76892`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[multi-harness-wakeup-and-xdist.md](../../specs/spike/multi-harness-wakeup-and-xdist.md)、[async-lease-and-aesthetic-philosophy.md](../../specs/spike/async-lease-and-aesthetic-philosophy.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M17 Beta 14.1 交付与 A/B #8 `ResourceHub` 多 Harness 闭环完成）
- **更新时间**：`2026-12-09 01:25`

## 即时接手

- **已完成进展（G0～M17 `COCO-BETA-R1`～`R63` 全部达成 `approved / complete`）**：
  - **M17 / M17.1（Beta 14.1，`0439983` + `1440bc7`）**：新增一等 `agy_exec` 适配器、别名/模型族约束匹配、分离式异步唤醒与 `remote: "auto"`、三处微摩擦清零（Playwright 缓存只读透传、`ui_probe.wait_ms`、单步 `analysis` `lease.release`）、纯后端提示词渐进解耦与技能瘦身（`SKILL.md` + `leader.md` `21,145 B <= 22,000 B`）及 `pytest-xdist==3.8.0` 并行加速。`0439983` 全量 `pytest -n auto` 达成 **`1,170 passed, 13 skipped`（`2m44s`，较 M16 `23m40s` 提速 8.63x）**；M17.1 `1440bc7` 修复首测 Beta 14.0 暴露的 4 项真宿主问题（macOS 同 UID 符号链接 socket、`already has an active writer` 重试+`fork` 回退与纯分类错误码、混合 `wave.acquire` + `wave.start` `watched_attempt_ids` 挂接、`session.yield` `wave_job_id` 与免嵌套事务），双向异家只读审查（`gemini-4-neon-high` + `gpt-6-astra medium`）与防过拟合审计全部 **`PASS`**，`/tmp/coco-trial-bundle-v14` 洁净室自检全过。
  - **`managit` 独立分支（`feature/frontend-conventions @ c9d4bda`）**：遵循 `managit` 治理拆分 `docs/.agent/conventions/frontend.md`，`cargo fmt/clippy/test`（13/13）与 `managit check`（0 错 0 警）全过、`gemini-4-neon-high` 复核 `PASS`，已安装本地 release 二进制 `~/.local/bin/managit`（未推 `main`）。
  - **A/B #8（`ResourceHub · 共享设备预约管理系统`，GPT `gpt-6.2-sol` 后端/测试 + `agy` Hydrogen 前端双臂对照）**：
    - **CoCo Beta 14.1（`ab8-resourcehub-coco @ c35f37a`）**：`28m45s`（Turn 1 `12m09s` → `deliveryd` ~63s 自主分离式异步唤醒 → Turn 2 验收与两轮 Hydrogen 定点修复）；Codex 5 会话 / **232 API**（比 `managit` 少 13 次）/ `28.48M` 总 Token（`3,666.0K` 加权）+ `agy_exec` Hydrogen 3 轮 `1,353.8K` 加权；实证 `wave.acquire(execution_mode="auto")` 同时并行 Codex 原生 `spawn_agent`（`t-server`/`t-tests`）与 `cli_sandbox` `agy_exec`（`t-ui`），并通过 `wave.start` 自动挂接在飞 `t-ui` 后交出回合、异步唤醒续跑；11/11 仓库测试与独立真服务审计（10 路并发 `1×201+9×409`、跨日 UTC 截断、重启持久）全过，`strict_ergonomics` **0 告警**。
    - **`managit`（`ab8-resourcehub-managit @ 9db746e`）**：`16m17s`、Codex 5 会话 / 245 API / `19.29M` 总 Token（`2,630.7K` 加权）+ `agy` Hydrogen 2 轮 `786.8K` 加权；`managit check` 0 错 0 警，8/8 测试与独立审计全过，桌面存在 `A4_FOCAL_COUNT` 告警与设备编号两行折行。
    - **渐进式披露与安全实证**：两臂 4 名后端/API 测试 Worker 对 `frontend.md` 均为 **0 次读取**，所有前端 Hydrogen Worker 均按需读取；双私有 OpenAI Sites 站点匿名访问均 `401`，零密钥泄露、零残留进程。
    - **M18 自然演进发现**：`verification.local` 隔离检出工作树未透传被 gitignore 的工作区 `node_modules`，可在后续迭代参照 R61 Playwright 缓存透传增加只读 `NODE_PATH` 透传。
- **下一步待人类决策**：
  1. 人类远程体验 A/B #8 两个私有 OpenAI Sites 站点，裁定多 Harness 协作产出质量与体验；
  2. 决定是否推进 M18（含 `verification.local` `NODE_PATH` 透传），或对 `CoCo` `feature/controller-v1`（`1440bc7`）及 `managit` `feature/frontend-conventions`（`c9d4bda`）进行人工 `verified` 与晋升审阅。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，历史长基线软告警单列）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`1,170 passed, 13 skipped`，约 `2m44s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
