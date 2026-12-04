---
summary: 保存 feature/controller-v1 分支在 M3（意图接口与 Claude Opus 5.5 资源工作台控制台）技术完成并转入 M4（远端高保障交付与发布）阶段的跨会话即时交接状态。
read_when:
  - 在 feature/controller-v1 分支续作 M4 远端高保障交付与发布闭环
  - 核对 M3 候选 fa105b5 的全量 702 项测试、三家异家交叉审查 PASS 回执与 coco-console 试用入口
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`0b02cf8`（M3 代码候选 `fa105b5` + M3 文档与路线图同步 `0b02cf8`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[controller.md](../../specs/spike/controller.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **Checkpoint 来源**：手工提炼（M3 阶段闭环）
- **更新时间**：`2026-12-05 07:40`

## 即时接手

- **已完成进展**：
  - **M0–M1（`COCO-BETA-R1`～`R3`、`COCO-GH-001/003`）**：技术完成（`28c4fc0`，待人工 `verified`）。
  - **M2（`COCO-BETA-R4`～`R7`）**：技术完成（`41cc259`，待人工试用与 `verified`）。
  - **M3（`COCO-BETA-R8`～`R10`）技术完成（`approved / complete`，候选 `fa105b5`，待人工试用与 `verified`）**：
    - 独立 Test 先行在 3 个隔离 worktree 编写 58 项参数化契约测试（R8 16 项、R9 17 项、R10 25 项，1,271 行），于 `faa89a2` 验证 `EXPECTED_RED` 并经 Leader 审定通过（全流程零改动 `tests/test_m3_*.py`）。
    - 三模型独占 worktree 并行实现并集成至 `fa105b5`：
      1. Codex `gpt-6.2-sol (high)`：`controller/intent.py`（`task.dispatch` 单写者幂等派发、零轮询 `project.wait`、`project.brief` 交付简报、`review.record_local`/`review.evaluate_local` 跨家审查账本）及 `controller/{core,daemon,command_contracts,recovery,stages}.py`、`mcp_facade.py`。
      2. Gemini 4 Native `self`：`controller/resources.py`（`enabled`/`hostReserve` 扩展与无损热更新 CAS）、`controller/resource_ops.py`（`resources.update` 因果崩溃恢复幂等 + `resources.overview` 零占额路由预演）、`controller/console_server.py`（纯标准库 `127.0.0.1` 回环 HTTP 桥接与严格 CSP）及 `pyproject.toml`（`coco-console` 入口与 `controller.console_static` 打包）。
      3. Claude Opus 5.5 (`claude-opus-5-5-high`)：`controller/console_static/{index.html,styles.css,app.js}`（2,440+ 行严格 CSP 工作台 UI：零内联 `<style>`/`<script>`/`style=`/`innerHTML`/`COCO_TOKEN`，提供“资源调度”与“交付判断”双视图及 `?demo=1` 离线演示）。
    - **三路独立异家只读交叉审查全部 `PASS`（0 P0/P1/P2/P3）**：
      - Codex `gpt-6-astra (medium, read-only)` 审 Gemini R10 后端（`fa105b5`）：**`PASS`**（关闭崩溃恢复幂等、ABA 历史修订防护与预提交备份清理）。
      - Codex `gpt-6-astra (medium, read-only)` 审控制台桥与 Claude Opus 5.5 UI（`9b3642a`，与 `fa105b5` 字节一致）：**`PASS`**（关闭快照前游标采样、分页 `next_cursor`、`stopped` 停机、`verified_evidence` 对象渲染、按项目匹配 `expected_revision` 与 409 冲突保护，CSP 零违规）。
      - Gemini 4 只读 `research` 审 Codex R8/R9 后端（`9b3642a`，与 `fa105b5` 字节一致）：**`PASS`**（关闭全局/单 scope 游标假断档、原子 `STARTING` 槽位回收、`workspace_receipt` 崩溃重放、`CHANGES_REQUESTED` 阻断与 `daemon.stop` 排水）。
    - **全量回归与实机冒烟证据**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q` 实测 **`689 passed, 13 skipped, 52 subtests passed in 665.39s`**（0 失败、0 错误，含 wheel 打包校验 `coco-console` 与 `controller.console_static`）；实机 `deliveryd + coco-console` E2E、ABA 崩溃恢复与 `workspace_prepare` 崩溃重放均 PASS；`managit check --root .` 返回 **0 错误**。
- **M2 / M3 人工试用入口**：
  - M2 `textproc` 本地端到端：`.venv/bin/python examples/textproc/run_local_demo.py --codex`（离线去掉 `--codex`）。
  - M3 本机资源工作台控制台：`.venv/bin/coco-console --home <COCO_HOME> --project <PROJECT_ID>`（终端输出一次性 `/auth?ticket=...` 回环链接；任意浏览器加 `?demo=1` 可离线体验）。
- **下一步直接动作**：
  - 按 SDD 推进 **M4（`COCO-BETA-R11`，远端高保障交付与发布）**：梳理渐进式 Tier 2 标准 GitHub PR/CI 交付与 Tier 3 原生 Merge Queue + 同字节 Release 缺口，在 `docs/specs/spike/` 登记 `COCO-BETA-R11` 验收条款 → 独立 Test 先行编写 Oracle/Tests → Leader 审定 → 并行实现与异家交叉审查 → 全量回归并提交人工最终试用与 `main`/Release 决策。
- **待按需读取路径**：
  - [当前状态](../../project/current-state.md)、[项目路线图](../../project/roadmap.md)、[需求总览](../../requirements/overview.md)
  - [controller.md](../../specs/spike/controller.md)、[resource-workbench.md](../../specs/spike/resource-workbench.md)、[github-baseline.md](../../specs/spike/github-baseline.md)
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（702 项收集：`689 passed, 13 skipped, 52 subtests passed`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
