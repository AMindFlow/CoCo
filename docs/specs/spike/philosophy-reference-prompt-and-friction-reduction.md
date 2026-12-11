---
summary: 定义 CoCo M20（Beta 17，COCO-BETA-R75～R78）冻结规格：方案 B 渐进式引用与续聊增量 Retry Prompt、纯设计哲学引导与重复卡片 A4 降噪、契约自描述与波次接管容错、原生已提交成果安全采纳与测试任务本地重开。
read_when:
  - 设计、实现、复核或验收 M20（Beta 17）方案 B 引用模式、agy_exec 增量续聊提示词、task.retry effort 参数、纯哲学设计引导、A4_FOCAL_COUNT 重复卡片降噪、command.contract response_shape、wave.start 接管、coco-architect 位置参数、原生已提交工作树采纳或 test 任务 reopen_completed_local
  - 核对 COCO-BETA-R75 至 COCO-BETA-R78 契约及对 M18/M19 局部历史断言的显式替代声明
---

# 纯哲学引导、方案 B 渐进引用与工程摩擦清零（philosophy-reference-prompt-and-friction-reduction 维度）

本维度基于 2026-12-09 A/B #10（`TriageDesk`）全量日志审计与用户明确裁决，定义 **M20 / Beta 17（`COCO-BETA-R75`～`R78`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**，严禁引入任何示例项目专有词。

## 对历史局部规格的显式替代声明

按用户 2026-12-09 明确决策，本规格显式替代以下三条历史约束：

1. **替代 M19 `COCO-BETA-R71` 第 4 条（保留 `max_chars=8000` 硬截断不动的暂缓边界）**：用户已正式采纳**方案 B（渐进式只读引用文件 + 结构化摘要）**，取代正文/代码块中间的硬截断 `...`（同步更新 `tests/test_m19_r69_r73_home_paths_recovery_locale_probe_resume_contract.py` 中对 `max_chars=8000` 字面调用的 AST 检查）。
2. **替代 M18 `COCO-BETA-R67` 与 M16 硬化测试中硬编码具体像素/位置处方**（`"single focal primary CTA comfortably above the desktop 900px fold at the natural end of the input path"` 及 `900px` 字面断言）：用户明确要求 CoCo 停止硬塞固定设计方案处方，回归纯设计哲学与成熟案例/规范启发（同步更新 `tests/test_m18_r64_r68_desktop_wakeup_stream_and_hci_craft_contract.py` 与 `tests/test_m16_hardening_regression.py` 中对上述硬编码短语的字面断言）。
3. **替代 M13 `COCO-BETA-R45` 仅限 `develop/change` 使用 `reopen_completed_local=true` 的限制**：本规格 `COCO-BETA-R78` 正式将其扩展覆盖已完成本地 `test/verification` 任务（同步更新 `tests/test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract.py` 中旧的本地 `test/verification` 拒收断言）。

---

## COCO-BETA-R75 方案 B 渐进式引用、续聊增量 Retry Prompt 与显式 `effort` 重试

