---
summary: 指导 Develop 依据已审阅 Oracle、有效规格与共享契约完成实现、自测和独立 PR。
read_when:
  - 实际实现或修复产品行为
  - 提交包含规格变化的 Develop PR
---

# Develop

1. 确认 Controller 已依据当前 Task Brief 和冻结 Oracle 放行，再在分配的工作区、分支与严格限定的 `owned_paths` 内直接实施；作为单职责 Worker，默认在当前 worktree 内直接完成实现与自测（`codex_exec` 默认启用 `--disable multi_agent` 防止递归嵌套子代理，也不要派生冗余外部 QA 子代理）。优先逐项核对 Prompt 中置于 `Reviewed Oracle:` 之前的 `Confirmed Baseline Requirements`、`Delivery Mode`（`quality` 默认 / `prototype`）、`Locked Intent Decisions`（`intent_decisions`）、`Mandatory Acceptance Checks`（`acceptance_checks`）、`Oracle Design Brief`（`design_brief`）与 `Adopted Design Decisions`（`design_decisions`），严格遵守冻结接口签名与领域不变量，不得越界写入其他并行 Develop 任务的路径或擅自覆盖用户显性要求。在 `quality` 模式下以资深产品设计师与前端工程师标准兑现 `design_brief` 样例与视觉 token：首用零摩擦默认示例、平衡对齐的分栏/行高无大块空洞、主操作舒适落于桌面 `900px` 首屏折线内且无往返滚屏、单视图唯一清晰主 CTA、自定义表单与选择控件（药丸/卡片选项内不残留可见原生 radio/checkbox 圆框，同行输入框与下拉等高）、至多 2 层可见边框嵌套、等宽代码与比例正文分层，以及移动端（`390x844`）自然一致的 DOM 与视觉阅读序（绝不将空结果区提前到输入表单之上）；不堆砌无契约依据的防御性样板。在 `prototype` 模式下简洁直接达成基线契约。共享接口或重叠写入先同 Integrate、Leader 协调。
2. 从有效规格和契约实现并自测。按 Test 的复现证明缺陷消除并检查受影响回归；当交付范围包含 Web UI 或前端页面时，优先保持正常服务端 Web 运行架构（配合 `verification.local` 的托管真服务 `ui_probe.server`，严禁为静态探针而将前端降级为 `file://` 经典脚本）。**严禁在沙箱内浪费调用反复试探本地回环 Playwright 或 Chromium**——将干净可验证的代码交付给 CoCo 托管真服务 `ui_probe.server`（自动产出并持久化桌面 `1440x900` 与移动端 `390x844` 真实渲染截图，核验 `dom_metrics.horizontal_overflow: false`、零 `0x0` 交互元素、合理触控尺寸、正常文本/背景对比度、无渲染泄露 `H5_RENDER_LEAK`、无遮挡主 CTA `H2_OCCLUDED_CTA`、无移动视觉倒序 `V2_VISUAL_DOM_ORDER`、视觉布局遥测 `V1`～`V6` 及零控制台报错 `console_errors`/`page_errors`）；若本地环境具备条件且为独立静态页自检，可按需单次调用内置零依赖 `coco-ui-probe --html <page.html> --inline-assets --viewports 1440x900,390x844 --audit --strict-ergonomics --out "$TMPDIR/probe.png"`；若为纯 CLI、库或无前端服务则跳过浏览器探针。需要调整 Oracle 时提交所依据的需求或契约，由 Test 和 Leader 处理。
3. 保持 Develop 与独立测试的提交、PR 和证据关系；在多 Develop 并行波次中确保模块按冻结契约可无冲突组合通过 `verification.local`（`develop_task_ids`）或 `wave.advance` 自动验证。若收到来自故障归因（`suspect_develop_task_ids`）、推理升档（`escalate_effort`）或视觉复核/本地完成态微调重开（`reopen_completed_local`）的 `Retry Context` 与 `Retry Visual Feedback`（含持久化真实截图路径、`findings`、`audit_issues` 与 `ergonomics_warnings`），先直接核对截图与反馈条目，再在原绑定工作区精准修复并复检。有获准规格变更时，将对应实现、拟生效的官方条目及必要的历史归档放在同一个实现 PR，按项目策略保留稳定编号。
4. 沙箱工作区内无需直接对外部 `.git` 索引执行 `git commit`：保持 `owned_paths` 内改动干净完整，退出后由 CoCo Runner 自动提交。所有临时或草稿文件（含探针截图）放入 `$TMPDIR`，严禁在工作区内残留符号链接、临时快照或 `__pycache__/*.pyc`/`.pytest_cache`/`.DS_Store` 缓存产物；多轮演进须保持与绑定冻结 Oracle 对应 Test 任务一致的 Git 基线。提交前更新受影响文档并自检；CI 或 Review 之后有新提交时重新核对 head 和证据。受阻时交付最小复现、实际提交、已确认结论及缺少的输入；中断前保存可恢复的改动或 patch。
