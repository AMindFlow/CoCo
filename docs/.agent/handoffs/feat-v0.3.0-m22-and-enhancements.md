---
summary: 跟踪 feat/v0.3.0-m22-and-enhancements 分支上 WP5（COCO-BETA-R93～R96，实测暴露的 4 项控制面摩擦收口）的在途规格、独立红测、实现与异家复核进度。
read_when:
  - 在 feat/v0.3.0-m22-and-enhancements 分支推进或复核 WP5（COCO-BETA-R93～R96）控制面摩擦修复
  - 合入 main 前核对临时分支交接文档回收清单
---

# 分支交接：WP5 控制面四项实测摩擦收口（`feat/v0.3.0-m22-and-enhancements`）

## 基线与范围

- **基线提交**：`fc3a60f15af033407b9d7694a0c709689767fae7`（WP1～WP4 已完成，PR #13 开放中，全量 `1,283` 用例通过）
- **本批目标（WP5 / `COCO-BETA-R93`～`R96`）**：收口三宿主 A/B 实测暴露的 4 项控制面摩擦：
  1. `COCO-BETA-R93`：`agy`/`dsh` 活跃会话唤醒防碰撞（`RUN_STATE_CANCELLING` 识别、`ANTIGRAVITY_MODEL` 自动补齐、会话级非阻塞锁互斥）与在线 `project.wait` 消费抑制（`PROJECT_WAIT_CONSUMED`）；
  2. `COCO-BETA-R94`：`wave.start` 暴露 `start_cursor`，`project.wait` 支持 `wave_job_id`/`verification_id` 与 `wait_for="verification_terminal"`，修复 `wave_terminal` 忽略在途 `wave_job`（含未派发与 `auto_verify` 窗口）及缺省 `after_cursor=0` 命中历史波次异常事件的假终态；
  3. `COCO-BETA-R95`：Codex `resolve_wakeup_callback` 在 `remote="auto"` 且 `delivery_mode != "steer"` 但本机无控制端点时平滑移除 `remote` 回退 `codex queue` / `resume`；
  4. `COCO-BETA-R96`：`review.evaluate_visual` 提示词阻塞缺陷（P0/P1）与非阻塞建议（P2/Advisory → `PASS` + `findings`）分级校准及同 run 跨树只读 `polish_round`/`prior_findings` 收敛上下文、Runner/Wakeup 补充 `NODE_USE_ENV_PROXY`/`GRPC_PROXY` 白名单与技能分层指引。

## 当前闭环进度

- [x] 1. 冻结 `docs/specs/spike/wakeup-wait-and-polish-convergence.md` 验收条款
- [ ] 2. 独立工作树由异家 Test（`gpt-6.2-sol high`）先行编写红测契约 `tests/test_v030_r93_r96_wakeup_wait_and_polish_contract.py` 并验证在 `fc3a60f` 上红灯失败
- [ ] 3. 实现 `COCO-BETA-R93`～`R96` 并跑通全量 `pytest -n auto` + `managit check --root .`
- [ ] 4. 完成双向异家只读复核（Gemini 产出 → `gpt-6-astra medium`；GPT 红测产出 → `gemini-4-neon-high`），回收本临时交接文件沉淀至 `docs/.agent/handoff.md`，推送更新 PR #13 并核验双平台 CI 全绿
