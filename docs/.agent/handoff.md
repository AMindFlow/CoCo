---
summary: 保存 CoCo 主线跨会话与跨设备交接基线、v0.3.0 交付准备状态（Issues #3～#6）、后续 Issue #7 Backlog 与硬安全边界。
read_when:
  - 新会话接手 CoCo 主线开发、验收 v0.3.0 PR 或推进 v0.3.0 后阶段工作
  - 跨设备接管 CoCo 时核对 Git 可携带状态与本机专有凭据/演示仓边界
  - 准备 git push 前核对主线跨会话交接基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段原始终端日志或无关本地绝对路径。并行分支与独立工作树使用 `docs/.agent/handoffs/<branch-or-workpack>.md` 隔离维护，合入前须移除临时分支交接文件。

## 基线信息

- **当前分支**：`feat/v0.3.0-m22-and-enhancements`（基于 `main@30ca054` / `v0.2.0`；`v0.3.0` PR 合入 `main` 前的最终收口交接，合入后本文件即为主线交接基线）
- **关联工作提交**：
  - WP1（Issue #3 / M22，`COCO-BETA-R83`～`R86`）：`40b495b` / `1ba20e8` / `23622db` / `9b0c9b2` / `4516365` / `b1651ee`
  - WP2（Issue #5，`COCO-BETA-R87`～`R88`）：`4d1c6e0` / `bb01f15` / `e93de93` / `80af759` / `f6e98d9` / `1fce0ba` / `0df9122`
  - WP3（Issue #4，`COCO-BETA-R89`～`R90`）：`87c6076` / `d9565fb` / `759e3fc` / `7c90608` / `06a0efa`
  - WP4（Issue #6，`COCO-BETA-R91`～`R92`）：`2adae44` / `89cb65d` / `636bbb6` / `ea967ed`
  - WP5（A/B #13 实测收口，`COCO-BETA-R93`～`R96`）：`43cc1f6` / `d0a3f4e` 与本批实现收口提交
  - `v0.3.0` 全量回归兼容修复、版本/文档/技能同步与主线收口：本批提交
