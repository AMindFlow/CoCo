---
summary: 指导 Develop 依据已审阅 Oracle、有效规格与共享契约完成实现、自测和独立 PR。
read_when:
  - 实际实现或修复产品行为
  - 提交包含规格变化的 Develop PR
---

# Develop

1. 确认 Controller 按 Task Brief 与冻结 Oracle 放行后，在分配 worktree 与严格限定的 `owned_paths` 内直接实施与自测（`codex_exec` 默认 `--disable multi_agent`，勿派生多余 QA 子代理）。先核对 `Confirmed Baseline Requirements`、`Delivery Mode`（`quality` 默认/`prototype`）、`Design Profile`/`Custom Design Guidance`、`intent_decisions`、`acceptance_checks`、`design_brief`、`design_decisions` 与 `requirement_coverage`，严守接口签名与不变量，不越界写共享路径或覆盖显性需求。`quality` 模式下按 `design_brief` 与生效的 `design_profile`/`design_guidance` 高标准实现（当 `design_profile="none"` 时省略内置视觉预设、仅守人体工学与契约；提供自定义 `design_guidance` 时原样遵循、不套用冲突预设）：确保开箱默认示例、均衡分栏无空洞、主操作落于桌面 `900px` 折线内且无往返滚屏、单视图唯一主 CTA 及移动 `390x844` 自然 DOM 阅读序（不将空结果区提前于表单）；仅在启用内置预设时补充控件细则（药丸/卡片内不露原生 radio/checkbox 圆框、同行控件等高、至多 2 层边框嵌套、等宽与比例字体分层）。`prototype` 模式简洁达成契约。共享边界先协调 Integrate/Leader。
2. 依据规格实现并自测，证明缺陷消除且无回归。涉 Web UI 时优先保持正常服务架构适配 `ui_probe.server`（禁降级为 `file://`）。**严禁在沙箱内试探本地回环 Playwright / Chromium 或手写 `render.swift`**——直接运行 `coco-ui-mock-preview --entry <html_path> [--mock-routes <mock.json>] --viewports 1440x900,390x844 --audit --strict-ergonomics` 用**真实浏览器 + Mock 数据**自测渲染、控制台报错与双视口布局（`native_lease` 直连回环，`cli_sandbox` 走 CoCo 托管文件桥），直接查看返回的脱敏 PNG 截图自修视觉瑕疵；再交 CoCo 托管 `ui_probe.server` 核验双视口（`1440x900`/`390x844`）无横向溢出、无 `0x0` 按钮、对比度达标、无 `H5_RENDER_LEAK`/`H2_OCCLUDED_CTA`/`V2_VISUAL_DOM_ORDER`、`V1`～`V6` 遥测与零 `console_errors`/`page_errors`；纯静态页可按需单次运行 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"`；纯 CLI/库跳过。Oracle 调整交 Test/Leader。
3. 保持与独立测试的提交和证据关系，确保多 Develop 并行波次无冲突通过 `verification.local`/`wave.advance`。收到来自 `suspect_develop_task_ids`、`escalate_effort` 或 `reopen_completed_local` 的 `Retry Context` / `Retry Visual Feedback`（含截图路径、`findings`、`audit_issues`、`ergonomics_warnings`）时，先看图核对条目再原地精准修复。获准规格变更将实现、官方条目与归档同 PR 交付并保留编号。
4. 沙箱内无需对外部 `.git` 执行 `git commit`（保持 `owned_paths` 干净，Runner 自动提交）；临时文件入 `$TMPDIR`，严禁残留符号链接、快照或 `__pycache__/*.pyc`/`.pytest_cache`/`.DS_Store`；保持与冻结 Oracle 对应 Test 一致的 Git 基线。提交前更新文档自检；CI/Review 后有新提交时重新核对 head 与证据；受阻交付最小复现与缺口说明。
