# M22 多 Harness 深度适配、无分叉会话与防滞后唤醒（m22-multi-harness-wakeup-and-ergonomics 维度）

本维度覆盖 Milestone #2 / [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（`COCO-BETA-R83`～`R86`），在 `v0.2.0` 基线上补齐 `dsh` 与 `agy` 深度宿主适配、Codex `app-server` 无分叉会话、统一 `WakeupAdapter` 能力分级（`steer`/`queue`/`resume`）、控制面过期唤醒抑制与通知模式、二轮自然语言追改跨基线对齐及 `coco-ui-probe` 边界误报收敛。所有能力保持 100% 领域与技术栈无关。

## COCO-BETA-R83 `dsh` & `agy` 宿主深度适配与 Codex `app-server` 无分叉会话

- **要求**：
  1. **`dsh_headless` Worker/Leader 深度适配**：`adapters/cli_harnesses.py` 完整透传 `model`/`effort` 到 `_run_dsh_headless` 进度元数据（不向 `dsh 0.2.2-rc.5` 命令行传未知 flag，保持 `argv[:4] == [binary, "--profile", "headless", "--json"]` 且 `argv[-1] == prompt`）；按只读分析 vs 写任务传 `--permission-mode read-only|workspace-write --approval-policy never`、按需 `--add-dir`（共享 Git 目录与 UI `PreviewBridge`）；在 `_run_streamed` 实时写入 `spool/<attempt_id>/progress.json`（`adapter="dsh_headless"`、`conversation_id=sessionId`、`step_index`/`step_type`/`step_state`）；非零退出写入脱敏单行摘要（`<= 240` 字符）；支持同工作树 `task.retry` 通过 `--session-id <id>` 增量续聊并在失败时自动回退全新会话；`wave.acquire(caller_harness="dsh")` 输出 `dsh` 原生 `native_launch_hint`（`tool="subagent"`, `isolation.provider="spawn"`）。保持 `harness.probe` 仅调用 `--version` 与 `--help`/`exec --help` 且 `dsh 0.2.2-rc.5` 为 `verified`、`0.3.0` 为 `unverified_version`；`codex` 同时将 `0.174.*` 与 `0.175.*` 识别为 `verified`。
  2. **跨宿主会话发现与 CLI/MCP 统一自动解析**：在 `adapters/wakeup_harnesses.py` 提供 `discover_harness_session` 与 `resolve_wakeup_callback`，同时接入 `cli/main.py` 与 `mcp_facade.py`（`wave.start`/`wave.advance`）。支持 `agy`（`ANTIGRAVITY_CONVERSATION_ID` 优先，其次回环 `ANTIGRAVITY_LS_ADDRESS` Connect HTTP+JSON `ConversationService/ListConversations`/`GetConversation`，严禁回显 `ANTIGRAVITY_CSRF_TOKEN`）、`dsh`（`DSH_SESSION_ID` 优先，其次 `$DSH_HOME/sessions` 同 UID `O_NOFOLLOW` 最新会话）与 `codex`（`CODEX_THREAD_ID`/`CODEX_SESSION_ID` 及 `app-server-control.sock`/`CODEX_REMOTE`）。
  3. **无分叉 Codex `app-server --stdio` 适配器（`codex_app_server`）与流式进度**：注册一等适配器 `codex_app_server`（`HARNESS_FAMILY_ALIASES["codex_app_server"] = "codex"`），按 `docs/workflow/codex-harness-notes.md` 顺序经 `codex app-server --stdio` 执行 `initialize(clientInfo.name="vscode")` → `initialized` → `thread/start`（或重试 `thread/resume` 失败回退 `thread/start`，`ephemeral=False`，无 `forkedFromId`）→ 可选 `thread/name/set` → `turn/start`，流式更新 `progress.json` 并等待 `turn/completed`；同步为 `_run_codex_exec` 增加 `progress.json` 流式写入与同工作树续聊记录。`controller/core.py:_attempt_live_progress` 支持 `agy_exec`/`dsh_headless`/`codex_exec`/`codex_app_server`。
