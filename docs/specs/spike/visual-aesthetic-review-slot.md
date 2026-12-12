# Spike Spec：可配置的独立审美复核 Agent 槽位（Issue #4）

- **状态**：`in_progress`（已冻结验收条款，待独立 Test 红测与实现）
- **需求追踪**：`COCO-BETA-R89`、`COCO-BETA-R90`（GitHub Issue #4）
- **目标**：在资源池与视觉复核闭环中支持显式配置独立审美复核槽位（如路由至 `agy_exec` `claude-opus-5-5-high`），通过 WP2 受管只读派发通道对持久化截图与设计基线执行上下文隔离的双轴审美评价，绑定作者/审阅模型家族溯源与可移植回执，并在未配置时优雅降级至既有 Leader 手工 `review.record_visual` 流程。

---

## COCO-BETA-R89：`visual_review` 资源池角色、模型家族推断与上下文隔离的 `review.evaluate_visual`

1. **可选 `"visual_review"` 资源池角色与模型家族溯源（`controller/resources.py`、`controller/resource_ops.py`）**：
   - 在 `resources.json` 的 `pool` 中原生支持可选角色 `"visual_review"`，保持 `READER_VERSIONS = ("legacy-v0", 1)` 与 `schemaVersion = 1` 不变（零 schema 升级破坏，既有配置 100% 兼容）。
   - 在 `controller/resources.py` 暴露 `infer_model_family(model: str | None, harness: str | None = None) -> str`：
     - `claude` / `opus` / `sonnet` / `haiku` -> `"claude"`；
     - `gemini` 或 `agy` hydrogen 别名 -> `"gemini"`；
     - `gpt` / `o1` / `o3` / `o4` / `codex` -> `"gpt"`；
     - `deepseek` -> `"deepseek"`；`qwen` -> `"qwen"`；其余 -> `"other"`。
   - 在 `resources.overview` 与 `resources.candidates` 的选项视图（`options` / `candidates`）中透出 `"model_family"` 字段（不改动既有嵌套 `entry` 字段结构）。

2. **受管只读、上下文隔离的 `review.evaluate_visual`（CLI + MCP + 契约表）**：
   - 新增项目级写命令 `review.evaluate_visual`（角色限于 `operator` / `leader`，`scope_kind="project"`，`reject_unknown=True`），完整注册于 `controller/command_contracts.py`（`COMMAND_CONTRACTS`、`category="verification"`、`_OBJECT_KEYS`、`_RESULT_KEYS`）及 `mcp_facade.py`（`delivery_review_evaluate_visual`）。
   - 入参：必填 `scope_id`、`request_id`、`config_groups`（非空字符串列表）；可选 `run_id`、`verification_id`（缺省取当前 run 最新一条带持久化截图的 `PASSED` 本地验证）、`constraints`、`ordered_option_ids`、`allow_same_family`（布尔值，默认 `False`）、`timeout_seconds`（`10..3600`，默认 `300`）。
   - **选型、优雅降级与异家优先**：
     - 严格从 `"visual_review"` 角色解析受管候选（不回退到 `develop`）；若未配置 `"visual_review"` 角色，返回 `RESOURCE_ROLE_UNCONFIGURED`（携带可恢复提示 `review.record_visual`）；若角色已配置但无可用候选，返回 `RESOURCE_UNAVAILABLE`（携带可恢复提示）。
     - 从目标 `verification` 关联的 `develop_attempt_ids`（或 `develop_attempt_id`）收集 `author_models` 与 `author_families`。当 `"visual_review"` 池中存在 `model_family not in author_families` 的异家可用候选时，**默认优先选择异家候选**（除非调用方显式用 `ordered_option_ids` 指定顺序）；若仅存在同家候选：当 `allow_same_family` 为 `False` 且项目策略 `policy.require_heterogeneous_visual_review is True` 时以 `RESOURCE_FAMILY_CONFLICT` 拒绝，否则允许执行并在回执中记录 `same_family_warning=True`。
   - **严格上下文隔离与受管只读执行**：
     - 复用 WP2 `harness.dispatch` 受管只读通道（`purpose="visual_review"`、`role="visual_review"`、`sandbox_mode="read_only"`），通过 `attachment_relpaths` 传入经 `local_verification.resolve_screenshots` 校验的持久化 PNG 截图（经不可变 spool 快照消费）。
     - Prompt 仅允许包含四类输入：(1) 持久化截图相对路径清单；(2) 冻结 Oracle 的 `design_brief` 与 `ui_locale`；(3) 用户 `baseline` 需求摘要、`design_profile` 与 `design_guidance`；(4) `ui_probe` 客观指标摘要（`viewports`、`audit_passed`、`ergonomics` 信号）。**严禁**注入任何 Develop attempt 对话/摘要、代码 diff、源码片段或测试源码。
   - **严格双轴 JSON 解析与可移植回执落盘**：
     - 要求审阅模型返回严格 JSON（支持剥离单一 markdown json 代码围栏）：`{"verdict": "PASS"|"NEEDS_POLISH", "ergonomics_passed": bool, "aesthetics_passed": bool, "summary": str, "findings": [str]}`；格式非法、`verdict` 越界、或 `verdict == "PASS"` 但任一轴为 `False` 时必须以 `RESULT_INVALID` 拒绝，绝不落盘虚假通过记录；若 `verdict == "NEEDS_POLISH"` 且 `findings` 为空，则以 `summary` 补足非空 `findings`。
     - 将脱敏后的审阅输出与结构化判定写入内容寻址 `"evidence"` 对象（`evidence_ref`，必须通过 `recovery._portable_object` 检查：零本机路径、零 `_UNPORTABLE` 键、零密钥），并持久化 `"visual_review"` 记录：绑定 `visual_review_binding(verification)` + `review_source="managed_slot"`、`independent_readonly=True`、`reviewer_id`、`reviewer_model`、`reviewer_family`、`reviewer_harness`、`reviewer_effort`、`option_id`、`attempt_id`、`dispatch_id`、`author_models`、`author_families`、`same_family_warning`、`evidence_ref`。