- **要求（`controller/intent.py`、`controller/core.py`、`controller/command_contracts.py`、`adapters/cli_harnesses.py`）**：
  1. **方案 B 渐进式引用（替代硬截断）**：
     - 保留 `project.brief` 摘要路径（`_resolve_oracle_preview(..., max_chars=600)`）兼容不变。
     - 升级 `controller/intent.py` 的 `_resolve_oracle_document(store, scope, oracle, *, max_chars=600, prior_md_hashes=None, author_task_id=None, reference_dir=None, strip_workpacks=False)`，在 `_grant_lease`（`native_lease` 提示词构建）中启用 `strip_workpacks=True` 与 `reference_dir=<COCO_HOME>/projects/<scope_digest>/prompts`、`max_chars=8000`：
       - 当 `strip_workpacks=True` 时，先剥离冗余的 ```` ```coco-workpacks ... ``` ```` 围栏块（复用无损围栏范围解析），避免结构化 JSON 与自然语言正文重复计长；
       - 剥离后若剩余脱敏正文 `<= max_chars`，完整内联返回（无截断）；
       - 若仍超过 `max_chars` 且提供了 `reference_dir`，**禁止**在正文或代码块中间粗暴截断追加 `...`：改为将完整脱敏 Oracle 正文以安全原子方式写入 `<reference_dir>/oracle-<digest12>.md`（目录 `0700`、文件 `0600`、拒绝父链与目标符号链接），并在返回值内联**结构化摘要**（含 Markdown 标题目录、总字符数、`oracle_document_path`（如有）与完整只读引用路径 `reference_path`，指示 Agent 按需读取全文）。
     - 在 `adapters/cli_harnesses.py` 中，当 `_build_prompt` 经 `_deduplicate_oracle_text` 去重后的 `oracle_text` 仍超过 `8000` 字符且调用方提供 `artifact_dir`（如 `result_path.parent`）时，同样采用方案 B 落盘只读 `0600` 引用文件（防符号链接）并在提示词内联章节目录 + 引用路径，避免半截代码块进入提示词。
  2. **`agy_exec` 续聊增量 Retry Prompt 与大 `retry_context` 方案 B**：
     - 在 `adapters/cli_harnesses.py` 新增 `_build_resume_delta_prompt(context, *, artifact_dir=None)`：
       - 当 `_run_agy_exec` 携带合法 `resume_conversation_id`（`--resume <id>`）续接上一轮会话时，向 `--resume` 传递**精简增量 Prompt**，仅包含当前任务 ID、`owned_paths`、`retry_reason`、精简 `Retry Visual Feedback`（含持久化截图路径、审计/审查结论）及本轮修复指令，**不再重复灌入**完整 `Confirmed Baseline Requirements`、`Design Reference Catalogue` 与冗长通用规则；
       - 若 `retry_context` 序列化长度 `> 2000` 字符，采用方案 B 将完整脱敏 `retry_context` JSON 落盘为 `0600` 只读文件（防符号链接）并在增量 Prompt 中提供精简摘要与引用路径；
       - 在增量 Prompt 中明确提示：若本轮重试仅为局部文案、样式微调或已附目标截图的窄改动，直接定向修改并退出交由 CoCo 受管验证核验，无需重复搭建完整 `coco-ui-mock-preview` 流程；
       - **安全回退**：当 `--resume <conversation_id>` 执行返回非零退出码或无有效 JSON 结果事件而触发自动全新会话回退（不带 `--resume`）时，**必须切换回完整 `_build_prompt(context, oracle_text, ...)`**，严禁将缺少完整上下文的增量 Prompt 发给全新会话。
  3. **`task.retry` 显式 `effort` 参数**：
     - 在 `controller/command_contracts.py` 与 `controller/core.py` 为 `task.retry` 增加可选字段 `effort`（允许枚举：`low`、`medium`、`high`、`xhigh`、`ultra`、`max`），用于定向升降推理档位（如视觉精修重试显式指定 `effort: "medium"`）；
     - `effort` 与 `escalate_effort: true` 互斥，非法枚举或同时传入两者时抛 `INPUT_INVALID`（带精确 `field_path`）；
     - 设置 `effort` 时同步维护 `effort_oracle_binding`（保持既有冻结 Oracle 有效，不触发 `ORACLE_INPUT_DRIFT`），并在 `task.retried` 事件记录 `retry_effort_from` 与 `retry_effort_to`。
- **验收标准**：超 8000 字符的 Oracle 在 `_grant_lease` 与 `_build_prompt` 路径中剥离冗余 `coco-workpacks` 后仍超长时落盘 `0600` 引用文件并输出结构化目录摘要（零 `...` 硬截断、零半截代码围栏）；`agy_exec --resume` 首调使用短增量 Prompt 且不含完整 `Confirmed Baseline Requirements`，大 `retry_context` 落盘引用文件，模拟 `--resume` 失败回退全新会话时自动改用完整 Prompt；`task.retry(effort="medium")` 成功更新任务 `resource_policy.constraints.effort` 且保持冻结 Oracle 有效，`effort` 与 `escalate_effort=true` 互斥报错。