- **来源**：[Milestone #2](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Codex 宿主笔记](../../workflow/codex-harness-notes.md)。
- **验收**：伪造 `dsh` / `codex app-server` / `agy` 回环服务契约测试验证受管派发、实时 `live_progress`、重试续聊回退、无分叉 JSON-RPC 序列、CLI/MCP `"auto"` 会话发现且不破坏既有 `test_m2_r7`/`test_m8` 探活与参数契约。

## COCO-BETA-R84 统一 `WakeupAdapter` 能力分级（`steer`/`queue`/`resume`）与可控端点插队

- **要求**：
  1. 在 `adapters/wakeup_harnesses.py` 为 `codex`、`agy`、`dsh`（新增注册 `dsh` 适配器）统一支持 `delivery_mode` 枚举 `("auto", "steer", "queue", "resume")` 及安全代理/CA 环境变量透传（严禁透传 `COCO_TOKEN`、`ANTIGRAVITY_CSRF_TOKEN` 或 LLM API 密钥）。
  2. **Codex 三级能力分级**：配置本地可控 `remote`（`unix:///...` 或回环 `ws://127.0.0.1:<port>`）且 `delivery_mode in ("auto", "steer")` 时，经标准库 JSON-RPC 连接探测 `thread/turns/list`（回退 `thread/read`）寻找 `status == "inProgress"` 活跃回合；命中则调用 `turn/steer(threadId, expectedTurnId, input)` 并返回 `capability_tier="steer"` 与 `steered_turn_id`；若无活跃回合或返回 `activeTurnNotSteerable`，`steer` 模式快速失败（`NO_ACTIVE_TURN` / `TURN_NOT_STEERABLE`），`auto` 模式平滑降级到 `queue`（`codex queue --remote ... --resume`）。默认无 `remote` 的 Desktop 持锁会话保持 R74 `queue_first`（`capability_tier="queue"`），离线会话走 `resume`（`capability_tier="resume"`）并保留 R74 延迟恢复。
  3. **`agy` 与 `dsh` 双向异步唤醒**：`agy` 扩展允许 `delivery_mode`/`remote`/`model`/`reasoning_effort`，回环 `GetConversation` 返回 `RUN_STATE_RUNNING` 时按分级处理（`steer` 报 `TURN_NOT_STEERABLE`，`auto` 有界退避后 `--resume`）；守护进程持有的 `ANTIGRAVITY_CSRF_TOKEN` 严格绑定至守护进程自身配置的 `ANTIGRAVITY_LS_ADDRESS`，请求指向未配置或端口不匹配的 `callback.remote` 时必须剥离该令牌，杜绝跨项目回环探测泄露；`dsh` 支持可控回环端点或 `dsh --profile headless --json --session-id <id> --approval-policy never <msg>` 唤醒与分离监视。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Codex 宿主笔记](../../workflow/codex-harness-notes.md)。
- **验收**：本地 Unix Socket 与回环 WebSocket 伪造 `codex app-server` 实测验证活跃回合 `turn/steer` 成功、不可插队时 `steer` fail-closed 与 `auto` 降级 `queue`、默认 Desktop 持锁 `queue_first`、`dsh` 与 `agy` 唤醒及零凭据泄露。

## COCO-BETA-R85 过期唤醒抑制去重（`suppressed_stale`）与 `wave.start` `notify_on` 模式

- **要求**：
  1. `wave.start` 与 `wave.advance`（含 `command_contracts.py` 与 `mcp_facade.py`）将 `notify_on` 扩展为 `("wave_terminal", "any_terminal", "failed_only", "none")`，默认维持 `"wave_terminal"`。`"none"` 永不触发唤醒（有 `callback` 时记 `status="SKIPPED", reason="NOTIFY_NONE"`）；`"failed_only"` 仅在波次 `FAILED` 时触发，波次 `COMPLETED` 时记 `status="SKIPPED", reason="NOTIFY_FAILED_ONLY"`。
  2. **过期唤醒抑制与去重**：当 `wave.status` 在波次全部尝试（及 `auto_verify`）已终态后被读取时标记 `consumed_at`（在途轮询不标记）。`Daemon._run_wave_job` 准备发唤醒前在事务内检查：① 已 `consumed_at`（`WAVE_STATUS_CONSUMED`）；② 已存在外部 `local_verification` 覆盖本波次任务/尝试（`VERIFICATION_CONSUMED`）；③ 已存在 `local_candidate` / `candidate.frozen_local` 覆盖本波次（`CANDIDATE_FROZEN`）；④ 同运行已有更新 `wave_job`（`SUPERSEDED_BY_NEWER_WAVE`）或波次任务已进入新尝试/计划修订（`TASK_SUPERSEDED`），或相同目标会话已投递等价终态负载（`DUPLICATE_TARGET_STATE`）。命中任一条件则跳过投递，持久化 `wakeup_receipt = {"delivered": False, "status": "SUPPRESSED_STALE", "suppressed_stale": True, "reason": ...}` 并写 `wave.wakeup_suppressed` 事件。`wave_job_view` 与 `_schedule_wave_job` 将 `SUPPRESSED_STALE`/`SKIPPED` 视为终态回执，重启不重发。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（A/B #12 5 次僵尸通知复盘）。
