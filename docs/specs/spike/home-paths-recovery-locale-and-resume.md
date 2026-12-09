---
summary: 定义 CoCo M19（Beta 16，COCO-BETA-R69～R73）冻结规格：COCO_HOME 额外可用路径与控制面板 UI、零摩擦恢复与波次一致性、用户语言 ui_locale 对齐、ui_probe ESM 点击修复与移动表单优化、agy_exec 重试续聊与真正并行混合调度。
read_when:
  - 设计、实现、复核或验收 M19（Beta 16）COCO_HOME 额外可用路径、coco-console 路径管理 UI、task.retry fresh_workspace、ui_locale、ui_probe click_text 或 agy_exec 会话续接
  - 核对 COCO-BETA-R69 至 COCO-BETA-R73 契约与严禁修改字符/文件截断逻辑的显式边界
---

# 运行目录白名单、零摩擦恢复、语言对齐与探针/续聊优化（home-paths-recovery-locale-and-resume 维度）

本维度基于 2026-12-09 A/B #9（`PromptLab Arena`）Codex Desktop 原位异步唤醒实测复盘与用户授权，定义 **M19 / Beta 16（`COCO-BETA-R69`～`R73`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**，且按用户明确边界 **不修改任何字符截断（如 `max_chars=8000`）或文件大小截断逻辑**。

## COCO-BETA-R69 `COCO_HOME` TCC 保护门禁、用户可配置额外可用路径与 `coco-console` UI

- **要求（`controller/home_security.py`、`controller/core.py`、`controller/daemon.py`、`controller/command_contracts.py`、`controller/doctor.py`、`controller/console_server.py`、`controller/console_static/*`）**：
  1. **用户额外可用路径策略文件**：新增按主机用户隔离的允许路径策略存储（默认 `~/.config/coco-delivery/allowed-paths.json`，支持环境变量 `COCO_ALLOWED_PATHS_FILE` 覆盖以便隔离测试；目录 `0700`、文件 `0600`、原子替换）。格式为 `{"schema_version": 1, "allowed_paths": ["..."]}`。
  2. **严格路径校验**：每条用户添加的额外可用路径必须为非空绝对路径、无 NUL/控制字符、不含 `..` 路径段、不可为符号链接（且已存在时须为目录）、禁止添加文件系统根目录 `/` 或用户主目录 `$HOME` 本身；自动去重规范化。非法输入报 `INPUT_INVALID` 并带 `field_path`。
  3. **macOS TCC 保护路径前置检查**：在 `controller/home_security.py` 提供 `inspect_home_path_policy(home, *, platform_name=None, user_home=None, policy_file=None)`。当宿主为 macOS（`darwin`）且 `COCO_HOME` 位于 `~/Documents`、`~/Desktop`、`~/Downloads` 任一 TCC 受保护目录下（且**未被**策略文件中的任一 `allowed_paths` 前缀覆盖）时，`inspect_private_home` / `require_private_home` / `ensure_private_home` 必须前置拒收并抛出 `HOME_TCC_RESTRICTED`（`details` 包含 `tcc_root`、`recommended_paths`、`allowed_paths_file`、`recoverable_action`），避免 `launchd` Runner 在后台静默卡死。若用户已将该目录（或其父目录）加入 `allowed_paths`，则放行并标记 `allowed_by_user_policy: true`。
  4. **公开控制命令与控制台 HTTP API**：
     - 注册 `home.paths.get`（`scope_id: "authority"`，返回 `current_home`、`tcc_restricted`、`allowed_by_user_policy`、`tcc_protected_roots`、`allowed_paths`、`recommended_paths`、`policy_path`）与 `home.paths.update`（`scope_id: "authority"`、`request_id`、`action: "add"|"remove"|"set"`、`path` 或 `paths`）。
     - `controller/console_server.py` 暴露同源/Cookie 保护的 `GET /api/home-paths` 与 `POST /api/home-paths`（代理至 `home.paths.get` / `home.paths.update`，遵循既有脱敏与错误状态码规范）。
     - `controller/console_static/`（`index.html`、`styles.css`、`app.js`，由 Claude Opus 5.5 实现）在 `coco-console` 提供清晰中文 UI 面板：展示当前 `COCO_HOME` 与 TCC 路径安全状态、推荐安全路径，以及用户可交互增删的“额外可用路径”列表（含校验提示与 `?demo=1` 离线演示兼容）。
- **验收标准**：macOS 下未放行的 `~/Documents/...` 被前置拦截报 `HOME_TCC_RESTRICTED`；通过 `home.paths.update(action="add")` 或控制台 `POST /api/home-paths` 添加后放行并持久落盘；非法路径（相对路径、`..`、符号链接、`/`、`$HOME`）被拒绝；`coco-console` 页面正常渲染、增删可用且无控制台报错。
- **来源**：2026-12-09 用户要求第 1 条（`COCO_HOME` 支持用户自行添加额外可用路径并在 CoCo 控制面板提供 UI）及 A/B #9 TCC 实测归因；状态 `approved / complete`（候选 `f5d3ffe`）。