---

## COCO-BETA-R76 纯设计哲学引导、多视图原型与 `A4_FOCAL_COUNT` 重复卡片降噪

- **要求（`controller/design_references.py`、`adapters/cli_harnesses.py`、`controller/architect.py`、`controller/ui_probe.py`）**：
  1. **纯化为设计哲学与成熟案例/规范启发（移除固定实现处方）**：
     - 升级 `controller/design_references.py`：
       - 保留 `DESIGN_CATALOGUE_VERSION == 1`、全部 8 个 `LAYOUT_ARCHETYPES`、全部 5 个 `DESIGN_PHILOSOPHY_PROFILES`（`auto`、`tactile_glass`、`editorial_craft`、`neutral_utility`、`none`）、`>= 8` 个成熟参考体系名（`Apple HIG`、`Material 3`、`Stripe`、`VS Code`、`Figma`、`Notion`、`Airtable`、`GitHub Primer`、`Shopify Polaris`、`Refactoring UI`、`WCAG 2.2`、`Raycast`、`ChatGPT`）、`render_design_catalogue_summary` 长度 `200..12000` 及零 Demo 过拟合词；
       - 完整表达**空间与动作分层哲学**：把空间留给信息，**高频直接操作留在便于操作的主层级**，**低频创建/编辑/配置动作收进待触发的次层级**（如弹窗、抽屉、浮层），按业务频率自然分层而非一刀切强迫固定模板；
       - 新增 **Return-to-Origin 导航连续性哲学**（`navigation_return_continuity`）：同一详情页可从多个来源视图（如列表、看板、总览）进入时，返回操作必须回到用户直接进入的上一层视图并保留原筛选与浏览上下文，不得硬编码跳回固定单一页；
       - 保留 Hick's Law、Fitts's Law、Gestalt、Recognition over Recall & Immediate Feedback 等经典 HCI 哲学，并明示参考案例/规范用于激发模型结合用户需求做**有创意、贴合场景的推导落地**，而非机械复制固定模板；
       - `DESIGN_PHILOSOPHY_GUIDANCE` 聚焦材质、光影、层级、节奏等设计哲学（含受现实精致物品与 Apple Liquid Glass 启发的 `tactile_glass`，以及 `none` 零美学偏好），不强制固定组件外观或具体像素方案。
     - 清理 `adapters/cli_harnesses.py` 中 `t-oracle` 与 UI `develop` 提示词的固定实现处方：
       - 彻底移除硬编码具体控件/样式/位置处方（如 `"never render visible native radio/checkbox circles inside bordered choice chips"`、`"at most 2 visible border nesting levels"`、`"monospace typography for code/data payloads"`、`"single focal primary CTA comfortably above the desktop 900px fold..."`）；
       - 改为提示 Agent 结合用户需求与规格、完整 HCI 设计哲学（空间留给信息、高频留主层/低频进次层、Return-to-Origin 导航连续性、Hick/Fitts/Gestalt/Recognition over Recall）及成熟参考案例/规范自主推导高质量设计；继续保留 `ui_locale` 用户语言保真与按需阅读目标仓库 `docs/.agent/conventions/frontend.md` 的提示。
  2. **`design_brief.view_archetypes` 可选多视图映射**：
     - `controller/architect.py` 允许 `design_brief` 携带可选 `view_archetypes` 对象（1..12 个键值对，非空视图名 → 合法 `LAYOUT_ARCHETYPES` 值），用于多页面应用为不同视图声明各自匹配的空间原型，并在 `_render_design_brief` 输出。
  3. **`coco-ui-probe` `A4_FOCAL_COUNT` 重复卡片/行级高频操作降噪**：
     - 在 `controller/ui_probe.py` 评估 `A4_FOCAL_COUNT` 时，识别位于同一父容器下重复兄弟条目容器（`<article>`、`<tr>`、`<li>`、`[role="listitem"]`、`[role="row"]`，父容器内至少有 `2` 个同类兄弟条目且单个条目内 `satFilled` 主按钮数 `<= 2`）中的重复行级/卡片级高频操作按钮；
     - 将同一重复条目组内的 `satFilled` 按钮折叠计为最多 `1` 个有效焦点槽位（`effective_focal_count`），并在 `visual_telemetry` 透出 `repeated_item_action_count`、`raw_focal_count` 与 `effective_focal_count`；
     - 页面顶栏/全局区域互相竞争的 `> 3` 个非重复主按钮仍照常触发 `A4_FOCAL_COUNT`，缺失主按钮（`0` 个，非窄屏表单例外）仍照常触发 `A4_FOCAL_COUNT`。
