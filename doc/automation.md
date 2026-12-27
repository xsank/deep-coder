# 自动化执行与报告

[文档目录](README.md) · [项目首页](../README.md)

`exec` 每次启动一个任务，不读取交互输入，自动接受计划。默认只允许配置已授权的读取操作。以下示例会请求模型并产生费用，在可信工作区运行。

```bash
deep-coder exec "修复 sample.py 中的减法错误" --mode auto --budget 0.50 \
  --timeout 300 --allow-write --verify "python -m unittest -q" --output json

# 恢复同一目录下的未完成任务，重新指定本次授权和预算
deep-coder exec --resume 0123456789ab --allow-write --verify "python -m unittest -q"
```

- `--allow-write` 允许原生文件工具写入、删除和移动。`--verify` 只授权指定验收命令，不能授予 Worker 任意 Shell 权限。`--allow-shell` 会允许模型自行选择命令，以本机用户权限运行，可改动工作区以外的内容。没有隔离环境时请谨慎开启。
- 无交互模式关闭联网搜索、文件上传和原生 Git 写操作，不继承全局 `auto` 自动授权。已禁用的 Shell 和强制逐次审批策略仍生效。启用的全局 `verify_command` 也需要授权，可用 `--verify` 为本次任务指定命令。
- `exec` 忽略交互式 `[shell_rules].allow`。命中 `ask` 的模型命令即使有 `--allow-shell` 也无法获得逐次确认，会被拒绝。`--verify` 可单独授权这一条验收命令。`deny` 始终生效，详见[命令规则](configuration.md)。
- `--budget` 为单次执行的人民币软上限，有全局预算时取较小值。`--timeout` 默认为 300 秒。已获批计划会保存检查点。恢复已完成记录时 `cached=true`，默认只显示历史结果。若显式传入 `--verify`，将重新执行该命令并返回本次检查结果。两种情况都不调用模型。无法确认副作用的任务需手工核对。
- `--output json` 将单个 JSON 对象写入标准输出。`reported` 表示 Agent 报告完成，`verified` 表示独立命令的结果，未检查时为 `null`。仅模型复核时返回 5。`changes` 只覆盖原生文件工具。`checkpoint_id` 在生成计划前可能为空。
- `failure_code` 记录本次失败类别。`task_outcomes` 给出每轮子任务状态和前序证据复用方式，`merged_tasks` 统计审批前合并的重复编辑。`stats --format json` 可按 `failure_reasons` 汇总带分类的记录。
- `approval_pending` 表示等待重新确认写入，`denied` 表示未获授权。`invalid_review` 表示复核缺少有效结论，此时请结合 `changes` 和 `checkpoint_id` 核对已有改动。轮次中的 `review_issue` 和 `repair_issue` 分别记录首次复核和格式纠正的异常，取值为 `empty_response`、`invalid_json` 或 `invalid_schema`，不含原始响应。
- `rounds` 提供每轮执行与文件校验的错误码、工具失败分类计数和净变化文件数。可用 `rounds[0].file_issue` 查看首轮问题，即使后续补做出现了不同的错误。
- 0.2.5 生成任务遇到截断时，已结算的执行轮次会提供 `truncations` 次数。`output_truncated` 表示输出超长，`incomplete_draft` 表示分段未完成，`path_mismatch` 表示目标路径不符，`snapshot_conflict` 表示文件版本冲突，`invalid_artifact` 表示结构检查失败。预算暂停仍为 `budget`。用 `exec --resume <ID> --allow-write` 恢复需要写入的草稿。SVG 结构检查不会自行将 `verified` 设为真。
- `followups` 列出各轮补做请求的原因分类、运行时问题、进展与决定。没有补做请求时返回空数组。具体取值见[任务验收](acceptance.md)。`message` 和 `changes` 可能包含任务内容和文件名，分享前请检查。

| 退出码 | 含义 |
|---|---|
| 0 | Agent 报告完成且通过独立验收 |
| 1 / 2 | 执行异常 / 参数或配置错误 |
| 3 / 4 | 预算不足 / 超时 |
| 5 / 6 | 未通过或无法确认 / 需要人工授权 |
| 130 | 用户中断 |

## 汇总本机用量

```bash
deep-coder stats
deep-coder stats --days 7 --format json
deep-coder stats --format markdown
```

本机统计覆盖终端、`exec` 与 IDE 的普通对话任务及重新执行的恢复任务。每次调用独立计量，已完成记录的重复加载不计数。单独执行的斜杠工具命令不计入。记录位于 `~/.deep-coder/executions.jsonl`，不写入任务文本、密钥或文件内容。任务检查点另外保存明文数据。通过率的分母为已独立判分的调用，完整交付率的分母为全部调用。未知价格和没有样本的比率用 `null` 或 `—` 表示。

要比较策略、复算逐题报告或恢复付费批次，请参阅[开发与评测](benchmark.md)。
