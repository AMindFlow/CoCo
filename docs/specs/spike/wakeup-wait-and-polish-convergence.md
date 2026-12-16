# 活跃会话唤醒防碰撞、波次/验证精确等待与视觉打磨收敛（wakeup-wait-and-polish-convergence 维度）

本维度覆盖 `v0.3.0` 跨宿主实测收口增强（`COCO-BETA-R93`～`R96`，关联 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)），解决交互式宿主会话回调碰撞、`project.wait` 默认游标回放与 `auto_verify` 假空闲、Codex `remote="auto"` 无控制端点回退及独立视觉复核次要建议循环问题。所有条款保持 100% 领域与技术栈无关。

## COCO-BETA-R93 `agy`/`dsh` 活跃会话唤醒防碰撞与在线 `project.wait` 去重抑制

- **要求**：
  1. **`agy` 状态完整性、模型保真与会话级唤醒互斥（`adapters/wakeup_harnesses.py`）**：
     - `inspect_agy_conversation_state` 同时识别 `"RUN_STATE_RUNNING"`、`"RUN_STATE_CANCELLING"` 与 `"RUN_STATE_IDLE"`；当状态为 `"RUN_STATE_RUNNING"` 或 `"RUN_STATE_CANCELLING"` 时均按运行繁忙态处理（`delivery_mode == "steer"` 返回 `reason="TURN_NOT_STEERABLE"`，`delivery_mode in {"auto", "queue"}` 执行有界退避重查，仍未进入 `"RUN_STATE_IDLE"` 时返回 `reason="SESSION_BUSY"` 且不拉起子进程）。
     - `discover_harness_session("agy")` 在环境变量包含合法 `ANTIGRAVITY_MODEL`（匹配 `_MODEL_ID` 且不命中密钥过滤）时返回 `"model"` 字段；`resolve_wakeup_callback` 在解析 `agy` 自动会话且调用方未显式传入 `"model"` 时自动补齐发现到的 `"model"`（环境变量未设置 `ANTIGRAVITY_MODEL` 时保持原有返回键集合不变），防止 `--resume` 回退到宿主默认模型。
     - 对 `agy` 与 `dsh` 的 `resume` 唤醒执行基于会话标识的非阻塞互斥锁保护：当同一宿主与同一 `conversation_id`/`session_id` 已有在途唤醒进程持有锁时，新唤醒请求立即返回 `{"delivered": False, "status": "FAILED", "reason": "SESSION_BUSY", "capability_tier": "resume"}`，严禁并发派生第二个 `--resume`/`--session-id` 进程争抢同一会话。
  2. **在线 `project.wait` 波次等待消费抑制（`controller/daemon.py`）**：
     - `Daemon` 跟踪当前处于活跃阻塞中的 `project.wait(..., wait_for="wave_terminal")` 订阅（按 `scope_id` 及可选 `wave_job_id` 匹配），并在 `project.wait(..., wait_for="wave_terminal")` 读取到当前 `run_id` 已达终态（`COMPLETED`/`FAILED`/`CANCELLED`）的目标 `wave_job` 时标记 `consumed_at` 与 `consumed_by="project.wait"`。
     - `Daemon._stale_wave_wakeup` 在发现目标 `wave_job` 存在活跃在线 `project.wait(wait_for="wave_terminal")` 等待端或 `consumed_by == "project.wait"` 时返回 `"PROJECT_WAIT_CONSUMED"`（既有 `wave.status` 消费继续返回 `"WAVE_STATUS_CONSUMED"`），写入 `SUPPRESSED_STALE` 回执与 `wave.wakeup_suppressed` 事件并立即唤醒在线 `project.wait`，消除交互式 TUI 一边等待 `project.wait` 一边被后台派生竞争性 `--resume` 子进程的双写冲突。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（`v0.3.0` 跨宿主实测复盘）。
