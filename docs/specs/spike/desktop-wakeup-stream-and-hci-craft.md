---
summary: 定义 CoCo M18（Beta 15，COCO-BETA-R64～R68）冻结规格：Codex Desktop 原位异步唤醒、agy_exec 实时 stream-json 进度可观测、NODE_PATH 透传与多视图 ui_probe、HCI 设计哲学与去重 Prompt、精细化多 Harness 档位适配。
read_when:
  - 设计、实现、复核或验收 M18（Beta 15）Codex Desktop 原位唤醒、agy_exec 流式进度、NODE_PATH 透传、ui_probe.views、HCI 哲学解耦、Oracle Prompt 去重或跨 Harness 档位适配
  - 核对 COCO-BETA-R64 至 COCO-BETA-R68 契约、替代关系与防过拟合边界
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
