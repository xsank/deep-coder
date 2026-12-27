# 配置、路由与预算

[文档目录](README.md) · [项目首页](../README.md)

用户级配置保存在 `~/.deep-coder/config.toml`。顶层开关放在 TOML 的第一个分节之前。下方配置以默认值为例。

```toml
shell_allowed = true
web_allowed = false
documents_allowed = false
approval_policy = "on-request"

[model]
base_url = "https://api.deepseek.com"
pro_model = "deepseek-v4-pro"
flash_model = "deepseek-flash"
max_tokens = 16384
# api_key = "仅写在本机，优先使用环境变量"

[agent]
routing_mode = "auto"
max_workers = 5
worker_timeout = 120
max_iterations = 3
auto_approve_reads = true
verify_command = ""
budget_cny = 0
off_peak_dates = []
```

- 路由优先级从高到低为会话内 `/mode`、启动参数 `--mode`、环境变量 `DEEP_CODER_MODE` 和用户配置 `[agent].routing_mode`。项目配置无法切换路由模式。
- 默认审批策略 `on-request` 自动放行普通只读工具。`always` 和兼容值 `none` 要求逐项确认。`auto` 自动放行已启用的工具，仅适用于受控环境。交互式计划审批仍保留。
- `shell_allowed = false` 禁用模型 Shell 工具、`!`、`/test` 和独立验收命令。Git 工具独立存在。模型调用 `git_commit` 并设置 `all=true` 时只暂存当前目录已跟踪的修改。提交会包含索引中已有的暂存内容。`web_allowed = true` 开启 [DeepSeek 搜索](https://api-docs.deepseek.com/zh-cn/api/search/) 和[抓取](https://api-docs.deepseek.com/zh-cn/api/fetch/)，查询或网址会发送给配置的服务。
- 例如可设置 `verify_command = "python -m pytest -q"`。对每轮执行成功的计划单独运行，包含分析任务。请按当前仓库选择命令。命令被拒、失败或缺少退出码时不能通过验收。
- 项目级 `.deep-coder/config.toml` 可配置并发、超时、迭代次数、上下文及部分模型参数，兼容旧的项目密钥。它不能更换服务地址、模型、预算、验收命令或放宽用户权限。旧项目中的这些设置请迁移到用户级配置。
- 环境变量 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_PRO_MODEL`、`DEEPSEEK_FLASH_MODEL` 最后生效。自定义地址会收到 API Key、对话和相关代码，务必确认其可信。
- `budget_cny` 为单会话人民币软预算，默认 0 表示关闭。设置后 CLI 和 VS Code 可通过 `/cost` 查看已用费用、当前可用额度、复核预留与在途请求估算。`/clear` 不重置已用费用。优先使用 API 返回的用量，流式响应缺失用量时按内容估算。自定义未知模型单列未计价，启用预算时会阻止未知价格的调用。
- [人民币费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)按 2026-12-27 的官方文档实现。按请求记账时的北京时间计算，工作日 09–12 时和 14–18 时为峰时，其余时间半价。额外的法定节假日通过 `off_peak_dates` 配置，例如 `["2027-01-01"]`。命中缓存单独计价，工具费用见[搜索与文件处理](tools.md)。中断、计费时点和价格变化可能造成偏差，以平台账单为准。

## 按命令设置审批

可选。默认三张列表均为空。仅在用户级 `~/.deep-coder/config.toml` 增加以下分节，项目配置不能添加或覆盖规则。

```toml
[shell_rules]
allow = ["git status --short"]
ask = ["npm *"]
deny = ["git push *"]
```

- 优先级为 `deny`、`ask`、`allow`，未命中时沿用 `approval_policy`。`shell_allowed = false` 始终禁用 Shell。`always` 和 `none` 仍要求逐次确认，恢复任务的模型命令仍需确认。
- `allow` 仅在工作区根目录逐字匹配完整的简单命令。不能写通配符、引号、重定向、管道或组合命令。加参数、改变空格或切换目录后不会命中这条放行规则。放行只减少工具询问，交互式计划仍需批准。
- `ask` 和 `deny` 区分大小写，匹配合并空白后的整行，支持 `*` 等通配符。`git push *` 也匹配 `git push`。`ask` 即使在 `auto` 下也会询问。`deny` 同时适用于模型 Shell、独立验收、手动 `!` 和 `/test`。
- 规则只匹配命令文本，无法分析脚本内部、子进程或等价写法。原生 Git 工具单独审批。仅在可信项目放行已核实的命令。无交互任务的授权见[自动化执行](automation.md)。

## 给最终复核留出预算

在 `~/.deep-coder/config.toml` 的 `[agent]` 下设置 `budget_cny = 1.0`，即可为整个会话设置 1 元软预算。项目配置不能覆盖此值。

1. 规划前按复核模型、用户请求、项目说明和当前费率预估复核费用。每轮执行前按任务数量和复核模型重新计算，同一轮并行任务共享一份预留。预留金额不计入已用费用。
2. 调用模型前按输入缓存未命中估算费用，扣除复核预留、未知文档页数和并发在途占用后，限制单次输出长度。剩余额度不足时会等待在途请求释放占用，或暂停任务。搜索、抓取、OCR 和文件上传也检查可用额度。
3. 进入复核时释放该轮预留，使用实际复核输入重新计算可用输出。任务中断、取消或提前结束后也会释放。输出截断、缺少修改证据、检查失败都不能通过验收。已获批任务因预算暂停时，可在额度充足的会话中使用 `/restore ID` 继续。

预留是估算值。超长工具结果、文件解析、计费时段变化和未返回的用量仍可能使实际支出产生偏差。预算不足时可能在生成完整结果前停止，预留也无法保证复核一定能完成。

0.2.5 在有软预算的常规请求中，若当前模型生成 2,048 个 Token 的估算成本大于可用余额的四分之一，可在官方接口的规划、复核阶段关闭思考模式，并按最多 768 个输出 Token 估算预留。实际请求仍重新核算，不以预留作为输出上限。是否值得升级模型仍按完整复核额度判断，敏感请求保留原策略。

## 自适应模型路由

直接启动 `deep-coder` 即使用 `auto`。分类采用本地规则，按请求选择模型，不额外调用分类模型。

| 模式 | 适用情况 | 规划、执行和复核 |
|---|---|---|
| `auto` | 日常开发 | 普通任务用 Flash。登录、权限、迁移、架构、重构等任务用 Pro 规划和复核，Flash 执行。 |
| `economy` | 控制费用 | 只用 Flash，包括重试和复核。仍可使用本地生成的简单计划。 |
| `quality` | 优先保证复杂编程任务的质量 | 使用 Pro 规划、执行和复核。简短问候、历史压缩、提交信息、记忆分类及文档问答等辅助调用仍用 Flash。 |

```bash
deep-coder --mode economy
```

在终端或 VS Code 聊天框输入 `/mode quality` 切换到质量优先，输入 `/mode auto` 恢复自动选择。`/model` 显示当前配置和最近一次任务的模型选择，`/cost` 显示累计费用。VS Code 侧栏底部可悬停查看完整路径。断开连接会恢复服务启动时的模式。

- 明确的只读查询、单次搜索、OCR 和单文件定向修改可由本地直接生成待审批计划。例如“把 src/app.py 的超时改为 30”。单文件修改只允许读取和编辑目标文件。只读任务需要工具成功返回。修改任务必须有真实差异，且配置的 `verify_command` 成功后才可省略模型复核。请确保该命令覆盖目标行为。
- `auto` 还可将[范围明确的跨文件改名](acceptance.md#跨文件改名如何执行)作为单个任务本地规划。每个编辑目标都列入审批范围，保留独立模型复核。
- `auto` 和 `economy` 支持[本地文件信息查询](task-execution.md)，例如“report.csv 保存在哪儿了”。已配置的独立检查与读取授权仍然生效。
- 模型复核使用 [DeepSeek JSON Output](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)，一次返回最终报告或包含原因和任务依赖的补做计划。空报告、无效计划、未解决的工具错误或缺少实际修改证据均无法通过。补做仍需计划审批。
- `auto` 下，常规任务的计划格式纠正、安全重试、验收格式纠正和第一次补做使用 Flash。连续两轮要求补做时，先检查[是否还有新的修改或检查结果](acceptance.md)。仍需补做且剩余额度能覆盖 Pro 执行和复核的预估费用时，才升级这两个阶段。未设置预算时不做额度限制。
- 计划达到五项任务、涉及敏感操作或执行时发现敏感路径，会加强复核。敏感任务不会为省钱而降低复核要求。必跑检查失败时，预算充足可由 Pro 复核，仍须通过检查才能报告完成。已经尝试写入、发起外部请求或遇到拒绝的失败任务不会自动重放。
- 对常规改名任务，规划器单独提到“删除旧导出”时默认继续使用 Flash。用户原始请求、文件删除工具、敏感路径和实际命令仍按原风险规则判断。
- 路由可能误判。涉及关键操作时可提前切换到 `quality`。路由模式与 `approval_policy` 分开设置，切换不改变审批、工具开关和会话软预算。`/search`、`/ocr` 等直接命令按各自接口执行，外部工具费用另计。