- **验收**：契约测试验证 `RUN_STATE_CANCELLING` 退避与 `SESSION_BUSY`、`ANTIGRAVITY_MODEL` 自动补齐（未设置时零破坏既有 `test_r83`）、并发同会话唤醒互斥锁拦截，以及在线 `project.wait(wait_for="wave_terminal")` 自动触发 `SUPPRESSED_STALE`（`reason="PROJECT_WAIT_CONSUMED"`）且零外部 CLI 唤醒子进程拉起。

## COCO-BETA-R94 `project.wait` 波次游标锚定、`wave_job_id` 绑定与 `verification_terminal`

- **要求**：
  1. **`wave.start` / `wave.status` 波次起点游标透出（`controller/core.py`、`controller/command_contracts.py`）**：
     - `Core.wave_start` 在创建 `wave_job` 时记录当前事件流最新序号 `start_cursor: int`（无事件时为 `0`），并纳入 `_WAVE_JOB_KEYS` 与 `wave_job_view`（`wave.start` 和 `wave.status` 统一返回 `start_cursor`）。
  2. **`project.wait` 精确波次等待与防假空闲/防历史回放（`controller/intent.py`、`controller/daemon.py`、`controller/command_contracts.py`、`mcp_facade.py`）**：
     - `project.wait`（及 `mcp_facade.delivery_project_wait`）新增可选字符串参数 `wave_job_id` 与 `verification_id`，并将 `wait_for` 允许值扩展为 `("any", "task_terminal", "wave_terminal", "verification_terminal")`（`COMMAND_CONTRACTS["project.wait"]["fields"]["wait_for"]["enum"]` 同步声明；`verification_terminal` 与 `ack_consumed=True` 组合同 `task_terminal`/`wave_terminal` 一并以 `INPUT_INVALID` 拒绝；`wave_job_id` 与 `verification_id` 不可同时传入，否则报 `INPUT_INVALID`）。
     - 当传入 `wave_job_id` 时：校验该 `wave_job` 存在于当前 `scope_id`（不存在报 `NOT_FOUND`）；若未显式传 `wait_for`，默认按 `"wave_terminal"` 处理（显式传非 `"wave_terminal"` 与 `wave_job_id` 组合报 `INPUT_INVALID`）。
     - 当 `wait_for == "wave_terminal"` 时：
       - **防假空闲**：只要目标 `wave_job`（传 `wave_job_id` 时为该作业，未传时为当前 `run_id` 下任一 `wave_job`）仍处于 `status == "RUNNING"`（包括尚未完成 `dispatched` 的启动窗口，以及全部任务尝试已成功但正在执行 `auto_verify` 本地组合验证的窗口），`idle` 必须保持 `False`（除非命中本波次 `URGENT_INTERVENTION_EVENTS` 需要立即介入），直至波次进入终态且无开放非辅助尝试；当 `Daemon._run_wave_job` 更新终态 `status` 时立即通知 `_event_cond` 唤醒等待端。
       - **防历史游标回放**：当调用方未显式传入 `after_cursor` 且未传入 `session_id` 时，若指定了 `wave_job_id` 则默认取该 `wave_job` 的 `start_cursor`；若未指定 `wave_job_id` 但当前 `run_id` 存在 `status == "RUNNING"` 的 `wave_job`，则默认取活跃 `wave_job` 中最小的 `start_cursor`（均无时维持 `0`）。显式传入 `after_cursor`（含显式 `after_cursor=0`）时严格尊重调用方游标，保持 100% 向后兼容。
     - 当 `wait_for == "verification_terminal"`（或传入 `verification_id` 且 `wait_for` 缺省自动设为 `"verification_terminal"`；显式传非 `"verification_terminal"` 与 `verification_id` 组合报 `INPUT_INVALID`）时：
       - `Core.execute` 在持久化 `"verification.local"` 事件时将 `verification_id` 与 `status` 写入事件 `data`；`Daemon.run_policy_command` 跟踪各 `scope_id` 在飞的 `verification.local` 执行计数并在结束时唤醒 `_event_cond`。
       - `project_wait` 在 `wait_for == "verification_terminal"` 下过滤 `"verification.local"`（及远端 `"verification.completed"`/`"verification.failed"`）事件（指定 `verification_id` 时仅匹配对应 `verification_id`；若指定的 `verification_id` 已落盘存在于 `local_verification` 表中，即使事件在 `after_cursor` 之前也直接视为 `idle=True` 返回无需死等），且当 `scope_id` 存在在飞 `verification.local` 或 `auto_verify=True` 的 `RUNNING` `wave_job` 时保持 `idle=False`。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（`v0.3.0` 跨宿主实测复盘）。
