---
summary: 记录 CoCo 当前开发基线、阶段焦点、待决授权边界、已知风险与验证入口，日常续作指向活跃 handoff。
read_when:
  - 了解 CoCo 当前所处阶段、活跃分支/PR 基线或阶段性风险
  - 查找 CoCo 当前已确认的文档检查、构建或测试命令入口
  - 阶段或里程碑切换后同步项目现状基线
---

# 当前状态

> 本文件按阶段/里程碑缓更新，不复述 [项目概述](overview.md) 中的长期信息。日常在途断点与直接下一步请先读活跃交接文档（主线见 [跨会话交接](../.agent/handoff.md)，特性分支/并行 worktree 见 `docs/.agent/handoffs/<branch-or-workpack>.md`；2026-12-02 历史换宿主快照留存于 [接续交接](Continuation_Handoff.md)）。

## 基线状态

- **默认分支**：`main`（远端仍停留在初始化基线 `6e0c55912ced9e658480e749fce981a1451d932e`，尚无已批准的 CI workflow 基线，禁止直推或未经授权合入）。
- **活跃开发主分支**：`feature/controller-v1`，已合并 G0（`8202242`）、M0–M17.1（`28c4fc0`～`1440bc7`）与 **M18（Beta 15）技术完成候选 `7dc17d3`**（冻结规格与 12 项红测 Oracle `e3e9bb6` → 双轨实现与集成 `7dc17d3`：`codex queue` 跨进程原位唤醒 Codex Desktop、`agy_exec` `stream-json` 实时 `live_progress`、`verification.local` `NODE_PATH` 只读透传与 `ui_probe.views` 多视图截图、通用 HCI 哲学与去重 Oracle Prompt、精细化多 Harness `xhigh`/`ultra` 档位适配；`pytest -n auto` 全量回归 `1,183 passed, 13 skipped, 52 subtests passed` `3m21s`，0 失败；双向异家只读复核 `gemini-4-neon-high` 与 `gpt-6-astra (medium)` 收敛至 **`PASS`** 0 P0/P1/P2，防过拟合审计 `PASS`），关联 draft [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（状态 `approved / complete`，Beta 15 洁净室自检全通，A/B #9 `managit` 基线已审计，CoCo Desktop 臂待人工实测）。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），已合入 `feature/controller-v1`（技术完成，待最终人审）。

## 阶段焦点

- **当前聚焦（M18 Beta 15 技术完成与 A/B #9 `PromptLab Arena` 基线就绪）**：G0 与 **M0–M18（`COCO-BETA-R1`～`R68`）** 已全部达成技术完成（`approved / complete`，M18 代码候选 **`7dc17d3`**，洁净室试用包 `/tmp/coco-trial-bundle-v15` 自检全通，含真机持锁 `codex app-server --stdio` 经 `codex queue` 原位触发 `turn/started` 实证）；同步在独立会话完成 `managit` `frontend.md` HCI 与浏览体验设计哲学扩展（`feature/frontend-conventions @ c3278de`，基于 `7d55d35`，`cargo test` 13/13 与 `managit check` 0 错 0 警，`gemini-4-neon-high` 复核 `PASS`，已安装 `~/.local/bin/managit`）：
  - **A/B #9（`PromptLab Arena · 模型角斗场`，两臂同用 GPT `gpt-6.2-sol` 后端/测试 + `agy` Hydrogen `xhigh` 前端）**：
    - **`managit` 臂（`ab9-arena-managit @ 2e8a5dd`）已完成并独立审计**：总耗时 `18m09s`，Codex 5 会话 / 284 API / `22.98M` 总 Token（`3,068.4K` 加权）+ `agy` Hydrogen 1 会话 3 轮（`6.19M` 含缓存 / `1,301.5K` 加权）；4 名后端/测试 GPT 子代理对 `frontend.md` **0 次读取**，Hydrogen 前端精准读取 2 次；`managit check` 0 错 0 警、`npm test` 24/24 PASS、`npm run test:browser` 双视口 PASS、全历史零密钥泄露、真实 oMLX `/api/models`（4 模型）+ 盲测 `/api/compare`（投票前零配置泄露）+ `/api/vote` 揭晓全过、Chromium 4 视图实拍 0 溢出 0 报错（新增/编辑模板走弹窗、高级参数折叠，HCI 渐进呈现显著生效）；私有站点匿名 `/` 与 `/api/models` 均 `401`。
    - **CoCo Beta 15 臂（`ab9-arena-coco`）**：两臂产品需求逐字节一致的 Codex Desktop 提示词已交付人类，待由人类在 Codex Desktop 直接发起 Turn 1 实测 `codex queue` 原位异步唤醒与 Beta 15 全链路体验。
  - **历史基线对照（A/B #4～#8）**：A/B #4（Beta 10）CoCo `11.41M` vs `managit` `20.48M`；A/B #5（Beta 11）CoCo `26.02M` vs `managit` `17.89M`；A/B #6（Beta 12）CoCo `25.28M` vs `managit` `17.98M`；A/B #7（Beta 13 `Release Inspector`）CoCo `17.30M`（`21m34s`）vs `managit` `13.12M`（`15m52s`）；A/B #8（Beta 14.1 `ResourceHub`）CoCo `28.48M` + Hydrogen `1,353.8K` 加权（`28m45s`、0 告警）vs `managit` `19.29M` + Hydrogen `786.8K` 加权（`16m17s`）。
- **M2 / M3 / M4 人工试用入口**：
  - M2 `textproc` 本地交付：`.venv/bin/python examples/textproc/run_local_demo.py`（离线 2 秒）或 `.venv/bin/python examples/textproc/run_local_demo.py --codex`（真机 Codex `76.11s`）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅限 `127.0.0.1` 回环，终端输出一次性 `/auth?ticket=...` 链接，浏览器 `?demo=1` 支持离线预览）。
  - M4 渐进式 GitHub 基线只读预览：`.venv/bin/coco-github-setup --repo AMindFlow/CoCo --check "controller-tests=15368" --tier tier2 --dry-run`（零写回读，已实测检出现有经典保护 `strict` 差异并拒绝静默改写）。

## 未决决策与已知风险

- **严格保留既有授权边界**（详见 [接续交接](Continuation_Handoff.md) 与 [权限与人工硬门槛](../workflow/security.md)）：
  - 无 `main` 合并、tag、Release、分支保护或凭据权限变更授权；`verified` 仅由人类设置。
  - `CoCo-demo-codex` PR #2 存在 1 个 `UNKNOWN` 推送作业，补偿推送仍待明确批准，**严禁重推或清空 `UNKNOWN`**。
  - `CoCo-demo-dsh` Candidate PR #3 可继续既定只读/冻结准备，晋升 `main` 与发布需另行授权；历史已消费的一次性恢复批准不可重放。
  - AC-010 结构化 Codex Review 机器块与固定 Prompt 平台能力尚未在真实服务确认，结构化模式继续阻断；触发评论仅发 `@codex review` 与操作标记。
  - 历史归档引用 `archive/handoff-20261202/*` 仅作源码保全，不得批量合入。
- **规范迁移边界**：CoCo 自身采用 `managit` 治理与产品运行时 `controller/specs.py`（`dimension-sdd-v1`）保持分开版本化，本阶段未改动运行时解析器或存量夹具；`docs/requirements/overview.md` 尚待同步正式 GitHub Issue 编号。
- **未闭合产品验收**：NFR 完整验收、跨 boot 无零证路径、物理双设备/休眠/断网恢复、Windows daemon 与真实签名同字节 Release 尚未闭合。

## 验证入口

- **文档防漂移检查**：`managit check --root .`（推送前须 0 错误；历史长基线文档的 150 行软预算告警单列）
- **本地单元测试与集成回归**：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（约 `2m44s`，`tests/conftest.py` 自动封顶 8 worker + `--dist loadfile`；单进程调试用 `.venv/bin/python -m pytest -q`；远端 CI：`.github/workflows/test.yml`）
- **可选本地性能量测**：`python -m pytest -q -s tests/measure_local_performance.py --tb=short`（默认 CI 不收集）

## 下一步建议阅读

- 跨会话即时续作：[主线交接](../.agent/handoff.md) 与特性分支 `docs/.agent/handoffs/<branch-or-workpack>.md`
- 路线图与需求入口：[项目路线图](roadmap.md)、[需求总览](../requirements/overview.md)
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/resource-workbench.md`、`docs/specs/spike/remote-delivery.md`、`docs/specs/spike/onboarding-and-usability.md`、`docs/specs/spike/retry-observability-and-delivery.md`、`docs/specs/spike/integration-runner-mcp-hardening.md`、`docs/specs/spike/brief-idempotency-and-oracle-preview.md`、`docs/specs/spike/low-friction-qa-loop.md`、`docs/specs/spike/parallel-decomposition-and-composition.md`、`docs/specs/spike/autonomous-wave-and-aesthetic-gate.md`、`docs/specs/spike/world-knowledge-design-and-pruned-qa.md`、`docs/specs/spike/design-exemplars-and-visual-qa.md`、`docs/specs/spike/async-lease-and-aesthetic-philosophy.md`、`docs/specs/spike/multi-harness-wakeup-and-xdist.md`、`docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场与证据：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
