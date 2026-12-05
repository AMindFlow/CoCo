---
summary: 定义 CoCo M10（Beta 7，COCO-BETA-R32～R33）的冻结规格与验收条款：简报推荐命令零冲突幂等 request_id、多文件提交的精准 Oracle 预览消歧与显式绑定、以及 MCP 鉴权时点与首跑配置示例统一。
read_when:
  - 设计、实现、复核或验收 M10（Beta 7）针对六轮外部用户盲测反馈的整改项
  - 核对 project.brief next_actions request_id 幂等防冲突或跨轮多文档 Oracle 预览选择规则
---

# CoCo 简报幂等请求 ID 与多文件 Oracle 预览消歧（brief-idempotency-and-oracle-preview 维度）

本维度基于 2026-12-06 六轮外部用户盲测报告（`envlint` 两轮交付 200 passed、3 份不可变回执、0 冲突跨轮集成、0 P0、0 P1 后暴露的 3 项 P2 与 1 项配置示例不一致），定义 **M10 / Beta 7（`COCO-BETA-R32`～`R33`）** 的冻结规格与验收条款。

相关基线见 [integration-runner-mcp-hardening.md](integration-runner-mcp-hardening.md)（`COCO-BETA-R28`～`R31`）与 [retry-observability-and-delivery.md](retry-observability-and-delivery.md)（`COCO-BETA-R24`～`R27`）。

## COCO-BETA-R32 简报推荐命令零冲突幂等 `request_id`（关闭六轮 P2-01）

- **要求（`controller/intent.py`）**：
  1. `project.brief` 在 `next_actions` 中生成的全部写命令（`CONFIRM_BASELINE`、`COMMIT_PLAN`、`START_RUN`、`REVIEW_ORACLE`、`REGISTER_ORACLE`、`DISPATCH_TASK`、`VERIFY_LOCAL`、`COMPLETE_ORACLE_TASK`、`RECONCILE_SUSPECT` 以及既有 `RETRY_*`/`FALLBACK_*`），禁止硬编码静态 `request_id`（如 `"dispatch-1"`、`"verify-1"`、`"oracle-register-1"`、`"reconcile-1"`）。
  2. `DISPATCH_TASK` 的 `request_id` 必须确定性编码 `scope_id`、`task_id`、`task_revision`、该任务历史 attempt 计数以及不含 `request_id` 的规范化 payload 摘要前缀（例如 `dispatch-{scope}-{task_id}-r{task_rev}-a{task_attempts}-{payload_hash[:8]}`）：
     - 同一项目下不同任务（如 `test-v1` → `develop`）、同一任务的连续重试（attempt 计数递增）、以及二轮 `change.apply` 后的新增/修订任务，均生成互不冲突的 `request_id`；
     - 在状态未变化时重复读取 `project.brief` 或重复执行同一推荐命令，生成完全一致的 `request_id`，严格保持幂等重放，绝不新开第二个 Worker。
  3. `VERIFY_LOCAL` 的 `request_id` 确定性编码 `scope_id`、`test_task_id`、`develop_task_id` 与双方最新已验证提交前缀，避免首轮失败→重试通过→二轮验证复用 `"verify-1"` 触发 `STATE_CONFLICT`；其余 `next_actions` 写命令同样按实体 ID 与目标 revision 确定性构造。
- **验收标准**：新建本地项目执行完整两轮交付 + 至少 1 次原生 `task.retry` 修复，每次**原样执行** `project.brief` 推荐的 `DISPATCH_TASK` 与 `VERIFY_LOCAL` 命令：**0 次 `STATE_CONFLICT`，0 次人工修改 `request_id`**；同一状态重复提交同一 `DISPATCH_TASK` 命令触发幂等重放且不产生第二个 attempt。
- **来源**：2026-12-06 六轮外部用户盲测反馈 P2-01；状态 `approved / complete`（候选 `6a747b2`）。

## COCO-BETA-R33 多文件提交精准 Oracle 预览消歧、显式 `document_path` 与文档对齐（关闭六轮 P2-02、P2-03 与示例对齐）

- **要求（`controller/intent.py`、`controller/core.py`、`controller/command_contracts.py`、`controller/console_static/app.js`、`skills/`）**：
  1. **显式绑定与校验（可选、向后兼容）**：`oracle.register` 与 `oracle.draft` 公开契约新增可选字符串字段 `document_path`（指向提交 patch 中的目标 Oracle 文档相对路径）；当传入 `document_path` 且 `content_ref` 为 `git_commit` 回执时，控制器校验该路径确实存在于该次提交的 patch 文件清单中（不存在则拒绝 `INPUT_INVALID` 且 `field_path="/document_path"`），并将 `oracle_document_path` 持久化到 Oracle 记录中。
  2. **零额外参数自动消歧**：当未显式传入 `document_path` 而单次 `git_commit` patch 包含多个 Markdown 文件（例如二轮测试提交同时沿用 `docs/oracle-v1.md` 并新增 `docs/oracle-v2.md`）时，`_resolve_oracle_preview` 按以下优先级确定主预览文档：
     - 优先级 1：Oracle 记录显式绑定的 `oracle_document_path`；
     - 优先级 2：路径/文件名与 `oracle_id` 或作者 `task_id` 的标识/版本词元（如 `v2`、`r2`、`oracle-v2`）匹配度；
     - 优先级 3：降低内容摘要与同项目既有更早 Oracle 已展示 Markdown 正文完全相同的沿用文档权重，优先选择本轮新增/变更的 Markdown 文档；
     - 优先级 4：优先含 `oracle` 关键词的路径高于 `README.md` 等通用文档，同等条件下按自然版本/路径稳定决胜。
  3. **可追溯元数据与控制台展示**：`project.brief(include_details=True)` 的 `details.oracles[*]` 附加 `oracle_document_path`（解析自 git patch 时的选中相对路径）以及当存在多个 Markdown 候选时的 `oracle_candidate_paths`；`coco-console`（`controller/console_static/app.js`）以纯文本节点展示选中文档路径，严守零 XSS / 严格 CSP。
  4. **文档时点与首跑示例统一（关闭 P2-02 与示例差异）**：`skills/common.md` 与 Beta 7 `README.md` 准确声明 `delivery-mcp` 在未提供 `COCO_TOKEN` 时允许标准 MCP stdio `initialize` 握手并在所有工具调用阶段 fail-closed 拒绝（`AUTH_REQUIRED`，零越权读取）；`skills/SKILL.md` 首跑速查配置与 `README.md` 统一采用 `local` 组与 `codex_exec` harness 示例。
- **验收标准**：复现六轮真实场景（V1 提交 `docs/oracle-v1.md`，V2 提交同时包含完全相同的 `docs/oracle-v1.md` 与新增 `docs/oracle-v2.md`），**无需传入额外参数**，`project.brief(include_details=True)` 与控制台 `/api/snapshot` 中 `oracle-v1` 展示 `# V1 ...`（`oracle_document_path="docs/oracle-v1.md"`），`oracle-v2` 准确展示 `# V2 ...`（`oracle_document_path="docs/oracle-v2.md"`）且即使文件名不含版本号（如 `docs/a-spec.md` 与 `docs/b-spec.md`）仍能借历史正文去重选对 V2；显式 `document_path` 可精准覆盖且非法路径报 `INPUT_INVALID /document_path`。
- **来源**：2026-12-06 六轮外部用户盲测反馈 P2-02、P2-03 与体验建议；状态 `approved / complete`（候选 `6a747b2`）。
