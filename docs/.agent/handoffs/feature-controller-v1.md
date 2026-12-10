---
summary: 保存 feature/controller-v1 在 v0.2.0 发版前置收口（CI 修复 27c95eb、发版流水线 9ed2aa9、并行 CI 稳定性 1814db8 / 8f213d2）后的跨会话交接，待人类授权合入 main 与打 Tag，后续指向 M22。
read_when:
  - 新会话在 feature/controller-v1 接手 CoCo 开发并启动 M22（dsh & agy 宿主深度适配与防滞后唤醒）
  - 核对 Milestone #1（v0.2-beta18）收口基线、A/B #12 结论、Codex 协议笔记与未决人工门禁
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：代码候选 `00afc96`（M21 Beta 18，`COCO-BETA-R79`～`R82`）；交付与文档同步 `534d106`；CI 修复与 xdist 并行 `27c95eb`；`v0.2.0` 版本同步与确定性发版流水线 `9ed2aa9`；macOS 探针收口 `1814db8`；并行测试超时与探针吊销边界修复 `8f213d2`（均经 `gpt-6-astra medium` 只读异家复核 `VERDICT: PASS`，0 P0/P1/P2）；`managit` 独立仓库 `feature/frontend-conventions`（`2112a24` / `9153b29`）已重装至 `~/.local/bin/managit`
- **关联 Issue / PR / Milestone**：
  - 收口基线：[Milestone #1 · v0.2-beta18](https://github.com/AMindFlow/CoCo/milestone/1)、[PR #1](https://github.com/AMindFlow/CoCo/pull/1)
  - 下一阶段追踪：[Milestone #2 · M22](https://github.com/AMindFlow/CoCo/milestone/2)、[Issue #3](https://github.com/AMindFlow/CoCo/issues/3)（历史接续入口：[Issue #2](https://github.com/AMindFlow/CoCo/issues/2)）
- **Checkpoint 来源**：手工提炼（无原生 compact；`v0.2.0` 发版前置工程收口与推送前交接）
- **更新时间**：`2026-12-10 23:40`

## 即时接手

- **Milestone #1（G0 + M0–M21 `COCO-BETA-R1`～`R82`）及 `v0.2.0` 发版前置工程已完成并验证**：
  - **CI 根因修复与并行化（`27c95eb`）**：
    1. Linux DSH `preexisting-canonical`：`controller/daemon.py` 仅在 Linux 协议独占收割路径豁免 `result.json`，非 DSH 预存 `result.json` 显式隔离为 `SUSPECT`（补回归 `test_preexisting_result_json_quarantines_non_dsh_launch_without_accepting_manifest`）；
    2. 非 Darwin `test_m13_h4`：无 macOS `swiftc` 时以有效 PNG stub 覆盖软链 `home` 截图持久化与 `_suspect_develops`，macOS 保留实机 WebKit；
    3. macOS `UI_PROBE_SERVER_START_TIMEOUT`：`controller/ui_mock_preview.py` 与受管 HTTP 测试夹具覆写 `server_bind` 跳过 `socket.getfqdn()` 反向 DNS 阻塞；
    4. Python 3.12 `test_r64`/`test_r74` `sleep_delays` 污染：改用模块作用域 `_WakeupTimeProxy` 避免污染全局 `time.sleep`（`subprocess.Popen._wait`）；
    5. `.github/workflows/test.yml` 启用 `python -m pytest -n auto -q -p no:cacheprovider`（保留 `COCO_DSH_*` 与 `checkout-evidence`）。
  - **`v0.2.0` 发版工程（`9ed2aa9`）**：`pyproject.toml` 与 `controller/__init__.py` 升至 `0.2.0`；新增 `.github/workflows/release.yml`（`verify-tag` 校验 tag/版本一致，`build-and-publish` 基于 `SOURCE_DATE_EPOCH` 构建字节级确定性 wheel/sdist/`coco-skills.tar.gz` 与 `SHA256SUMS`，以 `python -I` 隔离验装，重跑按字节比对幂等拒绝覆盖）。
  - **macOS 并行 CI 探针收口（`1814db8`）**：
    1. `controller/local_verification.py` `_stop_probe_server`：修复 macOS/XNU 进程组 `P_WEXIT`/zombie 退出窗口 `os.killpg()` 瞬态 `EPERM` 误触发 `UI_PROBE_SERVER_STOP_FAILED`（改为持续轮询收割直至 `ESRCH`，超时或持久 `EPERM` 仍闭环拒收，并补回归 `test_stop_probe_server_recovers_from_transient_eperm_and_fails_on_persistent_eperm` 与 `test_r66` 诊断加强）；
    2. `controller/ui_probe.py` `ProbeRunner`：通过 `WebResourceLoadDelegate` 追踪在飞 `http`/`https`/`file` 子资源，在 `--click-text` 前按有界网络静默窗口（含 80ms 微任务静默与长连接上限）等待 ES module 异步 `fetch` 完成后再点击，同时 `_esm_spa_server` 跳过 `socket.getfqdn()` 并补 `boot_delay_sec=0.35` 慢启动回归。
  - **并行测试夹具与探针吊销边界收口（`8f213d2`）**：
    1. `tests/test_transport_contract.py` `LocalDelivery.cli_process`：按 `payload["wall_seconds"]` 有界缩放超时（`0 < wall <= 600` 取 `max(30, wall + 15)`，其余默认 `30s`，非法/溢出值保留默认 `30s` 交 CLI 校验），消除 `pytest -n auto` 下 `verification.local(wall_seconds=30)` 被硬编码 `5s` 误杀；
    2. `tests/test_resource_probe_contract.py` `PROBE_BOUNDARY_DAEMON` & `models_server`：在 `mode == 'revoke'` 屏蔽后台自动探针竞争并将暂停边界改为 `asyncio.to_thread` 内 `verify_binding` 前的异步等待（不阻塞事件循环，避免死锁与 3s HTTP 超时），同时 `models_server` 覆写 `server_bind` 跳过 `socket.getfqdn()`。
  - **全量并行回归**：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider` → **`1,219 passed, 13 skipped, 52 subtests passed`**（0 失败）。
  - **文档治理校验**：`~/.local/bin/managit check --root .` → **`0 error(s)`**（5 条历史长基线软告警）。
  - **异家独立只读复核**：`gpt-6-astra (medium)` 对 `27c95eb` + `9ed2aa9`（R3）、`1814db8`（R1）与 `8f213d2`（R2）均给出 **`VERDICT: PASS`**（0 P0/P1/P2）。
  - **A/B #12 实证（`Release Inspector` + OpenAI Sites + iPhone 15 Pro 自然语言追改）**：
    - 首轮建项 + 部署 CoCo Beta 18 墙钟 **`17m04s`** 优于 `managit` `20m47s`（-17.8%），总加权算力基本打平（`3.288M` vs `3.292M`）；R79 代理透传使 5 次 `agy_exec` 0 次挂死且 Hydrogen + GPT 核心 + GPT 测试三路真并发；产出的 Master–Detail 工作台在 `coco-ui-probe --strict-ergonomics` 双视口（`1440x900` / `393x852`）均 0 告警（`hidden_overridden_count = 0`）。
    - 二轮自然语言移动端追改顺利冻结 `rc2-mobile` 并更新线上；全程总墙钟 CoCo `30m34s` 优于 `managit` `32m14s`（-5.2%），总加权算力 `6.423M` vs `5.920M`（+8.5%，去 5 次滞后唤醒后 +6.5%）。
- **已沉淀复用知识与 3 项待办不足**：[codex-harness-notes.md](../../workflow/codex-harness-notes.md) 已记录实机验证过的两项协议结论（无分叉 `app-server` 建链、`turn/steer` vs Desktop `stdio` 隔离边界）以及 A/B #12 待下一会话推进的 **3 项不足**：
  1. 滞后 `queue` 僵尸唤醒浪费（5 次连发 `1.12M` raw / `115.3K` weighted）→ M22 补过期唤醒抑制、通知模式区分与可控端点 `turn/steer`；
  2. 二轮自然语言追改跨基线拒派摩擦（二轮 `+2m03s` / `+507K` weighted）→ M22 增强共享基线引导与重绑；
  3. `coco-ui-probe` 对 `sr-only` 隐藏文件输入（`H3_SMALL_TARGET`）与打开 `<dialog>` 背景遮挡（`H2_OCCLUDED_CTA`）的边界误报 → M22 细化豁免。
- **下一会话直接动作（启动 M22 · [Issue #3](https://github.com/AMindFlow/CoCo/issues/3)）**：
  1. 调研并冻结 M22 规格（`docs/specs/spike/`），覆盖：`dsh` 与 `agy` 宿主深度适配（受管派发、会话发现、进度可观测、双向异步唤醒与能力分级 `steer / queue / resume`）、CoCo 侧过期唤醒抑制与去重（消除 A/B #12 中 5 次滞后僵尸通知）及 `wave.start` 通知模式区分、以及二轮追改跨基线对齐与 `ui_probe` `sr-only`/弹窗遮挡边界收敛。
  2. 先由独立 Test 冻结红测 Oracle，再并行实现、双向异家只读复核与全量回归。
- **验证入口**：
  - 文档治理：`~/.local/bin/managit check --root .`
  - 全量回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`

## 未决风险与阻塞

- **主分支与发版硬门禁**：`main` 仍停留在初始化基线 `6e0c559`；将 `feature/controller-v1`（[PR #1](https://github.com/AMindFlow/CoCo/pull/1)）合入 `main`（合入前需按规范移除本临时交接文件）、打 `v0.2.0` Tag 或发布 GitHub Release 均须等人类明确授权。工作区含历史未跟踪 `error.log`，未纳入提交。
- **既有演示仓遗留项**：`CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结（严禁重推或清空 `UNKNOWN`）；AC-010 结构化 Review 模式保持阻断；触发远端评论仅用 `@codex review` 与操作标记。