---

## COCO-BETA-R90：手工复核溯源、策略门禁、跨设备可移植性与 `coco-console` 展示

1. **手工复核溯源与策略门禁（`controller/core.py`、`controller/project_policy.py`）**：
   - 扩展 `review.record_visual` 支持可选溯源字段 `reviewer_model`、`reviewer_harness`、`reviewer_effort`（未传时保持既有必填/可选语义不变），统一写入 `review_source="leader_manual"`、`independent_readonly=False`、`reviewer_family`（推断值或 `None`）及关联 `author_models` / `author_families`。
   - 支持项目策略布尔项 `policy.require_independent_visual_review`（默认 `False`）与 `policy.require_heterogeneous_visual_review`（默认 `False`）：当 `require_independent_visual_review` 为 `True` 时，`candidate.freeze_local` 除要求匹配当前验证的 `PASS` 视觉复核外，还必须校验 `review_source == "managed_slot"` 且 `independent_readonly is True`（若仅有 `leader_manual` 记录则以 `CANDIDATE_PHASE_INCOMPLETE` 拒绝）；默认 `False` 时既有手工 `review.record_visual` 流程 100% 兼容。
2. **Issue #7 跨设备可移植兼容与 Stage 归档（`controller/recovery.py`、`controller/stages.py`）**：
   - 将 `"visual_review"` 与 `"local_candidate"` 加入 `controller/recovery.py:_PORTABLE_KINDS` 与 `controller/stages.py:_HISTORICAL_KINDS`，保证含独立审美复核回执与本地候选的项目可完整通过加密 `handoff.export` / `handoff.import` 迁移且零本机路径/密钥泄漏。
3. **`project.brief` 摘要与 `coco-console` UI 展示（`controller/intent.py`、`controller/console_static/`）**：
   - 保留 `project.brief["visual_review_summary"]` 既有键（`required`、`verification_id`、`latest_review`、`current_verification_approved`），新增 `slot_configured`、`slot_available`、`configured_candidates`（含 `option_id`、`model`、`effort`、`harness`、`model_family`、`available`）、`latest_review_source`、`independent_readonly`、`reviewer_provenance`、`author_provenance`，并在 `details["visual_reviews"]` 透出当前 run 视觉复核列表。当需要视觉复核且 `slot_available is True` 时，`next_actions` 推荐 `code="EVALUATE_VISUAL_REVIEW"`（指向 `review.evaluate_visual`）；当 `slot_available is False` 时维持既有 `code="RECORD_VISUAL_REVIEW"` 不变。
   - 更新 `controller/console_static/{index.html,app.js,styles.css}`：
     - `#rp-role` 角色列表包含 `'visual_review'`，`NEXT_ACTION_NOTES` 补充 `EVALUATE_VISUAL_REVIEW` 与 `RECORD_VISUAL_REVIEW`；
     - 在项目概览区渲染「独立视觉审美复核」卡片，清晰展示槽位配置/可用状态、候选模型与家族徽章、最新判定（`PASS` / `NEEDS_POLISH`）、人体工学与视觉审美双轴状态、`author_families -> reviewer_family` 溯源回执及 `findings` 列表，并在 `?demo=1` 预览数据中提供完整示例；
     - 严守既有严格 CSP 不变量：零内联 `<script>`/`<style>`/`style="..."`/`setAttribute('style', ...)`/`innerHTML`/`outerHTML`/`insertAdjacentHTML`/`COCO_TOKEN`，全部通过 `h(...)` 构建 DOM，保留 `normOption` 嵌套 `entry` 解包，通过 `node --check controller/console_static/app.js`。
