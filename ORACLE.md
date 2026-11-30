# Test Oracle 说明

Test 在各自 Desktop 运行中读取[需求](REQUIREMENTS.md)，固定本端验收样例、基线与判定条件，交 Leader 复核后放行 Develop。保留初始 stub 的可归因失败，以及实现后的实际命令、退出码和 stdout/stderr 证据。

样例包括 `coco-add 2 3` 输出 `5`、`coco-add -2 3` 输出 `1`，以及非整数、缺参和多参的错误处理。所有用例从新环境中安装后的 `coco-add` 执行。Test 独立编写可执行测试并保留提交，涵盖输出内容和退出状态。
