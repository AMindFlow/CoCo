---
summary: 提供 CoCo v1.0 实施基线的职责分界、并发与资源契约、独立 PR 推进路径及 M0-M4 实施顺序。
read_when:
  - 核对 CoCo v1.0 Leader 与 Controller 的职责分界或并发资源契约
  - 查验独立 Test/Develop PR 推进路径或原实施阶段退出条件
---

# 多 Agent 软件交付系统：实现交接

版本：1.0｜日期：2026-11-30

配套文档：[需求规格](Multi_Agent_Delivery_Requirements.md)、[系统设计](Multi_Agent_Delivery_Design.md)。

v1.0 将可用性改为低成本启发式：模型列表包含目标、适用鉴权信息/API key 存在或 Host 暴露能力，任一即可预计可用；实际失败再 fallback。旧 SDD、模型及模板只作项目参考，运行配置以当前有效资源文件和项目策略为准。新增资源 schema 版本识别与显式迁移。条件性结束 turn、Leader 主动交付、独立 Test/Develop PR 等已确认行为保留。

当前换 Harness 的事实与停点见[接续交接](Continuation_Handoff.md)；本文件继续提供稳定的实施基线。

## 1. 给新会话的启动提示词

```text
你负责实现这套多 Agent 软件交付系统。

先读 Multi_Agent_Delivery_Requirements.md、Multi_Agent_Delivery_Design.md 和本文件，以 v1.0 为准。
检查当前工作区、已有仓库及已有实现，再做能力探针和实施计划。

采用 Skill + 轻量独立本地 Controller + CLI/MCP。
Leader 负责需求、分工、任务资源约束、协调、拉取 artifact、撰写或委托报告。
程序负责资源可用性估计/过滤/有序 fallback、可靠状态、并发、门禁、检查点和恢复。

Leader 分派后仍有工作可做就继续；当前 turn 的 wait/steer 是正常路径。
仅在无可推进工作、只剩等待，且任务存活和恢复路径明确时才可结束 turn。
不要把原会话主动通知、自动开启新 turn 或额外后台 Leader 当首版前提。

Test 与 Develop 默认使用独立 commit、分支和 PR。
允许测试 PR 因实现未完成而预期失败，但保留真实 FAIL 并绑定失败案例与依赖。
预期失败不是合并放行。每个 PR 仍过自己的门禁，Candidate 等待关联测试/实现齐全。
必要时建立临时验证 ref，但不把源 PR 合成一个。

兼容 ~/.agent/resources/orchestrator.json 无版本旧格式及显式 schemaVersion。
程序用 /models 包含目标、适用 key/鉴权存在或 Host 能力任一线索即可预计可用；
不要求健康/账号/effort 组合验证或真实推理，实际失败更新状态并 fallback。
正常视图给 EXPECTED_AVAILABLE，排除项的原因进入诊断视图。
Leader 按任务筛选/必要时重排并记录理由，固定 ApprovedFallbackChain。
程序只对资源/调用故障按批准链 fallback；业务测试失败回工程处理。
maxConcurrent 是受控并行 subagent 数量上限；先 reserve/begin，
再 native spawn/CLI start，再 bind；结果未知不释放后启动第二个写者。
支持有效配置原子热加载；新启动及 fallback 复核，运行中身份保留。

按系统设计 H 接入当前项目实际规范；旧 SDD、spec 模板和模型仅作参考。
局部 AGENTS 只约束其目录，未提供的根开发守则不得编造。
effective specs = official@main + 获准变更；不要把整个 spike 当已批准。
实际开发先有 Test Oracle，再启动实现；是否要求不同 Harness 由当前项目策略确定。
记录调用模型/档位/基线；可执行测试与实现随后并行，Test PR 仍独立。
规格改动随实现 PR，phase 里的 official 是候选快照；main 晋升后生效。
Candidate 后不再移动规格或补改已冻结源码。
不要补齐旧 SDD 模型链或强制使用旧模板；实际资源来自当前 orchestrator。
资源文件按 schemaVersion 读取/规范化；配置内容 revision 与格式版本分开。
迁移见 D.10：显式计划、差异、备份、内容 CAS、原子写；不后台改用户 JSON。

先完成现有信息和授权下可执行的工作。缺少登录、组织批准等真实人工动作时，
准备具体配置，说明缺少原因和验证方法，其他独立模块继续推进。
首版支持 identity。权限边界、报告要求和配置诊断见需求 FR-066 与设计 F.7。GitHub App、原产物发布、可靠 checkpoint 和角色规范按设计实施。
```

## 2. 已确定的责任分界

