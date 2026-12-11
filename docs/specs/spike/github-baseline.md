# GitHub 仓库基线配置工具（github-baseline 维度）

本维度覆盖随 CoCo 安装并可独立运行的终端管理工具 `coco-github-setup`，用于预览、应用并回读 GitHub 仓库默认分支保护与原生 Merge Queue 规则。本文件由历史切片 [github-baseline-setup/spec.md](github-baseline-setup/spec.md) 映射而来，当前状态保留为 **`approved / complete`**（技术实现完成，尚待获准验收仓库的人工与远端管理员验收，未晋升 `official/` 或 `verified`）。

原切片规格与设计保留于：[原规格](github-baseline-setup/spec.md)、[原设计](github-baseline-setup/design.md)；命令使用见 [本地运行](../../project/Local_Runtime.md#配置-github-仓库基线)。

## COCO-GH-001 交互式仓库选择与组织建仓确认

- **要求**：管理员可通过方向键、Enter 与输入过滤词选择已认证 `gh` 可见的仓库，或直接输入仓库标识/创建组织仓库；建仓前必须展示完整仓库名与可见性并由操作者确认（对应原 `AC-001`）。交互返回与取消遵循一致语义（`COCO-BETA-R3`）：根菜单（`CoCo GitHub setup`）按 `Esc` 或选 `Cancel` 以退出码 `130` 干净退出且零远端写入；任意子菜单/输入步骤（`pick_repository`、`OWNER/REPO`、`Visibility`、`Integrate GitHub App ID`、`Business check`、`Confirm`）按 `Esc` 返回上一级菜单而非退出或写入，`Ctrl-C` 在任意步骤立即以 `130` 退出且零远端写入。
- **来源**：用户要求将 CoCo 的 GitHub 基线配置做成可随产品交付、可重复运行的通用终端工具，见 [github-baseline-setup/spec.md](github-baseline-setup/spec.md) 及 2026-12-05 M0–M1 R3 整改授权（GitHub Issue 待同步）；状态 `approved / complete`（R3 交互整改已合入候选 `28c4fc0`，待人工与远端验收）。
- **验收**：通过真实 POSIX PTY 方向键/Enter/Esc 交互测试，验证根菜单 `Esc` 退出 `130`、子菜单 `Esc` 回上级、选择/过滤/建仓确认，且只读预览与取消均零非 `GET` 远端写请求。

## COCO-GH-002 默认分支经典保护与原生 Merge Queue 配置

- **要求**：对目标仓库默认分支配置经典分支保护与原生合并队列（禁强推与删除、管理员遵守保护、必须经 PR 与队列；队列采用 `MERGE`、`ALLGREEN`、单条构建合并、零 GitHub 人工 Approval、无绕过身份；业务检查与 Integrate gate 绑定精确 App ID；对应原 `AC-002`）。
- **来源**：同上，见 [github-baseline-setup/spec.md](github-baseline-setup/spec.md)；状态 `approved / complete`。
- **验收**：模拟 GitHub API 验证精确 ref、check/App 绑定、无绕过与队列参数；真实管理写入与首次队列执行由人类管理员在获准验收仓库独立验收。

## COCO-GH-003 预览、回读、幂等重跑与冲突保护

- **要求**：应用前预览方案，应用后回读真实规则；重跑已满足配置的仓库零写入；中途失败按实际状态续补剩余步骤；遇既有不相容保护时保留现状并报差异（对应原 `AC-003`）。`Plan.preview()` 与 `--dry-run` 在保留既有预览键的基础上输出结构化 `"diff"`（含 `in_sync`、`classic_protection: {status, missing_checks, preserved_checks}`、`native_queue_ruleset: {status, existing_ruleset_id}`），清晰区分待增项与保留项且零非 `GET` 请求（`COCO-BETA-R3`）。
- **来源**：同上，见 [github-baseline-setup/spec.md](github-baseline-setup/spec.md) 及 2026-12-05 M0–M1 R3 整改授权；状态 `approved / complete`（R3 `--dry-run` 差异整改已合入候选 `28c4fc0`，待人工与远端验收）。
- **验收**：覆盖干净仓库、重跑零写、现有冲突零写、部分成功恢复及 `--dry-run` 结构化 `diff` 准确反映缺失与保留检查且零写入测试。

## COCO-GH-004 随包交付与严格范围边界

- **要求**：工具随 `coco-delivery` 安装且可独立运行，支持显式参数只读预览；配置仅限目标仓库及其默认分支，不安装或授权 App、不签发成功检查、不改工作流、不入队或合并；平台不支持原生队列时报告阻塞（对应原 `AC-004`）。
- **来源**：同上，见 [github-baseline-setup/spec.md](github-baseline-setup/spec.md)；状态 `approved / complete`。
- **验收**：遵循 [github-baseline-setup/design.md](github-baseline-setup/design.md) 的 PTY 与只读预览用例验证零越权写入与阻塞上报。

## 设计决定

- **运行身份分离**：`coco-github-setup` 复用本机已认证 `gh`（固定 `github.com`）作为管理员界面，与 Controller/MCP 的角色 App 运行身份完全分离。
- **R3 导航与差异兼容**：向导采用显式步骤栈支持子菜单 `Esc` 回退；`Plan.preview()` 增量附加 `"diff"` 字段，保持所有既有字段与 `plan_baseline` 冲突阻断语义不变。
- **状态保守保留**：真实远端管理写入与原生队列验收仍待人类管理员在获准仓库完成，不自动晋升 `official/` 或 `verified`。
