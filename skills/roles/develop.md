---
summary: 指导 Develop 依据已审阅 Oracle、有效规格与共享契约完成实现、自测和独立 PR。
read_when:
  - 实际实现或修复产品行为
  - 提交包含规格变化的 Develop PR
---

# Develop

1. 确认 Controller 已依据当前 Task Brief 和冻结 Oracle 放行，再在分配的工作区、分支和路径直接实施；作为单职责 Worker，默认在当前 worktree 内直接完成实现与验证（`codex_exec` 默认启用 `--disable multi_agent` 防止递归嵌套子代理）。优先逐项核对 Prompt 中置于 `Reviewed Oracle:` 之前的 `Locked Intent Decisions`（`intent_decisions`）与 `Mandatory Acceptance Checks`（`acceptance_checks`），不得遗漏或擅自覆盖用户显性要求。共享接口或重叠写入先同 Integrate、Leader 协调。
2. 从有效规格和契约实现并自测。按 Test 的复现证明缺陷消除，检查受影响回归；涉及 Web UI 或前端页面交付时，提交 `OUTPUT_READY` 前先使用内置零依赖探针 `coco-ui-probe` 对桌面（如 `1440x900`）与移动端（如 `390x844`）视口生成真实渲染截图并检查 `dom_metrics.horizontal_overflow` 与控制台零报错（`console_errors` / `page_errors` 为空），确认交互与视觉排版无回归（如 `coco-ui-probe --html <page.html> --inline-assets --viewport 1440x900 --out "$TMPDIR/desktop.png"`）。需要调整 Oracle 时提交所依据的需求或契约，由 Test 和 Leader 处理。
3. 保持 Develop 与独立测试的提交、PR 和证据关系。有获准规格变更时，将对应实现、拟生效的官方条目及必要的历史归档放在同一个实现 PR，按项目策略保留稳定编号。
4. 沙箱工作区内无需直接对外部 `.git` 索引执行 `git commit`：保持 `owned_paths` 内改动干净完整，退出后由 CoCo Runner 自动提交。所有临时或草稿文件（含探针截图）放入 `$TMPDIR`，严禁在工作区内残留符号链接、临时快照或 `__pycache__/*.pyc`/`.pytest_cache`/`.DS_Store` 缓存产物；多轮演进须保持与绑定冻结 Oracle 对应 Test 任务一致的 Git 基线。提交前更新受影响文档并自检；CI 或 Review 之后有新提交时重新核对 head 和证据。受阻时交付最小复现、实际提交、已确认结论及缺少的输入；中断前保存可恢复的改动或 patch。
