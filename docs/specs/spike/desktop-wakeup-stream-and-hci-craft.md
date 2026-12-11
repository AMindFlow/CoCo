---
summary: 定义 CoCo M18（Beta 15，COCO-BETA-R64～R68）及 M19.1（Beta 16.1，COCO-BETA-R74）冻结规格：Codex Desktop 原位异步唤醒（含 queue-first 防竞态与 detach 延迟失败恢复）、agy_exec 实时 stream-json 进度可观测、NODE_PATH 透传与多视图 ui_probe、HCI 设计哲学与去重 Prompt、精细化多 Harness 档位适配。
read_when:
  - 设计、实现、复核或验收 M18（Beta 15）/ M19.1（Beta 16.1）Codex Desktop 原位唤醒、queue-first 唤醒路由、detach 后延迟失败恢复、agy_exec 流式进度、NODE_PATH 透传、ui_probe.views、HCI 哲学解耦、Oracle Prompt 去重或跨 Harness 档位适配
  - 核对 COCO-BETA-R64 至 COCO-BETA-R68 及 COCO-BETA-R74 契约、替代关系与防过拟合边界
---

# Desktop 原位唤醒、流式可观测与 HCI 工艺（desktop-wakeup-stream-and-hci-craft 维度）

本维度基于 2026-12-09 A/B #8（`ResourceHub`）人工体验复核与本地真机协议取证，定义 **M18 / Beta 15（`COCO-BETA-R64`～`R68`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**。

## COCO-BETA-R64 Codex Desktop 原位异步唤醒（`codex queue` 跨进程通道与三阶回退）

- **要求（`adapters/wakeup_harnesses.py`）**：
  1. `codex` 唤醒回调新增可选字段 `delivery_mode`（枚举 `"auto"` 默认 | `"resume"` | `"queue"`；其他值报 `INPUT_INVALID`）。
  2. `delivery_mode == "queue"` 直接调用 `["codex", "queue", *remote_args, "--thread", session_id, f"--message={message}", "--resume"]`（**严禁**向 `codex queue` 传 `-m`/`--model` 或 `model_reasoning_effort`，由目标线程继承自身模型）；退出 0 返回 `{"delivered": True, "status": "DELIVERED", "delivery_mode": "queue"}`。
  3. `delivery_mode == "auto"` 先执行 `codex exec resume`；若命中 `already has an active writer`（`ACTIVE_WRITER_CONFLICT`），最多短重试 1 次（`0.5s`，应对刚交出 turn 的释放竞态），若仍持锁（例如 Codex Desktop 嵌入式 `app-server` 持有线程锁）立即切换至 **`codex queue`** 原位入队，退出 0 返回 `{"delivered": True, "status": "DELIVERED", "fallback": "queue", "fallback_reason": "ACTIVE_WRITER_CONFLICT"}`；仅当 `codex queue` 自身失败时再兜底一次 `codex exec fork --skip-git-repo-check`（返回 `fallback: "fork"`）。
  4. `delivery_mode == "resume"` 保持纯 `exec resume` → 持锁回退 `fork`（不走 `queue`）。
  5. 全部失败回执延续零原始 stderr 回显，仅输出分类 `reason` 码（`ACTIVE_WRITER_CONFLICT` / `SESSION_BUSY` / `WAKEUP_EXIT_NONZERO` / `WAKEUP_EXEC_FAILED`）。
  6. **显式替代声明**：本条替代 M17.1 加固测试中默认 `auto` 遇持锁重试 5 次直跳 `fork` 的旧断言（改为短重试 1 次后先走 `queue`，仅 `queue` 失败才回退 `fork`）。
- **验收标准**：`delivery_mode="queue"` 不带 `-m`/effort 参数直调 `codex queue` 成功；`delivery_mode="auto"` 遇 `ACTIVE_WRITER_CONFLICT` 短重试 1 次后走 `codex queue` 原位返回 `fallback="queue"`，若 `codex queue` 不可用/非零退出则继续兜底 `codex exec fork`；`delivery_mode="resume"` 跳过 `queue`；真机模拟持锁 `codex app-server --stdio` 验证原位触发 `turn/started`。
- **来源**：2026-12-09 用户要求攻关 Codex Desktop 原位异步唤醒并确认 `codex queue` 路径；状态 `approved / complete`（候选 `7dc17d3`）。

