---
summary: 保存 feature/controller-v1 在 M18（Beta 15，候选 7dc17d3）技术完成、洁净室自检（含 Codex Desktop 原位唤醒实证）及 A/B #9 managit 基线独立审计后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 15 交付成果、A/B #9 managit 基线与 CoCo Desktop 实测接力
  - 核对 M18 候选 7dc17d3 的 pytest-xdist 全量回归、双向异家只读复核与防过拟合审计
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M18（Beta 15）代码候选 `7dc17d3`（冻结规格与 12 项红测 Oracle `e3e9bb6` → 双轨实现与集成 `7dc17d3`）；同步完成 `managit` 独立分支 `feature/frontend-conventions @ c3278de`（基于 `7d55d35` 扩展 HCI 与浏览体验哲学）；M17.1 基线 `1440bc7`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[desktop-wakeup-stream-and-hci-craft.md](../../specs/spike/desktop-wakeup-stream-and-hci-craft.md)、[multi-harness-wakeup-and-xdist.md](../../specs/spike/multi-harness-wakeup-and-xdist.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M18 Beta 15 技术完成、洁净室自检全通与 A/B #9 `managit` 臂审计完成，交由人类实测 Codex Desktop 原位异步唤醒）
- **更新时间**：`2026-12-09 11:28`

## 即时接手

- **已完成进展（G0～M18 `COCO-BETA-R1`～`R68` 全部达成 `approved / complete`）**：
  - **M18（Beta 15，`7dc17d3`）**：
    - `R64` Codex Desktop 原位异步唤醒：`codex` 回调新增 `delivery_mode`（`"auto"|"resume"|"queue"`），`auto` 遇 `ACTIVE_WRITER_CONFLICT` 短重试 1 次后自动切 `codex queue --thread <id> --message=<msg> --resume` 跨进程原位入队（零 `-m`/effort 参数，不触发分叉），仅 `queue` 失败再回退 `codex exec fork`，全链路零原始 stderr 回显。
    - `R65` `agy_exec` 实时可观测：升级 `--output-format stream-json`，按白名单+脱敏原子写入 `progress.json` 并通过 `live_progress` 透出至 `subagent.status` / `project.status` / `wave.status` / `project.brief` / `resources.overview`（`coco-console`）。
    - `R66` `verification.local` 只读 `NODE_PATH`（+ `.bin`）继承与 `ui_probe.views` 声明式多视图探测（含 `--click-text` / `path` / `hash` 与全视图截图持久化）。
    - `R67` 解除 UI 隐性束缚：新增 `HCI_DESIGN_PHILOSOPHIES`，按 `layout_archetype` 解绑工作台常驻 CTA 偏置、去重 `Reviewed Oracle:` 中冗余 `coco-workpacks` JSON 围栏并优化只读页 `A4_FOCAL_COUNT`。
    - `R68` 精细化多 Harness 档位适配：`xhigh`/`ultra`/`max` 正式纳入 `coco-workpacks`、按 harness 家族执行 `agy: ultra↔xhigh` 与 `codex: max↔ultra` 适配、自动清理 `_run_agy_exec` 陈旧 effort 后缀并精简 `skills/SKILL.md` + `skills/roles/leader.md` 至 `21,078 B <= 22,000 B`。
    - **验证与审查**：Track A（Codex `gpt-6.2-sol high`）经 `gemini-4-neon-high` 两轮复核 **`PASS`**；Track B（Gemini 4 Neon `xhigh`）经 `gpt-6-astra medium` 三轮复核 **`PASS`**；双方防过拟合审计均 **`PASS`**；`7dc17d3` 全量 `pytest -n auto` 达成 **`1,183 passed, 13 skipped, 52 subtests passed`（`3m21s`，0 失败）**；`/tmp/coco-trial-bundle-v15` 非 editable wheel 洁净室自检全通（含隔离真实持锁 `codex app-server --stdio` 触发 `codex queue` 原位 `turn/started`）。
  - **`managit` 独立分支（`feature/frontend-conventions @ c3278de`，基于 `7d55d35`）**：三份 `frontend.md` 均扩充通用 HCI 与浏览体验哲学（各 49 行 `< 60`），`cargo fmt/clippy/test`（13/13）与 `managit check`（0 错 0 警）全过、`gemini-4-neon-high` 复核 `PASS`，已安装 `~/.local/bin/managit`。
  - **A/B #9（`PromptLab Arena · 模型角斗场`，GPT `gpt-6.2-sol` 后端/测试 + `agy` Hydrogen `xhigh` 前端）**：
    - **`managit` 臂（`ab9-arena-managit @ 2e8a5dd`）已完成并独立审计**：`18m09s`，Codex 5 会话 / 284 API / `22.98M` 总 Token（`3,068.4K` 加权）+ `agy` Hydrogen 1 会话 3 轮（`6.19M` 含缓存 / `1,301.5K` 加权）；4 名后端/测试 GPT 子代理 0 次读取 `frontend.md`，Hydrogen 精准读取 2 次；`managit check` 0 错 0 警、`npm test` 24/24 PASS、`npm run test:browser` 双视口 PASS、全仓零密钥、真实 oMLX `/api/models`（4 模型）+ 盲测 `/api/compare`（投票前零配置泄露）+ `/api/vote` 揭晓全过、Chromium 4 视图实拍 0 溢出 0 报错且已采用弹窗承载新建/编辑模板与折叠高级参数；私有站点匿名 `/` 与 `/api/models` 均 `401`。
    - **CoCo Beta 15 臂**：已预建空目录 `ab9-arena-coco` 并将完整 Codex Desktop 提示词交付人类，待人类在 Codex Desktop 中直接发起 Turn 1 实测 `codex queue` 原位唤醒与端到端产出对比。
- **下一步待人类执行与决策**：
  1. 人类在 Codex Desktop 打开 `ab9-arena-coco`，用 `gpt-6.2-sol (ultra)` 粘贴 CoCo Beta 15 提示词，实测 Turn 1 让出回合后被 CoCo 通过 `codex queue` 原位异步唤醒续跑；
  2. 待 CoCo 臂完成后由本会话或人工对两臂产出做横向质量、HCI 体验与效率复盘，再决定 `CoCo`（`7dc17d3`）与 `managit`（`c3278de`）的 `verified` 与合入。
- **验证入口**：
  - 文档治理检查：`~/.local/bin/managit check --root .`（0 错误，历史长基线软告警单列）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`1,183 passed, 13 skipped`，约 `3m21s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
- 本机环境若导出过旧 `OMLX_API_KEY` 环境变量，会在应用本地启动时覆盖 `~/.dsh/.credentials.yaml` 的 `refs.MASTERBEE_API_KEY` 导致上游 `401`，本地启动前需确认未覆盖或取消该环境变量。