| 事项 | Leader / 角色 Agent | 程序 |
|---|---|---|
| 需求和任务 | 确定目标、DAG、契约与验收解释 | 校验版本、依赖与状态 |
| 选资源 | 确定任务约束、筛选/有依据重排并确认批准链、形成调用方案 | 读取/探测/过滤与诊断；按获准顺序处理技术性 fallback |
| 启动 | 提交 LaunchPlan；调用 native 工具 | 原子 reserve；可受托执行 CLI；登记 handle |
| 并发 | 避免为了并行而并行，遵守上限 | 跨项目计数、排队、取消与终态对账 |
| 等待和交互 | 持续 turn、wait/steer；满足条件才 yield | 保存等待对象、事件和恢复条件 |
| CI/Review | 归因未知失败，判断预期失败与依赖 | 保存原始结果、版本及门禁，执行确定动作 |
| 测试/实现 | 各自独立 PR，Test 固化 Oracle，Develop 实现 | 跟踪关联验证集，不改变源 PR 归属 |
| 项目 SDD | 解释需求、判定语义覆盖和有限设计取舍、维护对应规格 | 校验结构/来源/输入版本、Oracle 前置、规格随实现及生效引用 |
| 交付 | 拉取 GitHub artifact，编写/委托报告并复核 | 下载和摘要核验、证据汇总、报告结构检查 |
| 恢复 | 依据可靠事实规划，读取精简 Resume Brief | 保留远端事实、隔离不可验证工作、生成恢复计划 |

## 3. 并发与资源契约

maxConcurrent 统计已启动、尚未完成或确认取消的 subagent。等待输入、暂停和状态不明不自动释放名额。排队未启动不计 active，reservation 单独记录并参与准入检查。普通 CI、构建、下载等后台 job 不重复算 subagent。

默认同一 Controller 下同一配置组跨项目共享上限，避免每个项目各开满而压垮本地推理服务。多组都访问同一个 oMLX 端点时，可添加一个端点上限；无需因此先建完整资源平台。程序不承诺覆盖绕开它的调用或没有共同协调者的其他设备。

资源初筛保持简单：dsh 配置的 /models 包含目标，或检测到适用 API key/鉴权配置即可预计可用；Host 能力是另一条等价线索。输出 basis、checked_at 和当前容量即可，精确置信度和真实推理验证不必实现。近期实际认证失败或 cooldown 暂时优先于同一 key 仍存在的线索，避免无限重试。具体 argv/tool arguments 仍由 LaunchPlan 明确，不能直接执行原始 harness 字符串；初筛可用与启动参数齐全是两个条件。

CandidateSet 是程序生成的有序可用候选；ApprovedFallbackChain 是 Leader 按任务约束确认的可接受顺序，可复用已有委派授权，不新增每任务人工审批。fallback 只处理已分类的资源/调用错误；名额满时排队，业务 FAIL 交责任角色。前一执行未确认结束时先对账。每次 reserve/begin/fallback 都检查最新有效配置与策略；无效 JSON 保留最后有效版。降低额度只暂停新启动，不强杀运行中任务。

## 4. 独立 PR 的默认推进路径

先由 Test 完成 Oracle 定义并审查，作为实际实现 subagent 的启动门禁；不同 Harness 仅在当前项目策略要求时检查。下面的 Test PR 是可执行测试的独立交付路径，不能用它尚未合入为理由阻塞已满足 Oracle 前置的实现。

1. Test 提交独立 PR，尚未实现的功能造成预期红灯，注明案例和实现依赖。
2. Develop 提交独立 PR，读取 Oracle/测试引用；有规格变化时带上对应变更和设计决定，普通修复可引用现行规格及空变更集；完成自身 CI/Review。
3. 必要时在临时验证 ref 检查确定版本的测试、实现与目标分支组合。
4. Develop 通过正常门禁后先合入 phase。
5. Test 更新到包含实现的最新 phase，运行 CI/Review/MQ 后合入。
6. 相关测试、实现和全部必需证据齐全后才形成 Candidate。

该顺序适用于实现可独立集成的任务。已有测试/契约使实现先合也无法通过时，由 Leader 调整依赖或拆出兼容前置变更；不把红灯改绿，也不默认把两个 PR 混合。两个源 PR、作者及失败证据均可追踪。

## 5. 实施顺序