## COCO-BETA-R70 零摩擦工作树恢复、`STATE_CONFLICT` 修订提示与 `wave.start` Oracle 一致性守卫

- **要求（`controller/core.py`、`controller/workspaces.py`、`controller/daemon.py`、`controller/command_contracts.py`）**：
  1. **`task.retry` 支持 `fresh_workspace: boolean`**：当 `fresh_workspace: true` 且目标任务处于 `FAILED`/`BLOCKED`/`LOST`（或已终结失败尝试、无在飞开放尝试、且未产生有效完成态集成）时，清空失效的 `workspace`/`worktree_branch`/`worktree_base_commit` 绑定同时**保留原 `oracle_ref`**；`workspaces.py` 允许已通过 `fresh_workspace` 重置且无开放尝试的任务重新 `workspace.prepare` 到当前 `COCO_HOME` 下新的隔离工作树，彻底消除 `t-ui` 退役重建瀑布。
  2. **`STATE_CONFLICT` 结构化修订提示**：当 `oracle.bind`、任务/项目 CAS 校验触发 `Expected revision does not match` 时，在 `DeliveryError.details` 明确携带 `expected_revision` 与 `current_revision`，消除 Leader 盲猜版本号重试。
  3. **`wave.start` Oracle 一致性守卫与全量收编**：当 `wave.start` 启用 `auto_verify: true` 时，检查全部 `watched_attempt_ids` 与待派发 Develop 任务的 `oracle_ref` 是否与目标 `test` 任务一致；若不一致立即前置报 `ORACLE_MISMATCH`（附 `expected_oracle_id` 与 `mismatched_task_ids`），不再等到 10 分钟后静默漏测前端；同时 `_run_wave_job` 自动验证时必须校验 `verification_action` 已涵盖全部终态受监控 Develop 任务。
- **验收标准**：失效工作树 `LOST` 任务通过 `task.retry(fresh_workspace=true)` 一次恢复并保留 `oracle_ref` 且可重新 `workspace.prepare`；`oracle.bind` 修订冲突返回 `current_revision`；跨 Oracle 不一致的 `wave.start` 被前置拦截报 `ORACLE_MISMATCH`。
- **来源**：2026-12-09 A/B #9 恢复瀑布与自动验证漏前端归因；状态 `approved / complete`（候选 `f5d3ffe`）。

## COCO-BETA-R71 用户语言 `ui_locale` 对齐与后端共享模块路径判定修复

- **要求（`controller/architect.py`、`adapters/cli_harnesses.py`）**：
  1. **`design_brief.ui_locale` 字段**：`controller/architect.py` 允许 `design_brief` 携带可选 `ui_locale` 字符串（如 `"zh-CN"`、`"en-US"`、`"ja-JP"` 或 `"auto"`，校验合法 BCP-47 风格标签或 `"auto"`），并在 `t-oracle` 契约说明中要求从用户原始需求语言识别并锁定 `ui_locale`（除非用户显式指定其他界面语言）。
  2. **提示词语言保真**：`adapters/cli_harnesses.py` 在 `_render_design_brief` 输出 `UI Locale: <ui_locale>`，并在 `t-oracle` 与 UI `develop` 提示词中明示：所有面向用户的界面导航、标题、按钮、表单标签、空态与错误提示必须匹配 `ui_locale`（或确认基线的用户语言），不得因框架模板为英文而擅自改成英文界面。
  3. **纯后端路径启发式纠偏**：修复 `_is_pure_backend_develop_task`，当 `owned_paths` 仅包含后端目录与共享纯逻辑模块（如 `public/core.mjs`、`public/domain.js`、`public/utils.ts` 等非视图文件，不含 `.html`/`.css`/`.jsx`/`.tsx`/`.vue`/`.svelte` 且文件名非 `app.*`/`index.*`/`main.*`/`ui.*`/`view*`/`page*`）时，不再误判为 UI 任务而注入 `Design Brief`。
  4. **显式边界（用户第 2 条）**：本条**严禁改动** `max_chars=8000` 或任何字符/文件大小截断行为。
- **验收标准**：`validate_design_brief` 接受合法 `ui_locale` 并拒绝非法值；UI Prompt 渲染 `UI Locale` 与用户语言保真约束；仅拥有 `["server", "public/core.mjs"]` 的任务被判定为纯后端任务且不注入 `Design Brief`；`max_chars=8000` 保持原样未改动。
- **来源**：2026-12-09 用户反馈 A/B #9 网页语言未贴中文及 `t-backend` 误注入 `Design Brief`；状态 `approved / complete`（候选 `f5d3ffe`）。