- **验收**：契约测试覆验 `notify_on="failed_only"`（成功不唤醒/失败唤醒）、`"none"` 静默、以及消费 `wave.status` / 外部 `verification.local` / `candidate.freeze_local` / 新 `wave.start` 触发 `SUPPRESSED_STALE` 且零僵尸投递、重启幂等。

## COCO-BETA-R86 二轮演进跨基线收敛、`coco-ui-probe` 边界误报修复与 Tier 3 核验清单

- **要求**：
  1. **二轮追改跨基线收敛**：`task.retry` 允许对 `DONE`（`deliver_to == "local"`）的 `test`/`develop` 任务同时使用 `reopen_completed_local=True` 与 `fresh_workspace=True` 重置旧工作区与基线锚点；`change.apply` 支持可选 `align_to_target_head: bool`（默认 `False`）自动重开滞后旧基线的本地 `test` 任务并登记已完整集成至 `target_head` 的首轮 `DONE` `develop` 任务；`local_verification.verification_covers_active_tasks` 识别其完整提交区间（基于 `worktree_base_commit` 或可迁移 `output_manifest_ref` 收据 `base_commit` 锚定可信起点，对无锚点输出默认拒绝；通过纯 `diff-tree` 原始字节树条目、精确非合并 hunk 与有界拓扑提交链溯源校验当前 `verif_base` 现存有效产出，不依赖忽略空白/回滚的 `git cherry`，不触发任何仓库合并驱动；严禁将仅 cherry-pick 末尾提交的部分集成、空白/`\r` 差异、零差异空提交或已 `revert` 回滚的产出误判为已集成）均已进入当前 `verif_base` 的未改首轮 `DONE` `develop` 任务；`oracle.bind` 支持可选 `allow_amended_tasks: bool`（默认 `False`）；`project.brief` 检出旧基线锚定 `DONE` `test` 任务时给出 `ALIGN_SHARED_BASELINE` 下一步命令，同时保留 `task.dispatch` 错基线 `DEPENDENCY_UNSATISFIED` 拦截（附加 `details.recovery_command`）。
  2. **`coco-ui-probe` 误报收敛**：在 `controller/ui_probe.py` `_COLLECT_METRICS_JS`（严格保持零反斜杠、`node --check` 通过、不直接调用无守卫 `doc.querySelector`）：① 为非 `[hidden]` 的标准 `sr-only` / 视觉隐藏 `<input type="file">`（及带大面积 `<label>` 的文件输入、`<a href="#...">` 跳转链接）豁免 `H3_SMALL_TARGET`、`smallTapCount` 与 `A1_SCROLL_BACK`，同时不豁免 `<button>`、`0x0` 或 M14 既有负例，且不影响 `H4_HIDDEN_ATTR_OVERRIDDEN`；② 检测可见顶层激活模态弹窗（`<dialog open>` / `aria-modal="true"` / 含交互控件的全屏 `role="dialog"|"alertdialog"`），激活时将 `H2_OCCLUDED_CTA`、`V1_CTA_BELOW_FOLD`、`A4_FOCAL_COUNT` 与 `A1_SCROLL_BACK` 作用域收敛至弹窗内部，消除背景按钮被模态遮挡误报（但保留弹窗内部遮挡检出与非对话遮罩 `div#blocking-overlay` 的硬拦截），并在 `visual_telemetry` 输出 `active_modal_detected`。
  3. **Tier 3 自举核验清单（仅文档）**：在 `docs/project/Local_Runtime.md` 补充 `v0.2.0`/`v0.3.0` 常驻 `deliveryd` 自用稳定后由人类切回 `AMindFlow/CoCo` Tier 3 门禁的只读预览与核验清单，**不改动远端分支保护**。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（A/B #12 二轮追改与探针复盘）。
- **验收**：真实 Git 仓二轮追改集成闭环验证 `reopen_completed_local+fresh_workspace`、`change.apply(align_to_target_head=True)`、`verification_covers_active_tasks` 与 `ALIGN_SHARED_BASELINE`；真实 WebKit `coco-ui-probe` 验证 `sr-only` 文件输入 0 告警、打开 `<dialog>` 背景按钮豁免且弹窗内被遮挡按钮与普通遮罩仍硬拦截 `H2_OCCLUDED_CTA`。

## 设计决定

- `codex_app_server` 与 `codex_exec` 并存且同属 `codex` 家族：保持既有 `codex_exec` 默认零破坏，同时提供无分叉桌面/iOS 可见的一等适配传输。
- `WakeupAdapter` 控制端点客户端仅使用 Python 标准库（`AF_UNIX` 与回环 RFC 6455 WebSocket），避免引入新第三方运行时依赖。
- 严格遵循 `test_m2_r7` 探活与 `test_m14` `ui_probe` 既有契约，不放松任何已验证硬门禁。