| 阶段 | 工作与退出条件 |
|---|---|
| M0 | 验证实际选用 Harness 的低成本初筛和启动、等待/steer、可选 yield、项目 profile/template、GitHub Review 身份；不同 Harness 按当前策略验证 |
| M1 | CLI、SQLite、状态机、schema reader/迁移、CandidateSet/fallback、热加载、LaunchPlan/ticket、subagent 上限、项目规则、模拟 Runner、检查点 |
| M2 | MCP、当前实现/Oracle 策略所需路径、角色 Skill、Inbox；Leader 能持续协调、等待与接续 |
| M3 | 独立 Oracle、规格随实现 PR、独立 Test PR、预期失败归因、CI→Review→集成→最终源码验证→构建；Leader 完成候选交付 |
| M4 | 用户反馈先补测、批准绑定、main 晋升、同字节 Release、正式报告、迁移与远端恢复 |

用有意义的故障注入验证重复命令、抢名额、启动成功未登记、取消未确认、乱序事件、旧证据、发布成功未落库和换机缺失输入。不要为每条角色文字制造同构测试。

## 6. 保留的交付与恢复约束

- 构建源码 C、main 基线 B、晋升提交 M 分别记录，验收绑定候选文件摘要。
- 正式发布复用已验收安装文件，不重新构建、改版本号或补签名。
- 明确验收通过默认同时授权发布该候选；hold 或独立发布批准按项目策略。
- 恢复先对账远端事实，选择依赖闭合 checkpoint，允许重做不可验证的局部工作。
- 旧设备写能力不明时只读恢复，本地 epoch 不等于撤销旧 GitHub token。
- 各角色更新受影响文档，Leader 检查一致性；候选后不改变本次构建源码。

## 7. 人工配置与实现报告

系统设计 F.8 给出人工配置清单。程序准备 App manifests、安装链接、CI/保护规则与配置；已有授权范围内可代劳。账户登录/MFA、组织安装批准、可用模型和并发预算、签名身份及产品验收由有权用户参与。缺少这些条件不阻塞内核、模拟器和配置生成等独立工作。

首轮报告说明实际完成组件、调用/等待/接续路径、配置组并发计数、独立 PR 证据、通过的验收、人工待办和最近 checkpoint。不将缺少自动新 turn 接口视为整个产品失败，也不将自动填充模板视为报告已完成。

## 8. 本次 SDD 输入的实施决策

三份附件的历史参考快照位于系统设计 H，来自另一个项目。其模型、路径和模板均可替换；实际项目选择版本化 profile/template 适配器，再按维度/条目建立索引。不把旧正文直接升为运行政策，也不在数据库另存一份独立维护的规格真相源。

| 事项 | 已确定的处理 |
|---|---|
| 目录语义 | 每维度在每类目录最多一份文件；稳定条目 ID，修订另有内容版本；superseded 包括正式提出后撤销的 spike |
| 基线 | 固定 official@main，加本任务获准变更；批准与目录位置分别记录 |
| Oracle 前置 | Test Oracle 先完成；不同 Harness 仅当前项目明确要求时检查；Oracle 作者不递归套用该门禁 |
| 规格同 PR | 有规格变化时实现 PR 含对应变更；普通 fix 可用空变更集；独立 Test PR 引用同一快照；候选等待范围齐备 |
| 正式生效 | 默认 activation_ref=main；phase 内的 official 为候选未来快照，用户验收后的晋升不再改文件 |
| 规则调整 | 编码风格等留在适用 AGENTS；生命周期/硬门禁变化需受支持 profile 字段或实现变更，明确版本和影响范围 |
| 资源来源 | 只使用当前 orchestrator 和实际选择策略；不补齐旧 SDD 模型、不因历史样例不匹配阻塞 |

普通用户实施请求可以构成已确认范围内的授权，不能为了 SDD 再加一套重复批准。只有未决的实质取舍才需要澄清。跨角色/资源调整和未来根 AGENTS 的接入均保存真实来源，不修改本次用户输入快照来伪造一致。

## 9. 配置版本管理的实施边界

资源读取器首先识别源 schema，再校验和规范化。首版支持无版本的 legacy-v0 以及 `schemaVersion: 1`、`groups: {...}` 的拟定包络；旧文件可以直接使用，不需要先迁移。未知显式版本不得猜成 legacy。热加载失败保留 last-known-good 并清楚诊断，没有有效快照时只阻止相关新派发。

`schemaVersion` 决定格式解释，`configuration_revision` 标记具体配置内容，规范化语义摘要判断资源含义是否变化；它们均不等同于项目策略版本、工具发行版本或本地数据库 schema。纯格式迁移保留 option 身份并复核沿用有效计划，不重跑全部任务。

写迁移必须是显式命令，具备可审查差异、备份、内容 CAS、原子替换和回退方法。未知字段无法无损处理时拒绝写入，不默默删除；不重命名模型或猜 effort 映射。已有迁移授权可直接执行，无需新增固定人工审批。完整接口与验收见 D.10。
