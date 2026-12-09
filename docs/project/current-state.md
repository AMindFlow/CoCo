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
- **活跃开发主分支**：`feature/controller-v1`，已合并 G0（`8202242`）、M0–M18（`28c4fc0`～`d3feadc`）与 **M19（Beta 16）技术完成候选 `f5d3ffe`**（冻结规格与 9 项红测 Oracle `3e46676` → 三轨并行实现与集成 `7aea186` → macOS 系统级 `/tmp`/`/var` 祖先别名安全修复 `f5d3ffe`：`COCO_HOME` TCC 前置保护与用户额外可用路径及 `coco-console` UI、`task.retry(fresh_workspace=true)` 与 `STATE_CONFLICT` 修订提示及 `wave.start` `ORACLE_MISMATCH`、`ui_locale` 用户语言保真与纯后端路径纠偏、`ui_probe` ESM 安全 `--click-text` 与窄屏表单降噪、`agy_exec` 同工作树 `--resume` 续聊与真正并行混合调度；显式保留 `max_chars=8000` 截断原样；`pytest -n auto` 全量回归 `1,192 passed, 13 skipped, 52 subtests passed` `3m43s`，0 失败；三轨跨家族只读复核与防过拟合审计全通），关联 draft [PR #1](https://github.com/AMindFlow/CoCo/pull/1)（状态 `approved / complete`，Beta 16 洁净室自检全通，A/B #10 `managit` 基线已审计，CoCo Desktop 臂待人工实测）。
- **治理迁移基线（G0）**：已完成 `AMindFlow/managit@9f44dbed89dcd2e51c9badc4871d02ef26b5f4f6`（CLI `0.1.0`）迁移、`managit check --root .` 零错误核验及独立 `GPT-6 Astra (medium)` 静态复核（`PASS_WITH_MINOR_NOTES`，0 P0/P1/P2），已合入 `feature/controller-v1`（技术完成，待最终人审）。

## 阶段焦点

- **当前聚焦（M19 Beta 16 技术完成与 A/B #10 `TriageDesk` 基线就绪）**：G0 与 **M0–M19（`COCO-BETA-R1`～`R73`）** 已全部达成技术完成（`approved / complete`，M19 代码候选 **`f5d3ffe`**，洁净室试用包 `/tmp/coco-trial-bundle-v16` 自检全通，含真实 `coco-console` 路径管理 UI 鉴权与双视口渲染、`home.paths.update` macOS `/tmp/...` 放行、ESM `--click-text` 切页与 `ui_locale`/`max_chars=8000` 边界核验）：
  - **A/B #9（`PromptLab Arena · 模型角斗场`，人类实测完成）**：CoCo Beta 15 臂（`ab9-arena-coco @ 77b3732`）首次在真实 Codex Desktop 实证 **`codex queue` 零分叉原位异步唤醒**（Turn 1 交出回合休眠 `10m30s` 0 Token 后原线程续跑），经人类对比在 **UI 美术风格与易用性上均胜出**（GPT 子代理算力 `703.5K` 较 `managit` `1,184.2K` 低 40.6%），同时暴露的英文界面、macOS `~/Documents` TCC 陷阱、`t-ui` 恢复瀑布、`ui_probe` ESM 点击竞态与 `agy_exec` 重试未续聊已全部收敛至 M19 / Beta 16。
  - **A/B #10（`TriageDesk · AI 辅助工单分诊与处理系统`，本地持久化全栈，GPT 后端/测试 + `agy` Hydrogen 前端并行）**：
    - **`managit` 臂（`ab10-triagedesk-managit @ db3bc56`）已完成并独立审计**：总耗时 `19m44s`（GPT 后端与 Hydrogen 前端真实并行重叠 **5m37s**），Codex 4 会话 / 248 API / `20.06M` 总 Token（`2,725.8K` 加权）+ `agy` Hydrogen 3 次已完成 High 精修（`1.39M` 含缓存 / `449.9K` 加权）及 1 次被提前中止的 XHigh 首轮；3 名后端/测试 GPT 子代理对 `frontend.md` **0 次读取**，Hydrogen 全轮精准读取；`managit check` 28 md 0 错 0 警、`npm test` 10/10（含双视口 Chromium）PASS、独立真 oMLX AI 分诊 `200`（`8.94s`，不篡改工单业务字段）、全历史零密钥、10 张双视口截图目视核验清洁。
    - **CoCo Beta 16 臂（`ab10-triagedesk-coco`）**：两臂第 2、3 节逐字节一致的 Codex Desktop 提示词已交付人类，待实测安全路径、中文 `ui_locale`、真正并行混合派发与 `codex queue` 原位异步唤醒。
  - **历史基线对照（A/B #4～#8）**：A/B #4～#7 见里程碑记录；A/B #8（Beta 14.1 `ResourceHub`）CoCo `28.48M` + Hydrogen `1,353.8K` 加权（`28m45s`）vs `managit` `19.29M` + Hydrogen `786.8K` 加权（`16m17s`）；A/B #9（Beta 15 `PromptLab Arena`）CoCo `33.72M`（`4,395.1K` 加权，含 Sites 4 轮排查 `1,654.7K` 与 TCC 恢复 `638.6K`）+ Hydrogen `1,789.9K` 加权 vs `managit` `22.98M`（`3,068.4K`）+ Hydrogen `1,301.5K` 加权。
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
- 活跃维度规格：`docs/specs/spike/controller.md`、`docs/specs/spike/resource-workbench.md`、`docs/specs/spike/remote-delivery.md`、`docs/specs/spike/onboarding-and-usability.md`、`docs/specs/spike/retry-observability-and-delivery.md`、`docs/specs/spike/integration-runner-mcp-hardening.md`、`docs/specs/spike/brief-idempotency-and-oracle-preview.md`、`docs/specs/spike/low-friction-qa-loop.md`、`docs/specs/spike/parallel-decomposition-and-composition.md`、`docs/specs/spike/autonomous-wave-and-aesthetic-gate.md`、`docs/specs/spike/world-knowledge-design-and-pruned-qa.md`、`docs/specs/spike/design-exemplars-and-visual-qa.md`、`docs/specs/spike/async-lease-and-aesthetic-philosophy.md`、`docs/specs/spike/multi-harness-wakeup-and-xdist.md`、`docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`、`docs/specs/spike/home-paths-recovery-locale-and-resume.md`、`docs/specs/spike/github-baseline.md`
- 历史换宿主现场与证据：[接续交接](Continuation_Handoff.md)、[本地运行](Local_Runtime.md)
