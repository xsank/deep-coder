# Deep Coder for VS Code

中文编程助手。使用本机 Deep Coder 服务，通过 DeepSeek 完成计划、编辑与验收。支持任务进度、计划和工具审批、差异预览、取消以及人民币费用估算。

## 安装与升级 0.2.4

需要 VS Code 1.85 或更高版本。升级时先关闭旧版 Deep Coder 服务。请同时更新命令行程序和插件，以使用任务恢复和上下文选择。

1. 从 [GitHub Releases](https://github.com/xsank/deep-coder/releases/tag/v0.2.4) 下载同版本独立程序，或使用 Python 3.10+ 安装 [wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.4/deep_coder_cli-0.2.4-py3-none-any.whl)，执行 `python -m pip install --upgrade ./deep_coder_cli-0.2.4-py3-none-any.whl`。将 `deep-coder` 放入 PATH，也可在 `deep-coder.pythonPath` 设置**可执行程序**的完整路径。
2. 在启动 VS Code 的环境中设置 `DEEPSEEK_API_KEY`，或在用户目录 `~/.deep-coder/config.toml` 的 `[model]` 下配置 `api_key`。先运行 `deep-coder --doctor` 检查本地配置。
3. 下载 [deep-coder-0.2.4.vsix](https://github.com/xsank/deep-coder/releases/download/v0.2.4/deep-coder-0.2.4.vsix)，在 VS Code 的扩展菜单选择“从 VSIX 安装”。也可以在下载目录执行 `code --install-extension ./deep-coder-0.2.4.vsix`。
4. 重载窗口并打开可信任的项目文件夹。在 Deep Coder 侧栏输入 `/model` 确认当前路由模式及模型。若服务未连接，检查 `deep-coder --version` 是否输出 `deep-coder 0.2.4`，以及插件所用的可执行文件路径。

## 使用

输入任务后逐项确认计划和操作。支持 `/mode`、`/model`、`/review`、`/review staged`、`/cost`、`/compact`、`/clear`。在命令面板可审查 Git 改动或解释选中代码。

- 计划按依赖层级排列，同层任务可以并行。点击“↑ 依赖”跳到前置任务。执行期间显示完成数量、当前操作及依赖失败导致的阻塞。
- 在编辑器或资源管理器右键选择“Deep Coder: 将文件或选中行加入上下文”。先保存文件。服务按磁盘内容读取并把选区附加到后续模型请求。也可用 `/context add src/app.py:10-30` 或 `/context add src/app.py#Client.run`。支持 `store.go#Store.Save`、`User.java#User.load`、`client.ts#Client.fetch` 等限定名。重载方法可指定行范围。用“已选代码”检查，`/context clear` 清空。
- 批准修改计划后，允许自动读取时会优先附带用户点名的小文件或目标符号。手选代码优先。若希望每次读文件前询问，请保留默认审批策略并在用户配置的 `[agent]` 下设置 `auto_approve_reads = false`。
- “任务记录”列出最近 20 条检查点。“恢复”和“回滚”默认使用最新任务。要指定任务，在聊天框输入 `/restore ID` 或 `/rollback ID`。恢复后跳过已完成的节点。回滚需确认，限原生文件工具改动，遇到外部修改时会停止。检查点包含明文代码和对话，位于 `~/.deep-coder/checkpoints/`。

默认模式 `auto` 在本地判断复杂度，普通任务使用 Flash，复杂或敏感任务用 Pro 规划和复核。输入 `/mode economy` 限定使用 Flash，`/mode quality` 为编程任务选择 Pro，`/mode auto` 恢复自动路由。输入 `/model` 或悬停在侧栏底部查看最近的模型选择。切换只对当前连接生效，不改变工具授权。长期偏好可在用户配置 `~/.deep-coder/config.toml` 的 `[agent]` 下设置 `routing_mode = "auto"`。

### 复核与费用

使用配套的 0.2.4 CLI，在终端运行 `deep-coder stats --days 7` 查看本机最近七天的 CLI 和 IDE 任务统计。记录仅含时间、状态、策略与用量等计量信息。通过率只统计执行过独立检查的任务。任务检查点仍单独保存对话和文件内容。

配套 CLI 可在获批的编辑任务中按唯一符号预读源码。若希望逐次确认读取，可在用户配置的 `[agent]` 下设置 `auto_approve_reads = false`。命令授权规则见[用户配置](https://github.com/xsank/deep-coder/blob/main/doc/configuration.md)。

复核会合并同一任务各轮的文件改动，较大的差异会压缩并标记省略处。补做后若文件和独立检查没有新进展，模型再次要求重复补做时，任务会停止并保留未通过状态。请用 `/diff` 核对已有改动，详见[验收与恢复](https://github.com/xsank/deep-coder/blob/v0.2.4/doc/acceptance.md)。

常规任务首次补做和格式纠正使用 Flash。敏感操作仍会加强复核。在用户配置 `[agent]` 中设置 `budget_cny = 1.0` 可启用 1 元会话软预算，默认 0 表示关闭。开启后为每轮独立预留复核费用，并根据可用余额限制模型输出长度。侧栏显示费用估算和可用额度，`/cost` 可查看明细。预算不足时，已获批的计划会保留检查点，之后可以在额度充足的会话输入 `/restore ID`。实际费用以 DeepSeek 账单为准。

### 可选 DeepSeek 工具

在 `~/.deep-coder/config.toml` 顶层按需设置 `web_allowed = true` 和 `documents_allowed = true`，重启本机服务。两项默认关闭。支持自然语言任务，也可以单独使用以下命令。

- `/search 关键词`、`/images 关键词或公开图片网址`、`/fetch 网页网址`
- `/ocr docs/error.png` 逐页提取文字
- `/parse docs/spec.pdf -- 列出错误码` 根据文件回答问题。读取图表时用 `/parse --layout docs/design.pptx -- 总结架构图`

文件操作会将完整文件发送给配置的 DeepSeek 服务。请先检查内容和审批信息。文件问答会创建临时云端文件，用后请求删除。OCR 不存入 Files API。直接命令的输出保留原文，不自动加入对话历史。`/cost` 展示用量和费用估算。

### 本机服务

默认由扩展在第一个工作区目录启动本机服务，使用一次启动周期内的随机令牌。一个服务只接收一个连接。不同工作区同时使用时，请通过 `deep-coder.serverPort` 分配不同端口，默认为 9120。连接关闭会取消当前执行并清空内存中的对话，磁盘检查点保留。若 `deep-coder.autoStartServer` 关闭，可使用命令面板启动服务。连接手动启动的服务时，将相同的 `DEEP_CODER_SERVER_TOKEN` 设置到服务与 VS Code 的启动环境中。

Shell 在本机执行，批准前请阅读参数。费用为估算值。工具层的路径检查无法替代系统隔离。