- **关联 Issue / PR / Milestone**：
  - `v0.3.0` 覆盖：[PR #13](https://github.com/AMindFlow/CoCo/pull/13)、[Milestone #2 · M22](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)、[Issue #6](https://github.com/AMindFlow/CoCo/issues/6)
  - 后续 Backlog：[Issue #7](https://github.com/AMindFlow/CoCo/issues/7)（跨设备/新成员零原机接手方案，本期已保持便携状态模型兼容）
- **Checkpoint 来源**：手工提炼（`v0.3.0` 发版准备与 PR 提交前收口）
- **更新时间**：`2026-12-17 00:40`

## 即时接手

- **已完成进展（`v0.3.0` 5 个工作包全部技术完成，WP1～WP5 双向异家复核均 `PASS` / `PASS_WITH_MINOR_NOTES` 0 P0-P2）**：
  - **WP1（Issue #3 / M22）**：完成 `dsh` & `agy` 受管派发/会话发现/`live_progress`/双向异步唤醒、无分叉 `codex_app_server` JSON-RPC 建链、统一 `WakeupAdapter` 能力分级（`turn/steer` / `codex queue` / `resume`）、过期唤醒抑制 `suppressed_stale` 与 `notify_on` 模式、二轮追改跨基线对齐、`coco-ui-probe` `sr-only`/`<dialog>` 边界误报收敛，并在 [本地运行](../project/Local_Runtime.md) 补充仅文档的 `CoCo 自举切回 Tier 3 门禁核验清单`。
  - **WP2（Issue #5）**：落地 `harness.dispatch`/`harness.status`（CLI + MCP）受限参数代派发、auxiliary attempt 并发/租约控流且零 DAG 污染、私有 `0700` spool 不可变附件快照与脱敏可移植 `output_ref`，并收紧 `task.dispatch` `invocation` 白名单（`leader`/受托调用方禁替换任意二进制，非受托 `operator` 保留本地测试兼容）。
  - **WP3（Issue #4）**：支持 `resources.json` 可选 `visual_review` 角色与 `infer_model_family`、`review.evaluate_visual` 异家优先上下文隔离只读复核与双轴 JSON 解析、溯源回执与独立/异家策略门禁、`visual_review`/`local_candidate` 纳入便携交接，以及 `coco-console` 视觉复核卡片（Claude Opus 5.5 UI + Node VM DOM 验证）。
  - **WP4（Issue #6）**：将 HCI 设计哲学与参考库抽离为 `controller/data/design_references/` 6 份静态资产与 JSON Schema 校验，随 `wheel`/`sdist` 打包分发并懒加载 `jsonschema`（保持 macOS `launchd` pre-pipe 启动兼容），扩充至 13 项纯 HCI 哲学维度（覆盖 7 视角）与 8 类原型权威样例，支持按原型/视角渐进过滤并严守零过拟合与 M16 Opt-out 隔离。
  - **WP5（A/B #13 实测摩擦收口，`COCO-BETA-R93`～`R96`）**：收敛 `agy` `RUN_STATE_CANCELLING` 忙态判定、`ANTIGRAVITY_MODEL` 自动继承、`agy`/`dsh` 同会话非阻塞互斥锁与在线 `project.wait` `PROJECT_WAIT_CONSUMED` 抑制；为 `wave.start`/`wave.status` 落盘 `start_cursor` 并为 `project.wait` 补齐 `wave_job_id`/`verification_id`、`verification_terminal`、防历史重放与 `auto_verify` 真实完成语义；实现 Codex `remote: "auto"` 无控制端点平滑回退 `codex queue`；为 `review.evaluate_visual` 补充阻断 vs 建议性 `PASS` 严重度标尺与同轮次跨树 `polish_history`，并扩充 `NODE_USE_ENV_PROXY`/`GRPC_PROXY` 代理白名单与精简技能指引（`21,855 B <= 22,000 B`）。
  - **全量验证与发版同步**：`pyproject.toml` 与 `controller/__init__.py` 已同步至 `0.3.0`，`README.md` 与 `skills/{SKILL.md,roles/leader.md}`（合计 `21,855 B <= 22,000 B`）已同步；全量并行回归 `1,288 passed, 13 skipped, 118 subtests passed`（0 失败）、隔离 `/tmp` 离线 `0.3.0` wheel/sdist 验证与 `managit check --root .`（0 错误）均通过。
- **已确认决策（无需重复讨论）**：
  - 根 [AGENTS.md](../../AGENTS.md) 保持英文，项目自有文档使用中文；`managit check --root .` 须 0 错误；PR 合入前移除分支临时交接文件（仅保留 `docs/.agent/handoffs/.gitkeep`）。
  - 坚守 Oracle-first SDD 与异家独立只读复核（Gemini/Claude → `GPT-6 Astra medium`，GPT → `Gemini 4 Neon high`）；代理技术完成最多到 `complete`，仅人类可标记 `verified` 或批准 `main` 合入、`v0.3.0` Tag、Release 发布与远端保护规则变更。
  - 设计资产坚守纯 HCI 哲学激发世界知识与权威样例参考，严禁硬编码布局处方或历史 Demo 过拟合词，且不限制终端用户在 `design_guidance` 中传入自身领域词。
- **下一步直接动作（待人类验收拍板后）**：
  1. 人工审阅面向 `main` 的 `v0.3.0` PR、双平台 GitHub Actions CI（`ubuntu-latest` / `macos-latest` / `checkout-evidence`）及复核回执，由项目负责人决定是否合入 `main` 并打 `v0.3.0` Tag 触发 `.github/workflows/release.yml`。
  2. `v0.3.0` 正式自用稳定后，如计划切回 `AMindFlow/CoCo` Tier 3 自举门禁，按 [本地运行](../project/Local_Runtime.md) 中的 `CoCo 自举切回 Tier 3 门禁核验清单` 由人类显式执行。
  3. 下一阶段按需排期 [Issue #7](https://github.com/AMindFlow/CoCo/issues/7)（零原机跨设备接手方案）。
- **验证入口**：
  - 文档治理：`managit check --root .`（须 0 error）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（基线 `1,288 passed, 13 skipped, 118 subtests passed`）
  - 本地控制台预览：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（仅 `127.0.0.1` 回环）

## 未决风险与阻塞

- **本机专有状态不可通过 Git 传递**：GitHub App 私钥、Review PAT 与历史演示运行态位于原 Mac 本机私有目录，换机须通过加密离线渠道导入并重新完成宿主 CLI 登录。
- **既有历史硬门禁（严禁违背）**：`CoCo-demo-codex` PR #2 存在 1 个历史 `UNKNOWN` 推送作业待人工明确批准补偿（**严禁重推或清空 `UNKNOWN`**）；`CoCo-demo-dsh` Candidate PR #3 晋升与发布须另行授权；AC-010 结构化 Review 模式在真实服务尚未确认，保持阻断；`archive/handoff-20261202/*` 归档分支仅作历史保全，严禁批量合入或删除。
- **`AMindFlow/CoCo` 远端保护**：`main` 经典保护含历史配置的 `CoCo promotion gate [refs/heads/main]`（App `5993706`）且启用 `enforce_admins: true` 与 Ruleset `CoCo native merge queue main`；任何远端保护调整均须人类显式授权。