## COCO-BETA-R72 `coco-ui-probe` ESM 安全点击、命中诊断与窄屏表单 `A4_FOCAL_COUNT` 优化

- **要求（`controller/ui_probe.py`、`controller/local_verification.py`）**：
  1. **ESM 安全 `--click-text` 时序与诊断**：修复 `macos-webkit` 中 `didFinishLoadFor` 在 `waitMs` 之前过早同步点击导致 `<script type="module">` 事件监听尚未绑定而点击落空的问题——先等待页面脚本/模块初始 settle（并在找不到可交互目标时短轮询重试），执行点击并记录 `click_text_matched: bool`，再等待 `waitMs` 完成渲染采集与截图。
  2. **命中结果透传**：`coco-ui-probe` 单/多视口输出在提供 `--click-text` 时返回 `click_text_matched`（布尔值），`controller/local_verification.py` 在 `views` 汇总中透出 `click_text` 与 `click_text_matched`，若某视图配置了 `click_text` 但 `click_text_matched` 为 `false`，将其记为明确告警/诊断而非静默产出重复截图。
  3. **窄屏多控件表单页 `A4_FOCAL_COUNT` 降噪**：当视口宽度 `< 500px` 且 `visibleFormControls.length >= 4`、页面在自然阅读流下方存在可见且未遮挡的主 CTA（`primaryCta.found && !primaryCta.occluded`）时，仅在遥测 `visual_telemetry.mobile_below_fold_form_cta = true` 记录，不再触发 `A4_FOCAL_COUNT` 告警；桌面端（`>= 500px`）、缺失主 CTA 或 `focalCount > 3` 告警保持不变。
- **验收标准**：针对使用 `<script type="module">` 异步挂载导航事件的多标签页应用，`coco-ui-probe --click-text Templates` 成功切换视图并返回 `click_text_matched: true` 与差异化 DOM/截图；未命中文本时返回 `click_text_matched: false`；`390x844` 长表单页主按钮在自然流末尾时不误报 `A4_FOCAL_COUNT`。
- **来源**：2026-12-09 A/B #9 `ui_probe` `click_text` 未切页与移动端 `A4_FOCAL_COUNT` 告警归因；状态 `approved / complete`（候选 `f5d3ffe`）。

## COCO-BETA-R73 `agy_exec` 同工作树重试续聊与真正并行混合调度指引

- **要求（`controller/core.py`、`adapters/cli_harnesses.py`、`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`）**：
  1. **`agy_exec` 重试会话续接**：当 `task.retry` 在**同一完好工作树**（`fresh_workspace` 为 `false`）重试上一轮 `agy_exec` 尝试，且上一轮 `spool/<prev_attempt_id>/progress.json` 存在安全合法的 `conversation_id`（非符号链接、正则校验）时，在 `retry_context.resume_conversation_id` 传递该 ID；`_run_agy_exec` 优先以 `--resume <conversation_id>` 启动续聊以复用 Prompt Cache，若 `--resume` 启动返回非零退出码或无有效 JSON 结果，则自动无感回退为一次全新会话重试（不含 `--resume`），避免因上游会话过期导致重试失败。
  2. **真正并行混合调度与安全路径指引**：更新 `skills/SKILL.md`、`skills/roles/leader.md` 与 `README.md`（保持 `SKILL.md` + `leader.md` 合计 `<= 22,000` 字节且零 Demo 过拟合词）：
     - 明示 Codex Desktop 切勿将 `COCO_HOME` 放在 `~/Documents`/`~/Desktop`/`~/Downloads`（使用 `/tmp/...` 或通过 `home.paths.update` / `coco-console` 显式授权额外可用路径）；
     - 明示 **真正并行混合派发** 路径：在波次 2 仅用**单次** `wave.acquire(execution_mode="auto", task_ids=[...])` 同时后台启动 `agy_exec` 前端并领出全部 GPT `native_lease` 槽位，紧接着在**同一回合内**立即并发拉起全部原生 GPT `spawn_agent`（并快速检查一次 `subagent.status` 确认 `agy_exec` 已产出 `live_progress`），实现前后端真实墙钟重叠；
     - 明示在 `baseline.confirm` 保留用户原始语言并由 `t-oracle` 锁定 `design_brief.ui_locale`。
- **验收标准**：同工作树重试 `agy_exec` 时命令带 `--resume <prev_conv_id>`，模拟 `--resume` 失败时自动回退无 `--resume` 新会话成功；`fresh_workspace=true` 时不带 `--resume`；技能文档预算 `<= 22,000 B` 且包含并行混合调度、TCC 安全路径与 `ui_locale` 保真指引。
- **来源**：2026-12-09 用户要求第 3 条（并行推进原生 GPT 与 `agy` 子代理节省墙钟时间）及 A/B #9 Hydrogen 重试缓存损失归因；状态 `approved / complete`（候选 `f5d3ffe`）。
