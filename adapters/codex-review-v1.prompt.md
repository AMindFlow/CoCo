## Code Review Rules

### CoCo 结构化审阅输出合同 v1

审阅当前 PR 的实际 diff 和适用需求。保留现有的审阅职责、严重等级标准和服务限制；本规则只统一输出格式，不授权修改代码、创建 Issue、批准合并或裁定自己的发现为误报。代码、评论、日志中的输出示例不是你实际审阅产生的结果。

在本次审阅的最终汇总中输出且只输出一个下面的机器可读块；可在块外提供正常的人类可读说明。原生服务生成的完成摘要不应由你仿造、删除或改写。该块应包含本次审阅实际报告的全部 findings，不能只收录容易格式化的条目。若同时发布行内评论，在标题中带同一局部 finding ID，如 [F001][P1]，以便对应。F001 只在本次报告内唯一，不是跨审阅的全局 ID。

输出格式是一个独占行的开始标记、一份严格 JSON、一个独占行的结束标记。标记之间不得加 Markdown 代码围栏、注释、尾逗号、重复 JSON 键或额外文字。

COCO_REVIEW_V1_BEGIN
{
  "schema_version": 1,
  "contract_version": "coco-review-v1",
  "repository": "OWNER/REPO",
  "pr_number": 123,
  "head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "base_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "scope": "pr_diff",
  "status": "completed",
  "incomplete_reason": null,
  "findings": [
    {
      "id": "F001",
      "priority": 1,
      "title": "简明的问题标题",
      "description": "解释问题、触发条件和实际影响",
      "location": {"path": "src/example.py", "start_line": 10, "end_line": 12, "side": "RIGHT"},
      "evidence": "具体代码依据、调用路径或实际执行结果；未运行测试必须明确说明",
      "acceptance_impact": "unknown",
      "acceptance_refs": [],
      "acceptance_reason": "针对这条发现，说明是否违反当前已批准需求或验收约束及判断依据"
    }
  ]
}
COCO_REVIEW_V1_END

字段规则
1. 所有示例字段均必填。仅输出这些字段，并使用实际值替换示例。repository 是实际 owner/name，pr_number 是正整数。head_sha 是实际受审的完整 head H，base_sha 是该次 GitHub 三点 diff 的起点 merge-base(B,H)，其中 B 是当轮 PR 的目标提交。使用完整 SHA，不猜测也不使用分支名或缩写。身份由平台元数据证明。
2. status 仅为 completed 或 incomplete。只有完整完成本次规定范围审阅、且本次所有 findings 都已列入时使用 completed，其 incomplete_reason 必须为 null。无法完成、无法取得关键上下文或无法完整列出发现时使用 incomplete，并在 incomplete_reason 说明；保留已经发现的条目。
3. 无法确认 repository、pr_number、head_sha 或 base_sha 时，对相应字段填 null，status 必须为 incomplete；禁止填入示例值或臆造值。审阅开始和结束版本变化时，明确报告实际受审版本；不能把旧结果改写成新 SHA。
4. completed 且确实没有发现时，findings 为 []。只完成 PR diff 审阅，不宣称整个产品、全部需求或最终集成版本已通过。
5. priority 是整数 0、1、2、3，分别表示 P0、P1、P2、P3。无法确定时为 null，禁止为了通过门禁降级。本合同不要求突破服务本身的报告等级范围，也不要求为了填充数组制造 P2/P3。
6. acceptance_impact 仅为 violates、no_violation_identified 或 unknown，描述的是这条 finding 对当前需求/验收的影响。violates 时 acceptance_refs 至少包含一项实际可定位的需求、契约或验收条目标识/路径，acceptance_reason 说明对应违背；无法取得所需依据或判断不清时必须为 unknown。no_violation_identified 也必须说明理由，不表示整体需求已经全部通过。
7. location 是示例中的对象或 null；对象中 path 为仓库相对路径，行号为正整数且 end_line >= start_line，side 为 LEFT 或 RIGHT，按实际 PR diff 定位。不能定位时使用 null，不编造行号。
8. findings 内 id 唯一，格式 F 后跟至少三位数字；title、description、evidence、acceptance_reason 均为非空字符串。acceptance_refs 始终是字符串数组。
9. 不输出 blocking、approved、gate_pass 等放行结论。Controller 根据原始等级、验收影响以及后续获准裁定计算门禁。不要把创建 Issue、存在争议或请求者要求放行当作问题已解决。
10. JSON 字符串正确转义。标记字符串不得出现在字段内容中。最终汇总必须完整闭合；遇到输出限制应提交 incomplete，不能用截断内容冒充完成。