- **验收标准**：`render_design_catalogue_summary` 完整涵盖空间留给信息 + 高频留主层/低频进次层 + Return-to-Origin + 经典 HCI 法则；`adapters/cli_harnesses.py` 提示词零硬编码具体控件/边框/900px CTA 位置处方；`validate_design_brief` 接受合法 `view_archetypes` 并拒绝非法键/未知原型；含 6 张各带 1 个高亮状态流转按钮的看板卡片页面不误报 `A4_FOCAL_COUNT` 且遥测记录 `repeated_item_action_count >= 6`，而 4 个页面级并列高亮按钮仍准确触发 `A4_FOCAL_COUNT`。

---

## COCO-BETA-R77 契约 `response_shape` 自描述、`wave.start` 接管容错与 CLI/技能收敛

- **要求（`controller/command_contracts.py`、`controller/core.py`、`controller/architect.py`、`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`、`docs/specs/spike/home-paths-recovery-locale-and-resume.md`）**：
  1. **`command.contract` 增加 `response_shape` 元数据**：
     - `inspect_command_contract(command)` 返回新增 `response_shape` 对象：
       - `envelope`: `"envelope_result"`（标准写命令返回 `{"accepted": true, "result": ..., "events_cursor": <int>}`）、`"top_level_object"`（直接返回 JSON 对象）或 `"top_level_array"`（直接返回 JSON 数组，如 `events.read`、`checkpoint.list`）；
       - `top_level_keys`: 顶层典型键列表（数组形态时可为空列表并附 `item_keys`）；
       - 对 `envelope_result` 可选附典型 `result_keys`。
     - 覆盖高频命令（至少精确声明 `project.status`、`task.get`、`subagent.status`、`events.read`、`wave.status`、`project.brief`、`verification.screenshots`、`verification.materialize_local`、`home.paths.get`、`wave.acquire`、`wave.start`、`lease.release`、`task.retry`、`baseline.confirm`、`oracle.apply_decomposition`、`candidate.freeze_local`），消除 Leader 对查询接口误读 `.result` 的摩擦。
  2. **`wave.start` 显式 `task_ids` 容错接管在飞 `cli_sandbox` 尝试并跳过已终态任务**：
     - 在 `controller/core.py`（`wave_start`）与 `controller/command_contracts.py` 为 `wave.start` 增加可选布尔字段 `attach_running`（默认 `true` 语义下或显式传 `task_ids` 时统一生效）：
       - 当传入 `task_ids` 时，逐项校验任务存在（不存在报 `NOT_FOUND`）；
       - 分类归拢：`ready` 任务进入待派发队列；已在当前运行期拥有开放 `cli_sandbox` 尝试的任务自动纳入 `watched_attempt_ids` 接管监控；处于 `DONE` 或已产出可验 `OUTPUT_READY` 的任务安全跳过（不触发 `STATE_CONFLICT`）；
       - 若存在真正未就绪/被依赖阻塞/已失败或仅有 `native_lease` 且未产出完成态的非法任务，保持 fail-closed 抛 `STATE_CONFLICT`（`details` 附 `not_ready_task_ids`）；
       - 若 `ready` 与 `watched` 合计为空（全部已终态、无待派发或待监控目标），抛 `STATE_CONFLICT` 说明无可派发或可监控任务；
       - 当 `auto_verify: true` 时，继续对 `ready` + `watched` 全量执行 `_require_wave_oracle` 一致性守卫。
  3. **`coco-architect validate` 兼容位置参数**：
     - `controller/architect.py` 的 `validate` 子命令同时接受 `coco-architect validate --file <path>` 与 `coco-architect validate <path>`；两者皆缺或同时指定时返回 `INPUT_INVALID`（退出码 `2`）。
  4. **文档笔误修正与 `managit` 治理边界提示**：
     - 修正 `docs/specs/spike/home-paths-recovery-locale-and-resume.md` 第 60 行 `baseline.approve` → `baseline.confirm`；
     - 在 `skills/SKILL.md`、`skills/roles/leader.md` 与 `README.md` 精炼补充：在 `managit` 治理的目标仓库中，人工验收前新建规格写入 `docs/specs/spike/` 且代码保留在特性分支不得提前合并 `main`；提示用 `command.contract` 查 `response_shape`、`task.retry(effort=...)` 与 `wave.start` 接管在飞尝试；严格保持 `SKILL.md` + `leader.md` 合计 `<= 22,000` 字节且零 Demo 过拟合词。