## COCO-BETA-R65 `agy_exec` 实时 `stream-json` 进度可观测

- **要求（`adapters/cli_harnesses.py`、`controller/core.py`、`controller/resource_ops.py`）**：
  1. `_run_agy_exec` 将 `--output-format` 从 `json` 升级为 **`stream-json`**（显式替代 M17 单包 `json` 断言），保持 `--disable-slash-commands` 及全部标志位于 `-p <prompt>` 之前。
  2. `_parse_agy_json_event` 同时兼容 `stream-json` 包装事件 `{"event": "result", "result": {...}}` 与历史扁平 `{"status": ..., "response": ...}` 载荷。
  3. `_run_streamed` 支持逐行回调：`_run_agy_exec` 解析实时 `init` / `step_update` / `result` NDJSON 事件，原子写入 `result_path.parent / "progress.json"`（仅记录脱敏元数据 `adapter`, `conversation_id`, `step_index`, `step_type`, `step_state`, `updated_at`，严禁落原始 prompt/stderr/凭据）。
  4. `controller/core.py` `_attempt_view` 与 `controller/resource_ops.py` `_sanitize_attempt` 安全只读加载非符号链接普通文件 `progress.json`（`<= 16 KiB`），对外暴露 `live_progress`，使 `subagent.status`、`wave.status`、`project.brief` 与 `resources.overview`（`coco-console`）均可实时展示 `agy_exec` 会话 ID 与步骤进展。
- **验收标准**：`_run_agy_exec` 传递 `--output-format stream-json`，实时增量写入 `progress.json` 并在结束时正确解析包装 `result` 与扁平 `json`；符号链接或超限 `progress.json` 被安全忽略；`subagent.status` 与 `resources.overview` 暴露脱敏 `live_progress`。
- **来源**：2026-12-09 用户反馈 `agy` 子代理进度不可观测；状态 `approved / complete`（候选 `7dc17d3`）。

## COCO-BETA-R66 工作区 `NODE_PATH` 只读透传与 `ui_probe` 多视图截图门禁

- **要求（`controller/local_verification.py`、`controller/ui_probe.py`）**：
  1. **只读 `NODE_PATH` 透传**：`_workspace_node_modules_dir(workspace)` 验证项目工作区根下 `<workspace>/node_modules` 为真实非符号链接目录（无路径穿越）；在 `_run_in_directory` 中当 `runner == "node_test"` 或启用 `ui_probe.server` 时，将其只读合入子进程 `env["NODE_PATH"]`（并将非符号链接 `.bin` 追加到 `PATH` 末尾），保持 `HOME=str(scratch)` 写隔离与 `tree_mutated` 检查不变，在 `isolation["node_path_inherited"]` 记录布尔态。
  2. **声明式多视图 `ui_probe.views`**：
     - `_ui_probe_settings` 新增可选 `views` 数组（`1..8` 项，拒绝空数组、超限、重复 `name`、非法字段或非法路径并报 `INPUT_INVALID` + `field_path`）：每项含 `name`（`[a-zA-Z0-9_-]{1,32}`）、可选 `path`（以 `/` 开头、无 `..`/`\`/NUL，仅用于 `server` 模式）、可选 `hash`（以 `#` 开头，无空白/控制字符）、可选 `click_text`（非空字符串 `<= 80` 字符）与可选 `wait_ms`（`0..15000`）。
     - `coco-ui-probe` 新增 `--click-text <text>`（在页面加载后于受控探针内查找首个匹配精确可见文本的可交互控件并点击，等待 `wait_ms` 后采集 DOM/审计/截图）。
     - `_run_ui_probe` 遇 `views` 时依次探测各视图并把全部视图截图安全持久化入 `artifacts.screenshots`（每条含 `"view": <name>` 与 `"viewport": "<WxH>"`），汇总所有视图的 `audit_issues`、`ergonomics_warnings` 与视图结果数组 `views`；省略 `views` 时保持 100% 向后兼容。
- **验收标准**：隔离检出目录缺少 `node_modules` 时仍可通过只读 `NODE_PATH` 加载工作区依赖且 `HOME` 隔离不变、符号链接 `node_modules` 被拒绝；`ui_probe.views`（含 `click_text` 与 `hash`/`path`）持久化全部视图截图与问题汇总，非法配置准确报错。
- **来源**：2026-12-09 A/B #8 实测摩擦与优化方向 4/5；状态 `approved / complete`（候选 `7dc17d3`）。