- **验收**：真实 `LocalDelivery` 并发测试验证：① Wave 1 含失败/阻塞历史事件后，Wave 2 调用无 `after_cursor` 的 `project.wait(wait_for="wave_terminal")` 不秒退回放历史事件；② `wave.start(auto_verify=True)` 在任务尝试刚完成但 `verification.local` 仍在执行期间 `project.wait(wait_for="wave_terminal")` 不提前返回 `idle=True`；③ `project.wait(wait_for="verification_terminal")` 与 `verification_id` 精确阻塞并在验证落盘瞬间返回。

## COCO-BETA-R95 Codex `remote="auto"` 无本地控制端点时平滑回退 `codex queue` / `resume`

- **要求**：
  1. 在 `adapters/wakeup_harnesses.py:resolve_wakeup_callback` 中：当 `harness == "codex"` 且 `callback.get("remote") == "auto"` 时，若 `discover_harness_session("codex", ...)` 未发现可用本地控制端点（如标准 `Codex Desktop` 环境无 `CODEX_REMOTE` 且无监听态 `app-server-control.sock`）：
     - 若 `callback.get("delivery_mode", "auto") != "steer"`：不再抛 `INPUT_INVALID`（`No local control endpoint is available for this wakeup harness`），而是从解析结果中移除 `"remote"` 键并保留有效 `"session_id"`，使后续 `dispatch_wakeup` 自动走二级持锁 `codex queue` 原位排队唤醒或三级离线 `codex exec resume`；
     - 若 `callback.get("delivery_mode") == "steer"`（显式要求控制端点插队）或 `harness != "codex"` 显式传入 `remote="auto"` 但无端点：继续以 `INPUT_INVALID`（`field_path="/callback/remote"`）fail-closed 拒绝。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（`Codex Desktop` 实测复盘）。
- **验收**：契约测试验证在无 `CODEX_REMOTE` 且无 `app-server-control.sock` 的持锁 Desktop 会话下，`cli/main.py` 与 `mcp_facade.py` 传入 `{"harness": "codex", "session_id": "auto", "remote": "auto", "delivery_mode": "auto"}`（及省略 `delivery_mode`）均一次解析成功并触发 `codex queue` 原位唤醒；而 `delivery_mode="steer"` 仍被 `INPUT_INVALID` 拒绝。

## COCO-BETA-R96 独立视觉复核阻塞/建议分级校准、扩展代理环境白名单与技能分层指引

