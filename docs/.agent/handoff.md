---
summary: 保存 CoCo 主线 v0.3.0 发版收尾后的跨会话交接基线、v0.3.1（Milestone #3 / Issue #15）冷启动入口、中长期 Backlog 索引与硬安全边界。
read_when:
  - 新会话接手 CoCo 主线开发并启动 v0.3.1（Issue #15）或后续 Backlog 工作
  - 跨设备接管 CoCo 时核对 Git 可携带状态与本机专有凭据/演示仓边界
  - 准备 git push 前核对主线跨会话交接基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段原始终端日志或无关本地绝对路径。并行分支与独立工作树使用 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护，合入前须移除临时分支交接文件。

## 基线信息

- **当前分支**：`feat/v0.3.0-m22-and-enhancements`（[PR #13](https://github.com/AMindFlow/CoCo/pull/13) 合入 `main` 前的最终发版收口交接；合入前 `main` 位于 `30ca054` / `v0.2.0`，经原生 Merge Queue 合入并打 `v0.3.0` Tag 后本文件即为主线交接基线）
- **关联工作提交与规格**：
  - `v0.3.0` 交付范围（`COCO-BETA-R83`～`R96`，WP1～WP5）：含 `b1651ee`（WP1）、`0df9122`（WP2）、`06a0efa`（WP3）、`ea967ed`（WP4）、`7dea14a`（WP5 控制面与视觉打磨收敛，双平台 CI `3/3 PASS`）及 `0c41b30` / `034f542`（发版基线、`v0.3.1` 路线图与合入前状态对齐）
- **关联 Issue / PR / Milestone**：
  - `v0.3.0` 发版范围（已获人工验收与发版授权，随 [PR #13](https://github.com/AMindFlow/CoCo/pull/13) 合入自动关闭议题并收口里程碑）：[PR #13](https://github.com/AMindFlow/CoCo/pull/13)、[Milestone #2](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)、[Issue #6](https://github.com/AMindFlow/CoCo/issues/6)
  - 下一版本聚焦（`v0.3.1`）：[Milestone #3](https://github.com/AMindFlow/CoCo/milestone/3)、[Issue #15](https://github.com/AMindFlow/CoCo/issues/15)（收口 A/B #14 暴露的 `t-oracle` UX 契约窄化、富格式红测门禁与 `harness.dispatch` 零轮询等待）
  - 后续 Backlog（按需排期）：[Issue #7](https://github.com/AMindFlow/CoCo/issues/7)、[Issue #8](https://github.com/AMindFlow/CoCo/issues/8)、[Issue #9](https://github.com/AMindFlow/CoCo/issues/9)、[Issue #10](https://github.com/AMindFlow/CoCo/issues/10)、[Issue #11](https://github.com/AMindFlow/CoCo/issues/11)、[Issue #12](https://github.com/AMindFlow/CoCo/issues/12)、[Issue #14](https://github.com/AMindFlow/CoCo/issues/14)
- **Checkpoint 来源**：手工提炼（无原生 `compact`；`v0.3.0` 合入前最终发版收口与 `v0.3.1` 新会话冷启动交接）
- **更新时间**：`2026-12-18 11:40`

## 即时接手

- **已完成进展（`v0.3.0` 获人工验收与发版授权，WP1～WP5 + A/B #13 & #14 闭环）**：
  - `v0.3.0` 完整落地 `dsh`/`agy` 深度宿主适配与无分叉 `codex_app_server`/防滞后 `WakeupAdapter`（WP1）、`harness.dispatch`/`harness.status` 受限参数代派发（WP2）、`visual_review` 独立审美复核槽位与 `review.evaluate_visual` 严重度标尺/`polish_history` 收敛（WP3 & WP5）、仓库纳管 13 维静态 HCI 哲学与随包参考库（WP4），以及 `wave.start` `start_cursor` / `project.wait` `wave_job_id` & `verification_terminal` 精确等待（WP5）。
  - Codex Desktop 同宿主单变量 A/B #14（`PromptLab Arena`）实证 WP5 四项控制面修复全部一次生效：总耗时 `-15.4%`（`32m47s` vs `38m45s`）、Leader 活跃耗时 `-73.4%`（`09m45s` vs `36m43s`）、等效加权 Token `-51.3%`（`3.474M` vs `7.138M`）；人工真机验收发现的 HCI 逻辑短板与微摩擦已获人类确认归档至 `v0.3.1`（[Issue #15](https://github.com/AMindFlow/CoCo/issues/15)）。
- **已确认决策（无需重复讨论）**：
  - 根 [AGENTS.md](../../AGENTS.md) 保持英文，项目自有文档使用中文；`managit check --root .` 须 0 错误；特性分支开发在 `docs/.agent/handoffs/<branch>.md` 隔离维护交接并在合入前移除（仅保留 `.gitkeep`）；核心技能包（`skills/SKILL.md` + `skills/roles/leader.md`）当前 `21,855 B`，修改时须严守 `<= 22,000 B` 预算。
  - 坚守 Oracle-first SDD 与异家独立只读复核（Gemini/Claude → `GPT-6 Astra medium`，GPT → `Gemini 4 Neon high`）；代理交付最高到 `complete`，仅人类可标记 `verified` 或批准 `main` 合入、Tag/Release 与远端保护规则变更。
- **下一步直接动作（`v0.3.1` 新会话冷启动入口）**：
  1. 确认 [PR #13](https://github.com/AMindFlow/CoCo/pull/13) 已合入 `main` 且 `v0.3.0` Tag / Release 已发布后，按序只读核对本文件、[当前状态](../project/current-state.md)、[项目路线图](../project/roadmap.md)，并通过 `gh -R AMindFlow/CoCo issue view 15` 读取 [Issue #15](https://github.com/AMindFlow/CoCo/issues/15) 与 [Milestone #3](https://github.com/AMindFlow/CoCo/milestone/3)。
  2. 在干净的最新 `main`（`v0.3.0`）上拉取最新代码并切独立特性分支（如 `feat/v0.3.1-oracle-fidelity-and-dispatch-wait`），按“规格冻结（`docs/specs/spike/`）→ 独立 Test 红测 Oracle → Leader 复核 → 实现 → 双向异家只读复核 → 全量回归”推进 [Issue #15](https://github.com/AMindFlow/CoCo/issues/15) 的 4 项收敛：
     - **契约保真与富格式红测门禁**（`skills/roles/tester.md`、`skills/roles/leader.md`、`controller/prompts.py`）：示例/开箱场景保留首屏可运行默认输入（禁止默认首屏阻断），独立富文本/Markdown/流式协议/导出解析模块必测复合语法与安全边界，验收补“首屏零键盘输入跑通核心主路径”核查；
     - **`project.wait` 支持 `dispatch_terminal` / `dispatch_id`**（`controller/service.py`、`skills/SKILL.md`）：消除 `harness.dispatch` 外部审查后的 `harness.status` 轮询；
     - **参数与任务 ID 防呆**（`skills/SKILL.md`、`controller/prompts.py` / `controller/service.py`）：标注 `wave.start` `timeout_seconds`（`1..1800`），向 `t-oracle` 注入 `existing_task_ids` 消除 `TASK_ALREADY_EXISTS`；
     - **视觉 `Advisory` 顺带消化**（`skills/roles/leader.md`）：纯 `Advisory` 不单开重跑，仅在因功能/代码审查已重开前端重试时顺带附上同范围低风险 `Advisory`。
- **验证入口**：
  - 文档治理：`managit check --root .`（须 0 error）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`v0.3.0` 基线 `1,288 passed, 13 skipped, 118 subtests passed`）
  - 技能体积与离线包校验：核对 `skills/SKILL.md` + `skills/roles/leader.md` 总字节 `<= 22,000 B`

## 未决风险与阻塞

- **本机专有状态不可通过 Git 传递**：GitHub App 私钥、Review PAT 与历史演示运行态位于原 Mac 本机私有目录，换机须通过加密离线渠道导入并重新完成宿主 CLI 登录（跨设备方案由 [Issue #7](https://github.com/AMindFlow/CoCo/issues/7) 跟踪）。
- **既有历史硬门禁（严禁违背）**：`CoCo-demo-codex` PR #2 存在 1 个历史 `UNKNOWN` 推送作业待人工明确批准补偿（**严禁重推或清空 `UNKNOWN`**）；`CoCo-demo-dsh` Candidate PR #3 晋升与发布须另行授权；AC-010 结构化 Review 模式在真实服务尚未确认，保持阻断；`archive/handoff-20261202/*` 归档分支仅作历史保全，严禁批量合入或删除。
- **`AMindFlow/CoCo` 远端保护**：当前 `main` 经典保护强制 3 项 `controller-tests` 检查与 `enforce_admins: true`，并启用 Ruleset `CoCo native merge queue main`（`id: 28558990`）；切回 Tier 3 自举晋升门禁须按 [本地运行](../project/Local_Runtime.md) 核验清单由人类显式执行。
