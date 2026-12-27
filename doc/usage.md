# 终端操作与选取代码

[文档目录](README.md) · [项目首页](../README.md)

## 首次使用

在可信任的 Git 仓库根目录打开终端，运行 `deep-coder`，然后输入任务。例如输入以下任务。

```text
先阅读登录模块和现有测试，修复用户名首尾空格导致的登录失败，补充回归测试。
```

1. 查看计划与任务依赖。输入 `y` 同意、`e` 提出修改意见、`n` 拒绝，回车默认拒绝。后续计划需要再次同意。
2. 确认每次写入或命令的参数。只有明确同意才执行。拒绝会停止对应任务，已完成的修改继续保留。
3. 检查验收结果。未设置独立验收命令时，系统会标明模型复核的局限。用 `/diff` 和 `git diff` 检查修改，用 `/test` 补跑测试。
4. `Ctrl+C` 中断生成，在提示符下连按两次退出。`Esc` 后按回车插入换行。

| 常用命令 | 功能 |
|---|---|
| `/review [文件或 staged]`、`/explain [文件:行号]` | 审查改动、解释代码 |
| `/test [命令]`、`/fix <报错>`、`/think <问题>` | 运行测试、修复错误、讨论方案 |
| `/commit [提示]`、`/pr [基础分支]` | 确认后提交暂存内容、生成 PR 文案 |
| `/mode`、`/mode economy` | 查看模式，或在当前会话切换模式 |
| `/cost`、`/model`、`/config` | 查看人民币费用估算、最近一次任务用到的模型和生效配置 |
| `/diff`、`/undo`、`/init` | 查看文件工具累计差异、逐次撤销、生成 CODER.md |
| `/checkpoints`、`/restore [ID]`、`/rollback [ID]` | 列出工作区最近 20 条任务、从断点继续、确认后回滚整次任务的文件修改 |
| `/context add 路径`、`/context list`、`/context remove 路径`、`/context clear` | 添加、查看、移除或清空选中的代码 |
| `/save [名称]`、`/resume [名称]`、`/compact`、`/clear` | 保存、恢复、压缩对话，或清空对话和撤销记录 |
| `/remember <内容>`、`/memory` | 保存和管理记忆 |
| `! git status`、`/help`、`/exit` | 直接执行命令、帮助、退出 |

## 选择代码上下文

```text
/context add src/app.py:20-55
/context add deep_coder/agent/task.py#Plan.get_ready_tasks
/context add storage/store.go#Store.Save
/context add src/User.java#User.load
/context add src/client.ts#Client.fetch
/context add README.md
/context list
/context remove README.md
/context clear
```

选区会按磁盘当前内容加入后续规划与执行请求，直到移除或清空。行号从 1 开始，包含结束行。支持 Python 定义、Go 函数和接收者方法、Java 类型和方法、TypeScript/TSX 的类、方法、函数和箭头函数。多个同名定义请用行范围。最多 6 段，单文件不超过 256 KiB，每段最多约 3000 字符，合计最多 6500 字符。请确认片段适合发送给模型。

常规规划使用 Repository Map。Python 使用 AST，Go、Java、TypeScript 等语言在本地扫描声明、方法归属、代码块范围和导入关系。完整路径、限定符号名和直接导入关系优先，也支持按驼峰和下划线拆词查找。轻量索引无需语言服务器，复杂泛型、别名、动态导入等可能遗漏，无法进行编译器级类型推断。可改用文件行范围。

Git 仓库从已跟踪及未忽略文件中选取，跳过受保护路径和链接。会话内按文件状态增量解析，最多索引 1000 个文件、12 MiB 源码。首轮地图最多 1800 字符，同一查询再次规划时最多 900 字符。

### 编辑前会发送哪些源码

在批准修改计划后，如果允许自动读取、已启用 `read_file` 且没有手选片段，Worker 会尝试附带用户点名的目标源码。小文件或唯一命中的符号最多 1600 字符，过长的符号只提示位置。可在 `[agent]` 下设置 `auto_approve_reads = false` 关闭自动附带，模型读文件时再询问。手选代码仍按上述规则发送。

修改任务默认读取长文件时保留相关片段和原始行号，超过 8000 字符时注明压缩。指定 `offset` 或 `limit` 可以按行补读。修改仍需精确匹配，匹配失败时会提示可能的行号。压缩只作用于模型请求，保留检查点、撤销记录和本地对话。

关于命令审批、检查失败和恢复工作区，请参阅[任务验收、恢复与回滚](acceptance.md)。