- **要求**：
  1. **`review.evaluate_visual` 严重度分级提示词与跨树打磨收敛上下文（`controller/visual_review.py`）**：
     - 保持 `COCO-BETA-R89` 双轴 JSON Schema（`verdict`、`ergonomics_passed`、`aesthetics_passed`、`summary`、`findings`）、严格只读隔离（严禁注入任何 Develop 对话/摘要、代码 diff、源码或测试代码）及 `candidate.freeze_local` 要求 `verdict == "PASS"` 硬门禁不变。
     - 在 `_prompt` 指令中显式校准阻塞门槛：规定 `verdict="NEEDS_POLISH"`（并将对应未过轴设为 `false`）仅用于**实质性阻塞缺陷**（主流程控件被首屏裁切/遮挡或需反向回滚、响应式溢出或零尺寸交互热区、视觉层级混乱、对比度不可读、原始模板/内部调试信息泄露或 `ui_locale` 语言失配）；当人体工学与视觉审美主干均清晰达标、仅剩次要微调或可选风格偏好建议时，必须返回 `verdict="PASS"`、`ergonomics_passed=true`、`aesthetics_passed=true`，并将非阻塞优化建议写入 `findings` 列表。
     - 当 `store` 支持 `find` 且当前 `run_id` 在**早于当前 `verification_id` 的不同 `combined_tree`** 上已存在持久化的 `visual_review` 记录时，在 `_prompt` 的 `context` 中注入只读收敛摘要 `"polish_history": {"round": <当前第几轮视觉复核>, "prior_verdict": <上轮verdict>, "prior_findings": <上轮脱敏findings列表>}`（首轮无历史记录时不注入该键，且对不含 `find` 方法的只读桩对象安全跳过），帮助审阅模型聚焦核验上轮实质问题是否已收敛，防止每轮无记忆发散出新的次要偏好导致三轮以上重构建循环。
  2. **扩展代理环境变量透传与技能指引（`adapters/cli_harnesses.py`、`adapters/wakeup_harnesses.py`、`skills/`）**：
     - 将 `"NODE_USE_ENV_PROXY"`、`"GRPC_PROXY"`、`"grpc_proxy"` 纳入 `adapters/cli_harnesses.py:_PROXY_ENV_KEYS`（自动同步至 `_SAFE_ENV_KEYS` 与 `controller.daemon.RUNNER_ENV_ALLOWLIST`）及 `adapters/wakeup_harnesses.py:_WAKEUP_ENV_KEYS`；`_run_probe_cmd` 继续自动剥离全部 `_PROXY_ENV_KEYS` 保持探活纯离线，且所有 `*_API_KEY`、`*_TOKEN`、`*_SECRET` 继续严格阻断。
     - 在 `skills/SKILL.md` 与 `skills/roles/leader.md`（严守两文件 UTF-8 字节总和 `<= 22,000` 字节及零特定案例过拟合门禁）中补充两项通用低摩擦规范：① 交互式 `agy`/`dsh` TUI 会话优先使用 `wave.start(..., notify_on="none")` 配合单条 `project.wait(wait_for="wave_terminal", wave_job_id=...)` 原位等待，避免外部 `--resume` 子进程争抢活跃会话；② 测试拆解时将离线确定性自测与依赖外部已部署 URL 的线上冒烟探针分目录存放，避免托管 `verification.local` 先后死锁。
- **来源**：[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)、[Issue #4](https://github.com/AMindFlow/CoCo/issues/4)、[Issue #5](https://github.com/AMindFlow/CoCo/issues/5)。
- **验收**：契约测试验证 `_prompt` 包含阻塞 vs 非阻塞建议分级准则、二轮跨树 `polish_history` 注入（首轮及 `_StubStore` 不注入且零源码/对话泄露）、`PASS` 带非空 `findings` 正常通过 `candidate.freeze_local`、`NODE_USE_ENV_PROXY`/`GRPC_PROXY` 透传且密钥零泄露，以及 `skills` 字节预算与 `managit check --root .` 零错误通过。

## 设计决定

- 坚守 `candidate.freeze_local` 要求 `visual_review.verdict == "PASS"` 硬不变量，不引入绕过 `NEEDS_POLISH` 强行冻结的后门；通过审阅准则显式区分阻塞缺陷与 `PASS + findings` 非阻塞建议，辅以跨树只读 `polish_history` 消除无记忆次要偏好死循环。
- 在线 `project.wait` 抑制回调记为 `SUPPRESSED_STALE`（`reason="PROJECT_WAIT_CONSUMED"`），与 `COCO-BETA-R85` 的 `WAVE_STATUS_CONSUMED` 共享同一幂等终态状态机，守护进程重启后绝不补发僵尸唤醒。