- **验收标准**：`command.contract` 返回准确的 `response_shape`（`project.status` 为 `top_level_object`、`events.read` 为 `top_level_array`、`wave.start` 为 `envelope_result`）；`wave.start(task_ids=[done_id, running_cli_id, ready_id])` 成功接管在飞尝试、派发就绪任务并忽略已 `DONE` 任务，传入依赖未满足任务仍报 `STATE_CONFLICT`；`coco-architect validate <path>` 与 `--file <path>` 均返回合法校验 JSON；`SKILL.md + leader.md <= 22,000 B`。

---

## COCO-BETA-R78 原生已提交工作树安全采纳与 `test` 任务本地重开

- **要求（`controller/core.py`）**：
  1. **原生已提交工作树安全采纳**：
     - 在 `_prepare_native_output` 中，当隔离工作树干净（去除缓存产物后 `not files`）且 `binding["head"] != binding["base_commit"]` 时，即使 `lease.release` 未显式传 `auto_commit_worktree: false`（默认 `True`），也直接调用 `resolve_git_output(self.store, project, task, binding["head"])` 进行完整的祖先关系、`owned_paths` 边界、符号链接/文件模式及非空 diff 校验并安全采纳该提交；
     - 严格保留安全底线：若 `binding["head"] != binding["base_commit"]` **同时**存在未提交的非缓存改动（`bool(files)`），仍走 `commit_worktree_output` 并 fail-closed 抛出 `WORKSPACE_HEAD_CHANGED`；若既无提交前进又无工作树改动，仍拒收空产物。
  2. **`task.retry(reopen_completed_local=true)` 扩展支持本地 `test` 任务**：
     - 在 `task_retry` 中将 `reopen_completed_local` 适用范围从仅限本地 `(develop, change)` 扩展至本地 `(develop, change)` 与本地 `(test, verification)`（均须 `deliver_to == "local"`、`state == "DONE"`、`completion_tier == "local"`、`terminal_confirmed is True`、无 `pending_change_id`、无 `policy_revalidation`、无开放尝试）；
     - 重开后清空 `completion_tier`、`delivery_outcome`、`verified_output_ref`、`completion_review_ref`、`local_verification_id`、`local_verification_ref`、`verified_combined_tree` 等完成态字段，保留原冻结 `oracle_ref` 并将任务置回 `READY` 且记录 `task.retried` 事件（`reopen_completed_local: true`）。
- **验收标准**：原生 `native_lease` 子代理在隔离工作树内自行完成合规 `git commit` 后，`lease.release`（不传 `auto_commit_worktree`）成功采纳该提交进入 `OUTPUT_READY`；若存在越界路径提交仍报 `OWNED_PATH_VIOLATION`；若既有新提交又有未提交脏文件仍报 `WORKSPACE_HEAD_CHANGED`；已完成本地验收的 `test/verification` 任务通过 `task.retry(reopen_completed_local=true)` 成功回到 `READY` 且保留 `oracle_ref`，非 `local` 或非 `DONE` 的 `test` 任务仍报 `STATE_CONFLICT`。