## COCO-BETA-R67 解除 UI 隐性布局束缚、扩展 HCI 设计哲学与消除 Oracle 重复膨胀

- **要求（`controller/design_references.py`、`adapters/cli_harnesses.py`、`controller/ui_probe.py`）**：
  1. **通用 HCI 与浏览体验设计哲学（`controller/design_references.py`）**：新增 `HCI_DESIGN_PHILOSOPHIES`（画布优先与低频动作进弹窗/抽屉的渐进呈现、认知负荷与 Hick 定律、操作邻近与 Fitts 定律、格式塔分组与留白节奏、再认优于回忆与即时反馈），并在 `render_design_catalogue_summary` 引导 Agent 主动汲取经典 HCI 原则与成熟设计体系以提升浏览与操作体验；强化 `data_table` / `dashboard_grid` 的画布优先描述。
  2. **按布局原型解绑工作台偏置与去重 Oracle（`adapters/cli_harnesses.py`）**：
     - 仅当 `design_brief.layout_archetype == "workbench"`（或未提供 `design_brief` 兼容路径）时注入工作台式 `balanced stretch-aligned rows/columns` / `single focal primary CTA ... at the natural end of the input path` 提示；对 `data_table` / `dashboard_grid` / `master_detail` / `canvas_inspector` 注入画布优先 + 按钮触发弹窗/抽屉承载低频表单的指引，并在 `t-oracle` 契约明确 `[B-UI]` 锚点须兼容两步弹窗触发流程。
     - **保留 `"Reviewed Oracle:\n"` 标题与位置（兼容 M11–M15 顺序断言）**：当结构化 Oracle 字段已在上方渲染且 `oracle_text` 含 ```` ```coco-workpacks ... ``` ```` 围栏块时，剥离该冗余 JSON 块并保留围栏外补充说明（无额外正文时置单行紧凑引用说明），消除重复上下文膨胀；未渲染结构化字段时原样透传。
     - 精炼 `coco-ui-mock-preview` 提示为快速冒烟核验，避免浪费回合编写复杂 mock 夹具。
  3. **优化 `A4_FOCAL_COUNT`（`controller/ui_probe.py`）**：在纯只读浏览/仪表盘页面（`visibleFormControls.length < 2` 且无可见 `submit` 按钮）上，允许 `focalCount == 0` 不触发误报；保留表单页 `focalCount == 0` 与任意页 `focalCount > 3` 告警。
- **验收标准**：`data_table` UI Prompt 不含工作台式常驻 CTA 偏置、包含画布优先与弹窗/抽屉及 HCI 哲学指引，且不重复嵌入原始 `coco-workpacks` JSON 但保留 `Reviewed Oracle:` 顺序；`workbench` 保持向后兼容；纯只读仪表盘页面不触发 `A4_FOCAL_COUNT` 误报。
- **来源**：2026-12-09 用户指出 4 处摩擦及 1.4 扩展 HCI 设计哲学；状态 `approved / complete`（候选 `7dc17d3`）。

## COCO-BETA-R68 精细化多 Harness 推理档位适配与技能手册对齐

- **要求（`controller/resources.py`、`adapters/cli_harnesses.py`、`controller/architect.py`、`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`）**：
  1. `coco-workpacks` 与 `t-oracle` 提示词正式支持 `low | medium | high | xhigh | ultra | max` 六档 effort，明确推荐重交互前端 UI/工艺与复杂核心任务使用 `xhigh` 或 `ultra`。
  2. **跨 Harness 档位与模型后缀精细适配（`controller/resources.py`、`adapters/cli_harnesses.py`）**：
     - `resources.py` 约束匹配与多层交集支持跨 Harness 档位等价适配：`agy`/`agy_exec` 侧 `ultra` ↔ `xhigh`（当池中存在 `xhigh` 且无 `ultra` 时匹配 `xhigh`，精确匹配始终优先）；`codex`/`codex_exec` 侧 `max` ↔ `ultra`。当池中并存 `gemini-4-hydrogen-high` 与 `gemini-4-hydrogen-xhigh` 时，约束 `model: "hydrogen"` + `effort: "xhigh"`（或 `ultra`）精确命中 `gemini-4-hydrogen-xhigh`。
     - `_run_agy_exec` 发现模型名带显式 effort 后缀（如 `gemini-4-hydrogen-high`）且与归一化后的目标 `--effort`（如 `xhigh`）冲突时，自动将 `--model` 规范化为基础模型名（`gemini-4-hydrogen`）并透传目标 `--effort`，避免陈旧后缀静默降档；`_run_codex_exec` 将 `max` 归一化为 `ultra`。
  3. **技能手册与 README 对齐**：紧凑更新 `skills/SKILL.md`、`skills/roles/leader.md` 与 `README.md`，覆盖 Desktop `codex queue` 原位唤醒、`stream-json` `live_progress`、`NODE_PATH` 自动继承、`ui_probe.views` 与 `xhigh` 多 Harness 档位适配，保持 `skills/SKILL.md` + `skills/roles/leader.md` 合计 `<= 22,000` 字节且零 Demo 过拟合词。
