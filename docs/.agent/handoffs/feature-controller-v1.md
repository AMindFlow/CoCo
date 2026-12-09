---
summary: 保存 feature/controller-v1 在 M19.1（Beta 16.1，候选 a70ce45）Codex Desktop queue-first 唤醒修复与 A/B #10 TriageDesk 续作后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 16 / 16.1 交付成果、R74 Desktop 唤醒修复与 A/B #10 TriageDesk 进展
  - 核对 M19.1 候选 a70ce45 的跨家族复核、M16-M19.1 并行回归与不改动截断逻辑的显式边界
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M19.1（Beta 16.1）代码候选 `a70ce45`（冻结 `COCO-BETA-R74` 与 7 项红测 Oracle `2d77405` → `gpt-6.2-sol high` 实现与 `gemini-4-neon-high` R2 `PASS` 集成 `a70ce45`）；M19 基线 `a93bfe4`（代码 `f5d3ffe`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[desktop-wakeup-stream-and-hci-craft.md](../../specs/spike/desktop-wakeup-stream-and-hci-craft.md)、[home-paths-recovery-locale-and-resume.md](../../specs/spike/home-paths-recovery-locale-and-resume.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M19.1 Beta 16.1 R74 Desktop 唤醒根治完成，待 A/B #10 双臂 iOS 可见恢复与收尾）
- **更新时间**：`2026-12-09 17:13`

## 即时接手

- **已完成进展（G0～M19.1 `COCO-BETA-R1`～`R74` 全部达成 `approved / complete`）**：
  - **M19.1（Beta 16.1，`a70ce45`）**：
    - `R74` 根治 A/B #10 Codex Desktop `2.5s` detach 丢唤醒竞态：`adapters/wakeup_harnesses.py` 新增只读安全 `flock` 锁探针 `_has_active_writer_lock`（`CODEX_HOME`、`thread-writer-locks` 与锁文件三级 `O_NOFOLLOW` + UID + `S_ISREG` 校验），`delivery_mode="auto"` 遇已解析 `remote` 或活跃写锁直接优先同步非 detach `codex queue --resume`（`wait_timeout=15.0s`），无头 `exec resume` detach 后通过 `ExitStack.pop_all()` 移交输出句柄至监控线程，延迟命中 `ACTIVE_WRITER_CONFLICT` 时经 `update_lock` 串行化自动补发 `queue`/`fork` 并由 `controller/daemon.py` 经 `self.inflight` + `expected_pid` 守卫持久化更新 `wave_job.wakeup_receipt`（零原始 stderr 泄露）。
    - **验证与跨家族审查**：`gpt-6.2-sol high` 实现 → `gemini-4-neon-high` Round 1 `REQUEST_CHANGES`（3 项）→ 修复后 Round 2 **`PASS`（0 P0/P1/P2）**；`a70ce45` 运行 M16–M19.1 并行回归 **`67 passed`（`27.24s`，含 7 项 R74 独立契约测试）**。
  - **M19（Beta 16，`7aea186` + `f5d3ffe`）**：
    - `R69` `COCO_HOME` TCC 保护门禁与用户额外可用路径：新增 `0700`/`0600` 原子持久化策略文件（`COCO_ALLOWED_PATHS_FILE` 可覆盖）、`home.paths.get`/`home.paths.update` 命令、`console_server.py` `GET/POST /api/home-paths` 与 Claude Opus 5.5 实现的 `coco-console` 中文“运行目录与额外可用路径”卡片（支持安全状态徽章、一键填入受阻目录、二次确认移除与 `?demo=1` 演示，同步修复移动端 `.table-wrap` 横向溢出）；`f5d3ffe` 放行 macOS root 拥有的系统级 `/tmp`/`/var` 祖先别名同时关闭祖先符号链接绕过。
    - `R70` 零摩擦恢复与波次一致：`task.retry(fresh_workspace=true)` 清空坏工作树绑定并保留 `oracle_ref` 且允许干净重走 `workspace.prepare`；`STATE_CONFLICT` 统一携带 `current_revision` 消除盲猜；`wave.start(auto_verify=true)` 前置拦截 `ORACLE_MISMATCH` 且自动验证确保覆盖全部受监控 Develop 任务。
    - `R71` 用户语言 `ui_locale` 对齐与纯后端路径纠偏：`design_brief.ui_locale` 支持 RFC 5646 校验与语言保真提示；`_is_pure_backend_develop_task` 放行 `public/core.mjs` 等共享纯逻辑模块；**严格遵守用户第 2 条边界未触碰 `max_chars=8000` 或任何截断逻辑**。
    - `R72` `coco-ui-probe` ESM 安全点击与窄屏表单降噪：单次点击防重复副作用、排除禁用控件、返回 `click_text_matched` 与 `CLICK_TEXT_UNMATCHED` 告警；窄屏多控件表单主按钮位于自然流下方时记入遥测 `mobile_below_fold_form_cta` 而不再误报 `A4_FOCAL_COUNT`。
    - `R73` `agy_exec` 重试续聊与并行混合调度指引：同工作树重试传递 `resume_conversation_id` 以 `--resume` 续聊复用缓存，失败/空回执清理磁盘 `progress.json` 并自动回退全新会话；`skills/SKILL.md` + `skills/roles/leader.md` 更新至 `21,949 B <= 22,000 B`。
    - **验证与三轨跨家族审查**：Track A（Codex `gpt-6.2-sol high`）→ `gemini-4-neon-high` Round 2 `PASS`；Track B（Gemini 4 Neon `xhigh`）→ `gpt-6-astra medium` Round 3 `PASS`；Track C（Claude Opus 5.5）→ `gpt-6-astra medium` Round 2 全 3 项 P2 通过；`f5d3ffe` → `gpt-6-astra medium` Round 2 `PASS`；`7aea186` 全量 `pytest -n auto` **`1,192 passed, 13 skipped, 52 subtests passed`（`3m43s`）**、`f5d3ffe` M19+M1 `39 passed`（`13.51s`）；`/tmp/coco-trial-bundle-v16` 洁净室非 editable wheel 自检全通并目视核验实时 `coco-console` 截图。
  - **A/B #10（`TriageDesk · AI 辅助工单分诊与处理系统`，本地持久化全栈，GPT 后端/测试 + `agy` Hydrogen 前端并行）**：
    - **`managit` 臂（`ab10-triagedesk-managit @ db3bc56`）已完成并独立审计**：`19m44s`（GPT 后端与 Hydrogen 前端并行重叠 `5m37s`），Codex 4 会话 / 248 API / `20.06M` 总 Token（`2,725.8K` 加权）+ Hydrogen 3 次完成精修（`1.39M` / `449.9K` 加权）与 1 次中止首轮；3 名后端/测试子代理 0 次读 `frontend.md`；`managit check` 28 md 0 错 0 警、`npm test` 10/10（含双视口 Chromium）、独立真 oMLX AI 分诊 `200`（`8.94s`，未篡改工单字段）、全历史零密钥、目视检查 4 张代表性双视口截图清洁。
    - **CoCo Beta 16 臂**：已预建空目录 `ab10-triagedesk-coco` 并交付两臂第 2、3 节逐字节一致的 Codex Desktop 提示词。
- **下一步待人类执行与决策**：
  1. 人类在 Codex Desktop 打开 `ab10-triagedesk-coco` 实测 Beta 16（安全路径、中文 `ui_locale`、并行混合派发与 `codex queue` 原位唤醒）；
  2. 阅读本轮对字符/文件截断设计的通俗说明后，拍板下一轮截断与 `max_chars` 策略；
  3. 决定是否将 `feature/controller-v1`（`f5d3ffe`）及 `managit`（`c3278de`）进入人工 `verified` 与晋升审阅。
- **验证入口**：
  - 文档治理检查：`~/.local/bin/managit check --root .`（0 错误，历史长基线软告警单列）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`1,192 passed, 13 skipped`，约 `3m43s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
- 本机 shell 若残留旧 `OMLX_API_KEY` 环境变量会覆盖 `~/.dsh/.credentials.yaml`，本地启动应用验证真 oMLX 时需注意 `env -u OMLX_API_KEY`。
