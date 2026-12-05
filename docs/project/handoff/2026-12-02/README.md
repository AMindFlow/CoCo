---
summary: 索引本次接续交接的脱敏证据、源码保全清单和未发布候选字节。
read_when:
  - 核对 2026-12-02 交接证据或恢复候选产物
---

# 交接证据

入口：[接续交接](../../Continuation_Handoff.md)。这里保存可远端传递的事实，不包含私钥、PAT、安装令牌、connections、SQLite/WAL/spool 或签名下载 URL。

- [源码清单](repository-inventory.json)：原 HEAD/refs、归档 refs、10 份未提交测试/锁文件快照；原工作区未改。历史变体可能已被后继替代，**不批量合入归档**。`demo-codex-test-6969568` 是演示项目源码，只为保全，不能合入 CoCo 产品分支。
- [完整 CI](integrated-ci.json)：e3bdb25 的真实 Linux/macOS 测试和构建，链接见主交接文档；交接未重跑产品测试。
- [便携交接基线失败](portable-baseline-red.txt)、[候选通过](portable-fixed-green.txt)、[导入错误分类失败对照](portable-import-status-red.txt)：独立测试 `ad7927f`，基线04d四失败、候选0506十通过；路径已脱敏。测试源码已整合于7129ba3。
- [真实只读 GitHub 交接](portable-live.json)：e3bdb25、同一 Mac 两私有home、原源home/repo隔离后接管；未进行双物理设备验证。签名通过独立密码库校验，执行者是根会话，不冒称另一独立会话。
- [远端与本机状态摘要](remote-delivery.json)：独立会话核对真实 PR/Review、run/attempt/check/产物摘要；DSH 尚未冻 Candidate，Codex UNKNOWN 未解决。
- [DSH 构建输入](build-input.json)及[原始 wheel](coco_add_fixture-0.0.0-py3-none-any.whl)：从 run46641375489 的两个 artifact 下载并校验。为避免 Actions 过期而保存原字节；不是正式 Release，也不表示人工已验收。恢复时仍须通过 Controller 的来源验证与 Candidate 流程，不能手改 DB 登记。
- [验证来源](validation-sources.json)：原始日志摘要、脱敏方式和根集成命令。
- [文件摘要](sha256.json)：覆盖上述交接证据，供传输完整性核对。

跨boot e8e97e9 的15项同boot及24项开发检查由实现者工具输出报告，未形成独立跨boot验证日志；测试草稿的构建setup失败不算行为RED。后继必须补独立验证。