- **验收标准**：`hydrogen` + `ultra`/`xhigh` 在混合池中精确选中 `gemini-4-hydrogen-xhigh`；`_run_agy_exec` 对 `gemini-4-hydrogen-high` + `effort="xhigh"` 输出 `--model gemini-4-hydrogen --effort xhigh`；技能手册预算与防过拟合检查全通。
- **来源**：2026-12-09 用户要求细化 1.3 跨 Harness 档位适配并执行 5 项优化；状态 `approved / complete`（候选 `7dc17d3`）。

## COCO-BETA-R74 Codex Desktop `queue-first` 唤醒、同步超时与 detach 延迟失败恢复

- **要求（`adapters/wakeup_harnesses.py`、`controller/daemon.py`）**：
  1. **同步队列超时与 detach 阈值解耦（`adapters/wakeup_harnesses.py`）**：
     - `_SessionWakeup._run` 将 `detach=False` 的同步等待超时（`wait_timeout`，用于 `codex queue --resume`，默认 `15.0s`）与 `detach=True` 的启动观察窗口（默认 `2.5s`）分离，杜绝 `codex queue` 耗时超过 `2.5s` 被误杀为 `WAKEUP_EXEC_FAILED`。
  2. **Desktop / 持锁会话 `queue-first` 路由（`adapters/wakeup_harnesses.py`）**：
     - 提供只读安全锁探针 `_has_active_writer_lock(session_id)`：按 `CODEX_HOME`（默认 `~/.codex`）安全解析 `<codex_home>/thread-writer-locks/<session_id>.lock`（拒绝 NUL、路径穿越、目录或锁文件符号链接、非当前 UID 归属），以 `os.O_RDONLY | os.O_NOFOLLOW` 打开并用非阻塞 `fcntl.flock(fd, LOCK_SH | LOCK_NB)` 探测；仅当命中 `BlockingIOError`（存在活跃独占写锁）时返回 `True`（不支持 `fcntl` 或文件不存在时安全返回 `False`）。
     - 在 `delivery_mode == "auto"` 下，当 `callback` 含已解析的 `remote` 控制端 **或** `_has_active_writer_lock(session_id)` 为 `True` 时，**优先执行同步非 detach 的 `codex queue`**（`--resume`，严禁传 `-m`/effort）：
       - 退出 0 时直接返回 `{"delivered": True, "status": "DELIVERED", "delivery_mode": "queue", "strategy": "queue_first"}`（彻底消除 `exec resume` `2.5s` detach 竞态丢消息）。
       - 仅当优先 `codex queue` 自身失败（非零或超时）时，回退 `codex exec resume`（含 1 次短重试与 post-detach 监控）；若 `exec resume` 命中 `ACTIVE_WRITER_CONFLICT`（无论在 `2.5s` 内或 detach 之后），直接兜底 `codex exec fork --skip-git-repo-check`（不带 `--remote`，不重复调已失败的 `codex queue`），返回 `fallback: "fork", fallback_reason: "ACTIVE_WRITER_CONFLICT"`。
     - 当 `delivery_mode == "auto"` 且既无 `remote` 又无活跃写锁时（纯无头 CLI `codex exec`），保持先走 `codex exec resume` → `ACTIVE_WRITER_CONFLICT` 时回退 `codex queue`（同步非 detach）→ `queue` 失败再兜底 `codex exec fork`。
     - `delivery_mode == "queue"`（直调同步 `codex queue`）与 `delivery_mode == "resume"`（跳过 `codex queue`，仅 `exec resume` → `exec fork`）语义保持不变。
  3. **detach 后持续监控、延迟失败上报与延迟持锁自动补发（`adapters/wakeup_harnesses.py`、`controller/daemon.py`）**：
     - `dispatch_wakeup(callback, message, *, payload, on_update=None)` 支持可选仅关键字回调 `on_update(receipt: dict)`（未传时 100% 向后兼容）。
     - 当 `detach=True` 的子进程在初始观察窗口（`2.5s`）超时后进入后台，**不得在父进程退出 `ExitStack` 时关闭并丢弃其 `stdout`/`stderr` 临时文件**；必须将 `proc` 及输出临时文件所有权移交后台监控线程（`finally` 中确保关闭零泄漏）。
     - 监控线程等待 `proc.wait()` 结束后：若 `returncode == 0` 静默收尾；若 `returncode != 0`，按 `_WAKEUP_OUTPUT_READ_CAP`（65536 字节）读取输出并分类 `reason = _failure_reason(combined)`（**严禁透出任何原始 stderr 或凭据**）：
       - 若为 `codex` 的 `exec resume` 延迟命中 `ACTIVE_WRITER_CONFLICT`：自动执行后续恢复链路（`auto` 且未先试过 `queue` 时先试 `codex queue --resume`，成功则上报 `{"harness": "codex", "delivered": True, "status": "DELIVERED", "delivery_mode": "queue", "fallback": "queue", "fallback_reason": "ACTIVE_WRITER_CONFLICT", "late_recovery": True}`；`queue` 已失败或 `resume` 模式则兜底 `codex exec fork --skip-git-repo-check` 并上报 `fallback: "fork", late_recovery: True`，禁止无限递归）。
       - 若为其他延迟失败（如 `WAKEUP_EXIT_NONZERO` / `SESSION_BUSY`）或延迟恢复仍失败：通过 `on_update` 上报 `{"harness": <name>, "delivered": False, "status": "FAILED", "detached": True, "pid": proc.pid, "exit_code": proc.returncode, "reason": <reason>, "late_failure": True}`（不含 `error_excerpt` 或原始日志）。
     - `controller/daemon.py` 在 `_run_wave_job` 调用 `dispatch_wakeup` 时传入线程安全的 `on_update`（通过事件循环 `call_soon_threadsafe` 持久化更新 `wave_job.wakeup_receipt` 并触发 `_notify_events()`；仅当已持久化的 `wakeup_receipt` 仍对应同一 `detached` 进程 `pid` 且守护进程未停止时更新，避免覆盖新状态）。
  4. **显式替代声明**：本条替代 `COCO-BETA-R64` 第 3 条及 M17/M18 测试中“当 `delivery_mode == 'auto'` 且携带 `remote` 控制端时仍先试 2 次 `exec resume` 再回退 `queue`”的旧顺序（改为有 `remote` 或活跃写锁时直接 `queue-first`，无 `remote` 且无持锁时继续先 `exec resume` 再按三阶回退）。
