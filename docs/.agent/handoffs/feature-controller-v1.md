---
summary: 保存 feature/controller-v1 分支在 M10（Beta 7 六轮外部盲测 3 项 P2 与首跑示例统一全量收敛）技术完成、双向异家审查收敛并同步远端的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 7 七轮盲测反馈、进行人工 verified 签收或拍板 main 晋升
  - 核对 M10 候选 6a747b2 的 18 项 M10 契约、全量 1,027 项测试（1,014 passed, 13 skipped）与双向异家只读复核回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：`cf18761`（M10 代码候选 `6a747b2` + M10 治理文档与路线图同步 `cf18761`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[brief-idempotency-and-oracle-preview.md](../../specs/spike/brief-idempotency-and-oracle-preview.md)、[integration-runner-mcp-hardening.md](../../specs/spike/integration-runner-mcp-hardening.md)、[retry-observability-and-delivery.md](../../specs/spike/retry-observability-and-delivery.md)、[onboarding-and-usability.md](../../specs/spike/onboarding-and-usability.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M10 / Beta 7 阶段闭环）
- **更新时间**：`2026-12-06 05:50`

## 即时接手

- **已完成进展（全部达到 `approved / complete`，待人工 `verified`）**：
  - **G0～M9（`COCO-BETA-R1`～`R31`）**：已全部技术完成并同步至 `origin/feature/controller-v1`（六轮 `envlint` 盲测 0 P0、0 P1、200 passed、3 份不可变回执、跨轮零冲突集成、MCP 3 只读+3 负例全绿，并暴露 3 项 P2 与 1 项示例不一致转入 M10）。
  - **M10 / Beta 7（`COCO-BETA-R32`～`R33`，闭环六轮外部用户盲测全部剩余 P2）**：代码候选 **`6a747b2`**（规格 `3332de0` + 独立 Oracle `df737ad` + 两轨并行实现 `6918c2e` + 双向异家审查加固 `986fd42` / `6a747b2`）：
    - **独立契约 Oracle 与加固用例（18 项用例）**：`tests/test_m10_r32_r33_brief_idempotency_and_oracle_preview_contract.py`（Gemini 独立编写 EXPECTED_RED 并补全加固回归，覆盖两轮+重试原样执行 `project.brief` 派发与验收命令 0 冲突、重复提交幂等重放、跨 stage `run_id` 隔离、V1/V2 共存多文件 `git_commit` Oracle 4 级消歧、显式 `document_path` 绑定与非法/删除文件/空回执拦截、`README.md` 降权、严格 CSP Node 控制台纯文本渲染与 `skills/` 文档一致性）。
    - **两轨并行实现与审查收敛至 `6a747b2`**：
      1. Codex `gpt-6.2-sol (high)` + `gpt-6-astra (medium)`（Track A）：`controller/intent.py` 将 `project.brief` 全部 `next_actions` 写命令统一经 `_brief_request_id` 绑定 `scope`、`run_id`、实体 ID、`f"r{rev}"` 及规范化 payload 摘要；`_extract_patch_sections` 过滤 `/dev/null` 已删文件；`_resolve_oracle_document` 实现显式 `oracle_document_path` → `oracle_id`/`task_id` 词元亲和 → 既有更早 Oracle 已展示正文哈希去重（含纯文本原始 Oracle）→ `oracle` 优先与 `_GENERIC_DOC_STEMS`（`README.md` 等）降权 4 级消歧，并严格使非 Markdown 多 patch 预览限定在返回的 `document_ref` 内；`controller/core.py` 与 `controller/command_contracts.py` 新增可选 `document_path` 字段、严格 POSIX 相对路径与 `git_commit` 非删除文件存在性校验。
      2. Gemini 4（Track B + 审查收敛）：`controller/console_static/{app.js,styles.css}` 以纯文本节点展示 `oracle_document_path` 并加 `overflow-wrap: anywhere` 长路径换行保护（零 XSS / 严格 CSP）；`skills/SKILL.md` 统一首跑示例为 `local` 组与 `codex_exec` harness；`skills/common.md` 准确说明缺 `COCO_TOKEN` 时 MCP `initialize` 可建立而所有工具调用 fail-closed 拒绝（`AUTH_REQUIRED`）。
    - **双向独立异家只读交叉审查收敛（绑定确切候选 `6a747b2`）**：
      - Gemini 4 只读 `research` 审 Codex Track A（`6918c2e`）：2 P1 + 4 P2 + 4 P3 全部在 `986fd42` 收敛并补齐加固测试。
      - Codex `gpt-6-astra (medium, read-only)` 审 Track B（`6918c2e`）及加固链（`986fd42` → **`6a747b2`**）：CSS 换行 P2、纯文本原始 Oracle 去重哈希与非 Markdown 多 patch 追溯性全部关闭，最终复审 **`6a747b2`** 为 **`PASS`**（0 findings）。
    - **全量回归实测**：主工作区不设 `PYTHONPATH` 运行 `.venv/bin/python -m pytest -q`（候选 **`6a747b2`**）实测 **`1014 passed, 13 skipped, 52 subtests passed in 975.05s`**（0 失败、0 警告）。
- **下一步直接动作**：
  1. 构建隔离非可编辑 wheel 试用包 Beta 7（`/tmp/coco-trial-bundle-v7`）并执行洁净室端到端自检，随后通过远程 Codex CLI（`--remote`）发起第 7 轮盲测（在 `CoCo-deprecated` 下自建独立子目录 `./beta7-cronkit`）。
  2. 若 Codex 判定已达“可由人类进行实际核验”标准（YES），即提前收尾并向人类项目负责人汇报验收证据与待拍板事项；否则可在剩余 1 轮预算内继续收口。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q`（1,027 项收集：`1014 passed, 13 skipped, 52 subtests passed`，0 失败、0 警告）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
