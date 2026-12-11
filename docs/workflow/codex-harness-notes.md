---
summary: 记录 Codex CLI / Desktop 无分叉可见会话创建方案、回合中 turn/steer 插队协议边界及 CoCo 防滞后唤醒设计笔记，供多 Harness（dsh/agy/codex）适配复用。
read_when:
  - 以无头方式启动需要在 Codex Desktop 或 iOS 端直接可见且不带分叉标记的 Codex 会话
  - 设计或演进 CoCo 跨进程异步唤醒、过期通知抑制与回合中插队（turn/steer）能力
  - 开展 M22 dsh 与 agy 宿主深度适配时对照 Codex 协议边界与能力分级
---

# Codex 宿主会话可见性与唤醒插队笔记

> 基于本机 `codex-cli 0.175.0` 与 macOS Codex Desktop 实机协议验证整理（2026-12-10），供后续 A/B 实验与 M22 `dsh` / `agy` 多 Harness 适配复用。

## 1. 无分叉创建 Desktop / iOS 可见无头会话

### 1.1 分叉标记的根因

- `codex exec` 创建的线程在 `~/.codex/state_5.sqlite` 中写入 `source = "exec"`，Codex Desktop 与 iOS 客户端默认隐藏 `source = "exec"` 会话。
- 此前事后调用 `codex app-server --stdio` 的 `thread/fork`（以 `clientInfo.name = "vscode"` 身份）虽可将线程复制为 `source = "vscode"` 从而在端上显示，但会在 rollout 首行写入 `forked_from_id` 指向原 `exec` 线程，UI 因此渲染为“分叉会话”。
- `codex exec --thread-source <value>` 仅写入分析分类列 `thread_source`，**不会改变** Desktop 可见性判断所依赖的 `source` 列。

### 1.2 实测可用的无分叉方案（推荐）

直接通过 `codex app-server --stdio` 启动原生 `vscode` 线程并执行首回合，无需先跑 `codex exec` 再 `thread/fork`：

1. `initialize`：`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{"name":"vscode","version":"1.0.0"}}}`
2. `initialized`：`{"jsonrpc":"2.0","method":"initialized","params":{}}`
3. `thread/start`：`{"jsonrpc":"2.0","id":2,"method":"thread/start","params":{"cwd":"<abs-dir>","model":"gpt-6.2-sol","approvalPolicy":"never","sandbox":"danger-full-access","ephemeral":false,"persistExtendedHistory":true}}`
4. `thread/name/set`（可选）：为 Desktop / iOS 列表设置易读标题。
5. `turn/start`：`{"jsonrpc":"2.0","id":4,"method":"turn/start","params":{"threadId":"<tid>","effort":"high","input":[{"type":"text","text":"<prompt>"}]}}`，等待 `turn/completed` 通知后退出进程。

**实机验证结果**：按上述顺序物化后的线程在 `~/.codex/state_5.sqlite` 中记录为 `source = "vscode"`、`originator = "vscode"`，rollout 首行 `forked_from_id = None`（Desktop 与 iOS 从首回合起实时可见且无分叉标记）。

## 2. 回合中“插队”（Mid-turn Steering）协议边界

### 2.1 `app-server` 协议能力与桌面端进程隔离

- **协议原生支持插队**：`codex app-server` v2 协议已提供 `turn/steer`（必填 `threadId`、`expectedTurnId`、`input`，仅当 `expectedTurnId` 匹配当前活跃回合时成功注入）与 `turn/interrupt`（`threadId`、`turnId`）。
- **默认 Codex Desktop 无法被外部进程直接 `turn/steer`**：实机核查 Desktop 拉起的嵌入式 `codex app-server` 进程（`lsof -nP`），其仅通过私有匿名 `stdio` socketpair 与桌面端通信，未对外监听 Unix Socket 或回环 WebSocket；独立运行的 `codex app-server daemon` 不共享 Desktop 进程内活跃回合状态。
- **跨进程默认通道的语义限制**：在未显式暴露 `--listen ws://127.0.0.1:<port>` 或 `unix://<path>` 的默认 Codex Desktop 下，外部进程唯一可用通道是 `~/.codex/queue_1.sqlite`（`codex queue`），其结构为 `UserInput` 队尾排队（`ThreadQueueAddParams` 无插队/中断标志），必须等当前回合自然结束后才逐条出队。

### 2.2 A/B #12 暴露的浪费模式与 CoCo 侧对策

A/B #12 中 CoCo 组在 `wave.start` 挂了 `codex` 回调却留在当前回合继续同步推进，导致 5 条已过时的波次通知积压在 `queue_1.sqlite`，在回合结束后连续触发 5 个多余回合（额外消耗 `1.12M` raw / `115.3K` weighted tokens）。下一阶段（M22）建议按三层收口：

1. **统一 `WakeupAdapter` 能力分级（`steer` / `queue` / `resume`）**：
   - 连接到可访问控制端点的 `codex app-server --listen ...`（以及后续 `dsh` / `agy` 支持回合中注入的宿主通道）时，先查活跃 `turnId`，活跃则发 `turn/steer` 插队，空闲则 `turn/start` / `queue --resume`。
   - 对默认 `stdio` 版 Codex Desktop 仍走 `codex queue --resume`，不试图绕过进程边界或篡改宿主私有状态。
2. **CoCo 侧过期唤醒抑制与去重**：波次结束准备发唤醒前，若 Leader 已通过 `wave.status`、`verification.local`、`candidate.freeze_local` 消费该波次结果，或同一任务已启动更新波次，则跳过发送过期通知（记为 `suppressed_stale`），消除回合结束后的连环僵尸通知。
3. **显式区分“交出回合”与“回合内推进”**：`wave.start` 支持仅失败唤醒（如 `notify_on: "failed_only"`）或无回调模式；仅在 Leader 准备立即交出回合时挂载默认终态回调。同时在角色技能中引导 Leader 先完成全部开发验证并冻结候选再展开外部部署/发布，增加交出 turn 的空隙。

## 3. A/B #12 记录的 3 项待推进不足（留待下一会话 M22 处理）

以下三项均已在 A/B #12 实测复盘中确认根因与数据，本轮仅建档归口至 [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)，不在本会话改动控制器实现：

1. **滞后 `queue` 僵尸通知与回合内空转**：CoCo 组在 `wave.start` 挂回调却未交出 turn，导致 5 条过期 `codex queue` 通知在回合结束瞬间连发，额外消耗 `1.12M` raw / `115.3K` weighted tokens。后续通过“过期唤醒抑制 + 通知模式区分 + 支持端点 `turn/steer`”收口。
2. **自然语言二轮追改的跨基线拒派摩擦**：首轮冻结提交推进特性分支后，二轮移动端追改首次 `wave.start` 因前序 `t-test` 仍锚定旧基线触发拒派并重开任务，拉高二轮墙钟 `+2m03s`、加权算力 `+507K`。后续在 `change.apply` / `project.brief` 中增强共享基线提示与同基线重绑体验。
3. **`coco-ui-probe` 对无障碍与弹窗模式的边界误报**：对照页采用标准 `sr-only` 样式隐藏 `<input type="file">` 触发 `H3_SMALL_TARGET`，打开 `<dialog>` 后背景被遮挡按钮触发 `H2_OCCLUDED_CTA`。后续在探针规则中细化视觉隐藏输入控件与模态激活态的背景豁免。