- **验收标准**：
  - `delivery_mode="auto"` 携带 `remote`（`unix://` 或 `ws://`）或目标线程存在真实 `flock` 独占锁时，首次即同步调用 `codex queue --resume` 且返回 `strategy="queue_first", delivery_mode="queue"`；当优先 `queue` 失败时回退 `exec resume` → `exec fork` 且不重复调 `queue`。
  - 同步 `codex queue`（`detach=False`）耗时超过 `2.5s`（如 `2.9s`）不被误杀，正常返回 `DELIVERED`。
  - `exec resume` 在 `2.5s` detach 后（如 `2.9s`）因 `already has an active writer` 失败时，后台监控线程自动补发 `codex queue`（`auto`）或 `codex exec fork`（`resume`）并通过 `on_update` / `daemon` 更新 `wave_job.wakeup_receipt`（含 `late_recovery: True`）；普通延迟非零退出更新为 `status="FAILED", late_failure: True` 且零原始 stderr 泄露。
  - 符号链接或异属主的锁文件被安全忽略，不会误判持锁。
- **来源**：2026-12-09 A/B #10（`TriageDesk`）实机复盘（`07:25:07.352Z` 请求、`07:25:10.305Z` 返回 `active writer`，跨过 `2.5s` detach 线丢唤醒）与用户授权；状态 `approved / complete`（候选 `a70ce45`）。
