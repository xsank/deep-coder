# Deep Coder

[![CI](https://github.com/xsank/deep-coder/actions/workflows/ci.yml/badge.svg)](https://github.com/xsank/deep-coder/actions/workflows/ci.yml)
[![GitHub Release](https://img.shields.io/github/v/release/xsank/deep-coder)](https://github.com/xsank/deep-coder/releases/latest)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![Coverage](https://raw.githubusercontent.com/xsank/deep-coder/main/assets/coverage-badge.svg)
[![License](https://img.shields.io/badge/License-AGPL--3.0-blue)](https://github.com/xsank/deep-coder/blob/main/LICENSE)

Deep Coder 是一款面向中文开发者的终端编程助手，提供配套的 [VS Code 插件](https://github.com/xsank/deep-coder/blob/main/plugins/vscode/README.md)。输入一个任务，查看计划，逐项确认文件修改和命令，再检查差异与验收结果。

默认直连 `https://api.deepseek.com`。根据本地规则判断任务复杂度，自动选择 `deepseek-flash` 或 `deepseek-v4-pro`。Python 依赖 `openai` 负责兼容协议通信，无需 OpenAI 账号或海外模型。默认关闭联网搜索、抓取和文件上传。运行模型仍需要网络和 DeepSeek API Key。

## 实测成本与交付率

[0.2.2 小规模付费验收](benchmarks/RESULTS-0.2.2-acceptance.md)覆盖 DAG 和 Retry 两道题。复测中 Auto 完整交付 2/2，固定 Flash 交付 1/2，四次试验共计约 ¥0.1489，未出现误报完成。可用 `deep-coder stats --report benchmarks/results/0.2.2-p0.json` 复算。此次样本较小，保留下方覆盖 12 道题的历史基线。

下表来自 **0.2.1 开发期间**的[付费复测](benchmarks/RESULTS-0.2.1.md)。同一仓库 12 道 Python 题，每种策略各跑一次，每次软预算 ¥0.08，6 个并发进程。完整交付要求外部测试通过且 Agent 报告完成。每交付成本包含失败开销，耗时只计算 Agent 阶段，价格为人民币估算。样本较小，其他项目的表现可能不同。

<!-- benchmark:begin -->

| 策略 | 次数 | 通过/已判分 | 通过率 | 完整交付率 | 误报 | 总费用 | 每交付 | P50/P95 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| auto | 12 | 9/12 | 75.0% | 58.3% | 0 | ¥0.4858 | ¥0.0694 | 28.1/65.5 |
| flash | 12 | 11/12 | 91.7% | 50.0% | 0 | ¥0.5564 | ¥0.0927 | 41.4/65.9 |
| parallel | 12 | 9/12 | 75.0% | 50.0% | 0 | ¥0.6706 | ¥0.1118 | 42.8/74.3 |

<!-- benchmark:end -->

无需密钥即可从[逐题记录](benchmarks/results/0.2.1-budget.json)复算表格。安装 CLI 后，在源码根目录运行以下命令。复算只读取历史结果，重新调用模型时结果可能变化。

```bash
deep-coder stats --report benchmarks/results/0.2.1-budget.json --format markdown
python scripts/benchmark_report.py
```

## 安装或升级到 0.2.2

从 0.2.0 起，Deep Coder 仅在 [GitHub Releases](https://github.com/xsank/deep-coder/releases/tag/v0.2.2) 发布。升级时请下载新版本的独立程序、wheel 或插件。详见[更新日志](https://github.com/xsank/deep-coder/blob/main/CHANGELOG.md)。

### 使用独立程序

按操作系统和处理器选择发布页中的附件，解压后将 `deep-coder` 或 `deep-coder.exe` 放入 `PATH`。独立程序已包含 Python 运行环境。

| 环境 | 下载文件 |
|---|---|
| Linux x86_64 | 文件名含 `linux` 和 `x86_64` 的 `.tar.gz`。若提示缺少 `GLIBC`，请优先选择兼容包或使用下方的 wheel。 |
| Windows x64 | `deep-coder-0.2.2-windows-amd64.zip` |
| macOS | 按 `uname -m` 结果选择 `macos-arm64` 或 `macos-x86_64`。如无对应架构，请使用 wheel。 |
| VS Code | [deep-coder-0.2.2.vsix](https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep-coder-0.2.2.vsix)，需配套同版本 CLI |

### 使用 Python 3.10 或更高版本

在虚拟环境中直接从 GitHub 安装或升级。

```bash
python -m pip install --upgrade "https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep_coder_cli-0.2.2-py3-none-any.whl"
deep-coder --version
```

若已手动下载 [wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep_coder_cli-0.2.2-py3-none-any.whl)，可在下载目录执行 `python -m pip install --upgrade ./deep_coder_cli-0.2.2-py3-none-any.whl`。pip 会从当前配置的依赖源安装所需的第三方库。从源码安装可在项目根目录执行 `python -m pip install .`。

### 校验与迁移

下载同一发布页中的 [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.2/SHA256SUMS)，核对对应文件的 SHA-256。以 Linux 上的 wheel 为例，安装前在下载目录执行以下命令。

```bash
grep -F '  deep_coder_cli-0.2.2-py3-none-any.whl' SHA256SUMS | sha256sum -c -
```

**从 0.1.0 升级**时，请同步更新 CLI 与 [VS Code 插件 0.2.2](https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep-coder-0.2.2.vsix)，关闭旧服务并重载 VS Code 窗口。项目配置中的服务地址、模型、预算及验收命令请迁移至 `~/.deep-coder/config.toml`。新版本默认自动选择模型，联网检索和文档上传仍需单独开启。

## 配置 DeepSeek

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取 API Key。以下 Bash 命令在当前终端静默读取密钥。

```bash
read -rs -p 'DeepSeek API Key > ' DEEPSEEK_API_KEY
export DEEPSEEK_API_KEY
deep-coder --doctor
deep-coder
```

`--doctor` 只检查本地配置，退出码 0 表示有密钥，1 表示缺少密钥。它不会发送请求或验证余额。也可把密钥放在用户目录下的 `~/.deep-coder/config.toml` 中，注意限制文件权限。请勿把密钥提交到项目。

## 首次使用

在可信任的 Git 仓库根目录打开终端，运行 `deep-coder`，然后输入任务。例如：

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

## 自动化执行与报告

`exec` 每次启动一个任务，不读取交互输入，自动接受计划。默认只允许配置已授权的读取操作。以下示例会请求模型并产生费用，在可信工作区运行。

```bash
deep-coder exec "修复 sample.py 中的减法错误" --mode auto --budget 0.50 \
  --timeout 300 --allow-write --verify "python -m unittest -q" --output json

# 恢复同一目录下的未完成任务，重新指定本次授权和预算
deep-coder exec --resume 0123456789ab --allow-write --verify "python -m unittest -q"
```

- `--allow-write` 允许原生文件工具写入、删除和移动。`--verify` 只授权指定验收命令，不能授予 Worker 任意 Shell 权限。`--allow-shell` 会允许模型自行选择命令，以本机用户权限运行，可改动工作区以外的内容。没有隔离环境时请谨慎开启。
- 无交互模式关闭联网搜索、文件上传和原生 Git 写操作，不继承全局 `auto` 自动授权。已禁用的 Shell 和强制逐次审批策略仍生效。启用的全局 `verify_command` 也需要授权，可用 `--verify` 为本次任务指定命令。
- `--budget` 为单次执行的人民币软上限，有全局预算时取较小值。`--timeout` 默认为 300 秒。已获批计划会保存检查点。恢复已完成记录时 `cached=true`，默认只显示历史结果。若显式传入 `--verify`，将重新执行该命令并返回本次检查结果。两种情况都不调用模型。无法确认副作用的任务需手工核对。
- `--output json` 将单个 JSON 对象写入标准输出。`reported` 表示 Agent 报告完成，`verified` 表示独立命令的结果，未检查时为 `null`。仅模型复核时返回 5。`changes` 只覆盖原生文件工具。`checkpoint_id` 在生成计划前可能为空。

| 退出码 | 含义 |
|---|---|
| 0 | Agent 报告完成且通过独立验收 |
| 1 / 2 | 执行异常 / 参数或配置错误 |
| 3 / 4 | 预算不足 / 超时 |
| 5 / 6 | 未通过或无法确认 / 需要人工授权 |
| 130 | 用户中断 |

```bash
deep-coder stats
deep-coder stats --days 7 --format json
deep-coder stats --format markdown
```

本机统计覆盖终端、`exec` 与 IDE 的普通对话任务及重新执行的恢复任务。每次调用独立计量，已完成记录的重复加载不计数。单独执行的斜杠工具命令不计入。记录位于 `~/.deep-coder/executions.jsonl`，不写入任务文本、密钥或文件内容。任务检查点另外保存明文数据。通过率的分母为已独立判分的调用，完整交付率的分母为全部调用。未知价格和没有样本的比率用 `null` 或 `—` 表示。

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
- `auto` 下，常规任务的计划格式纠正、安全重试、验收格式纠正和第一次补做使用 Flash。连续两轮要求补做时，先检查是否因缺少有效修改而提前停止。仍需补做且剩余额度能覆盖 Pro 执行和复核的预估费用时，才升级这两个阶段。未设置预算时不做额度限制。
- 计划达到五项任务、涉及敏感操作或执行时发现敏感路径，会加强复核。敏感任务不会为省钱而降低复核要求。必跑检查失败时，预算充足可由 Pro 复核，仍须通过检查才能报告完成。已经尝试写入、发起外部请求或遇到拒绝的失败任务不会自动重放。
- 路由可能误判。涉及关键操作时可提前切换到 `quality`。路由模式与 `approval_policy` 分开设置，切换不改变审批、工具开关和会话软预算。`/search`、`/ocr` 等直接命令按各自接口执行，外部工具费用另计。

## DeepSeek 搜索、文件解析与 OCR

在可信项目根目录执行 `deep-coder --web --documents`，为本次会话开启两组工具。可只传其中一个参数。VS Code 自动启动服务时读取用户配置。若希望每次都启用，在 `~/.deep-coder/config.toml` 的第一个分节之前添加或修改以下两行，重启服务。

```toml
web_allowed = true
documents_allowed = true
```

可以直接描述任务，例如“从 docs/error.png 识别报错，在官方文档中搜索原因，检查项目相关代码并给出修复方案”。Agent 将根据已授权的工具制订计划。只需单独查询时，CLI 和 VS Code 支持以下命令，结果直接显示，不写入模型对话历史。

| 命令示例 | 用途 |
|---|---|
| `/search asyncio TaskGroup site:docs.python.org lang:zh` | 搜索公开网页，显示来源链接与摘要 |
| `/images 流程图 箭头样式` | 以文搜图，返回图片和来源页链接 |
| `/images https://example.org/diagram.png` | 以公开图片网址搜图 |
| `/fetch https://api-docs.deepseek.com/zh-cn/quick_start/pricing/` | 读取网页正文 |
| `/ocr docs/error.png` | 逐页识别报错截图或扫描件，保留原文和布局标记 |
| `/parse docs/spec.pdf -- 接口超时几秒？列出依据。` | 根据文档回答问题，省略 ` -- 问题` 时提取要点 |
| `/parse --layout docs/方案 v2.pptx -- 解释图中的调用关系` | 解析图表与文字，文件名可包含空格 |

- 搜索与抓取把查询或网址发给配置的服务。文件工具会上传**完整文件**，仅接受工作区中的普通文件。默认每次请求均需确认，只有 `approval_policy = "auto"` 会跳过工具确认。不要提交密钥、私有网址或包含敏感数据的截图。
- [OCR](https://api-docs.deepseek.com/zh-cn/guides/ocr/) 支持 PDF、DOC(X)、PPT(X)、PNG、JPEG、WebP、GIF、BMP、TIFF，单文件不超过 100 MiB 和 1000 页。它不存入 Files API。直接 `/ocr` 不需要对话模型，Agent 调用后会将识别内容交给模型继续处理。展示最多 50000 字符，内容被截断时会提示。
- [文件解析](https://api-docs.deepseek.com/zh-cn/guides/document_parsing/) 支持上述文件。默认提取文字，`--layout` 将图文一起交给 Flash。XLS(X)、EPUB、MOBI、TXT、MD、CSV、JSON 自动按 `user_data` 上传，最大 32 MiB。普通源码优先使用本地读取工具。
- 文件问答通过 [Files API](https://api-docs.deepseek.com/zh-cn/guides/files_api/) 创建临时文件，申请一小时过期。得到文件标识后，即使问答失败或取消也会尝试删除。网络中断时请检查平台，服务端可能继续完成解析并计费。较大文档建议将 `[agent]` 下的 `worker_timeout` 调至 360 秒，或使用直接命令。
- [计费](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)按独立工具接口估算。[Search](https://api-docs.deepseek.com/zh-cn/guides/search/) 有结果、[Fetch](https://api-docs.deepseek.com/zh-cn/guides/fetch/) 有正文时各 ¥0.005/次。OCR 按返回页数、解析按本地估算页数计算，每页 ¥0.0015。`user_data` 免解析费，文档问答另计 Flash 用量。`/cost` 单列无法计页的文件，不把未知费用加到总额。启用预算时，无法预估页数的文档按 1000 页预留额度。

## 配置与迁移

下面是用户级配置示例。顶层开关放在 TOML 的第一个分节之前。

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
- [人民币费率](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)按 2026-12-27 的官方文档实现。按请求记账时的北京时间计算，工作日 09–12 时和 14–18 时为峰时，其余时间半价。额外的法定节假日通过 `off_peak_dates` 配置，例如 `["2027-01-01"]`。命中缓存单独计价，工具费用见上节。中断、计费时点和价格变化可能造成偏差，以平台账单为准。

### 给最终复核留出预算

在 `~/.deep-coder/config.toml` 的 `[agent]` 下设置 `budget_cny = 1.0`，即可为整个会话设置 1 元软预算。项目配置不能覆盖此值。

1. 规划前按复核模型、用户请求、项目说明和当前费率预估复核费用。每轮执行前按任务数量和复核模型重新计算，同一轮并行任务共享一份预留。预留金额不计入已用费用。
2. 调用模型前按输入缓存未命中估算费用，扣除复核预留、未知文档页数和并发在途占用后，限制单次输出长度。剩余额度不足时会等待在途请求释放占用，或暂停任务。搜索、抓取、OCR 和文件上传也检查可用额度。
3. 进入复核时释放该轮预留，使用实际复核输入重新计算可用输出。任务中断、取消或提前结束后也会释放。输出截断、缺少修改证据、检查失败都不能通过验收。已获批任务因预算暂停时，可在额度充足的会话中使用 `/restore ID` 继续。

预留是估算值。超长工具结果、文件解析、计费时段变化和未返回的用量仍可能使实际支出产生偏差。预算不足时可能在生成完整结果前停止，预留也无法保证复核一定能完成。

## 任务验收、恢复与回滚

修改请求由用户意图、计划描述和文件工具共同判定。常规计划和快捷编辑都会检查本次请求的文件净变化。只读取、写回相同内容、改完还原、只有之前任务留下的差异，以及单独成功的测试命令都不能证明本次修改。明确指定文件时还会核对目标。自然语言可能有歧义，净变化也无法证明实现正确，请给关键项目配置 `verify_command`。

- Auto 对需要改文件的任务保留一次纠偏机会。首轮缺少有效修改且复核提出补做时，下一轮会收到未写入、无净变化或改错目标的具体提示，仍需原有审批。连续两轮都没有目标修改时，系统停止补做，跳过第二轮模型复核，任务保持未通过。只读分析和已有部分目标修改的多文件任务不会因这条规则停止。恢复检查点时，同一轮只计一次。
- CLI 与本机服务在计划获批后自动保存任务。中断后在同一工作区运行 `/checkpoints`，再用 `/restore 任务ID`。省略 ID 时选择最近一条。恢复会替换当前对话、选择和撤销记录。已完成的任务只加载记录，不调用模型。未完成任务先确认计划，跳过已完成的节点，保留依赖结果并重新验收。已经修改过文件的未完成节点会携带执行证据继续，后续写入重新确认。中断时尚未确认的副作用、被拒绝的操作和未完成的外部请求不会自动重放。
- `/rollback 任务ID` 先校验所有相关文件，再列出路径请求确认。它覆盖同一请求各轮中原生文件工具的写入、创建、删除和移动，保留任务开始前的未提交内容及权限位。发现外部修改会中止。中途写入失败会尝试补偿。多文件操作无法保证断电原子性。Shell、Git、目录和远端操作不在范围内。`/undo` 仍按单次操作撤销，手动撤销后旧检查点可能与磁盘冲突。
- 检查点按工作区保存在 `~/.deep-coder/checkpoints/`，包含明文对话、计划、工具证据和相关文件前后内容，请妥善保护。`/clear` 仅清空当前会话。任务结束后可按需删除本机对应检查点文件。`/save` 和 `/resume` 仍只处理对话。

## 选择代码上下文

```text
/context add src/app.py:20-55
/context add deep_coder/agent/task.py#Plan.get_ready_tasks
/context add README.md
/context list
/context remove README.md
/context clear
```

选区会按磁盘当前内容加入后续规划与执行请求，直到移除或清空。行号从 1 开始，包含结束行。支持 Python 函数、类和方法。最多 6 段，单文件不超过 256 KiB，每段最多约 3000 字符，合计最多 6500 字符。请确认片段适合发送给模型。

常规规划使用 Repository Map。Python 通过 AST 提取定义、行号和导入关系，其他常见语言按声明提取名称。优先展示命中任务描述、关联导入和刚变更的文件。Git 仓库从已跟踪及未忽略文件中选取，跳过受保护路径和链接。会话内按文件状态增量解析，最多索引 1000 个文件、12 MiB 源码。首轮地图最多 1800 字符，同一查询再次规划时缩短未变化的条目，最多 900 字符。显式选区和模型主动读文件另计。

## 执行边界

- 模型会收到目录概况、Git 状态、近期提交、CODER.md、记忆和工具结果。请在可信仓库使用，先检查敏感内容。原生文件工具将路径限制在启动目录，排除常见密钥文件和配置目录。该过滤不覆盖全部秘密，也不限制 Git 差异、用户提供的文本或 Shell 内部行为。
- 文件和命令等修改操作串行分派。Shell 按当前系统用户权限执行，可访问工作区以外的资源和网络。审批和路径校验无法替代操作系统沙箱。处理不可信代码时请使用独立容器或虚拟机。
- `/undo` 记录成功的普通 UTF-8 文件工具操作，检测到外部变动时拒绝覆盖。Shell、Git、目录和外部进程造成的变化不在撤销范围内。任务级恢复使用 `/restore`。
- 依赖图会检查重复 ID、缺失依赖和环。就绪任务按空闲槽位启动。失败且尚未尝试修改的任务可重试一次。任务重试清除旧结果和错误，恢复检查点保留累计重试次数。上游失败会阻断下游，拒绝的操作不自动重放。单次 Worker 超时包含工具和审批等待。验收失败可请求新计划，默认最多三轮。

## 开发与评测

```bash
python -m pip install -e ".[dev,build]"
make check
make coverage
python benchmarks/compare.py > replay.json
python -m build
make vscode
```

`make vscode` 使用 Node.js 20 和 npm，生成包含运行依赖的 VSIX。包锁保留版本和完整性摘要，使用本机 npm 源。`make check` 会校验 Python 与插件版本，并执行离线回放。在 Linux 上还会通过伪终端测试计划确认、写文件和运行测试。

### 选择评测方式

评测需要 Git。默认离线回放固定答案，用于验证流程。加 `--live` 会使用配置文件或环境变量中的 DeepSeek 官方 API Key 并产生费用。只检查任务数量、Docker 镜像与预算时，同时加 `--dry-run`，不会请求模型或创建批次。

`--variants` 可选 `auto` 自适应、`flash` 全 Flash、`pro` 全 Pro、`mixed` 混合单 Worker、`parallel` 混合并行（最多五个 Worker）。混合策略使用 Pro 规划与复核、Flash 执行。固定对照组关闭本地快速计划和自动升级。省略时运行全部五组。

默认 `smoke` 组每轮包含单文件修复、跨文件重命名、独立多文件修改。使用临时目录与文件工具，检查预期文件集合和 Python 语法树，不执行生成的代码。输出错误数、通过率、已通过但未报告完成次数、误报完成次数、P50/P95 和包含失败费用的每成功任务成本。`passed` 表示文件集合和语法树正确，`reported` 表示 Agent 报告完成，`completed` 同时满足两项。`cny_per_completed` 将该策略所有试验的总费用除以 `completed`，分母为零时返回 `null`。每次试验的 `route` 记录各阶段的模型。默认回放只验证软件流程。三个受控样例不足以推断真实项目的成功率或成本优势。

### 评测批次、缓存和补丁复评

以下示例使用同一批次 `demo`，新批次请更换 ID。

```bash
# 离线回放，显式读写跨批次结果缓存
python benchmarks/compare.py --suite real --variants auto --cache --run-id demo
python benchmarks/compare.py --suite real --variants auto --cache --dry-run
python benchmarks/compare.py --resume demo

# 使用本地 Docker 隔离复评已保存的补丁，无需密钥
python benchmarks/compare.py --regrade demo

# 小规模付费对照预检，2 道题 × 2 个策略
python benchmarks/compare.py --live --suite real --variants auto flash \
  --cases dag retry --budget 0.08 --total-budget 0.32 --dry-run
```

移除最后一条命令的 `--dry-run` 才会启动付费对照。单题软预算为 ¥0.08，批次总软预算为 ¥0.32。独立检查搜索和文档工具可运行 `python scripts/smoke_deepseek.py --live`，会发送公开查询和脚本生成的单页 PDF，费用另计。

- 默认批次目录为 `~/.deep-coder/benchmarks/runs/<ID>/`，可用 `--runs-dir` 替换根目录。新批次会在标准错误中打印 ID。`state.json` 保存进度和预留，`*.patch` 保存可重放的 Git 补丁，`report.json` 和 `report.md` 汇总判分结果。不要公开包含私有代码的批次目录。
- `--total-budget` 是同一付费批次的累计人民币软预算。父进程先为每个并发任务预留整份单题预算，结束后按用量结算。余额不足一题时保留剩余任务，退出码为 3。中断且缺失用量时保守保留未确认的额度。单题请求基于估算，无法保证实际账单绝对不超额。
- 恢复付费批次需显式运行 `python benchmarks/compare.py --live --resume 批次ID --total-budget 2.00`。这里的 2 元包含之前的费用。已判分的题目会跳过，已保存补丁的题目只补判分。没有生成补丁的中断题从头尝试。续跑需保持题面、代码和评测参数一致，可调整 `--jobs`。
- 逐题报告的 `rounds` 记录每轮文件写入尝试次数、未解决的工具错误数、截至该轮的净变更文件数和缺少修改的原因。这些计数不包含文件正文。旧报告可能没有此字段。
- `--cache` 跨批次复用相同代码、提示、题目、模型、预算和判分环境下的结果。`--repeat` 大于 1 时自动跳过缓存。报告中的 `spent_cny` 为批次累计估算，`new_cost_cny` 为本次新增费用，`uncertain_cny` 为保留的未确认额度。策略汇总保留缓存样本的历史成本与用时，便于复算。
- `--regrade` 从初始源码重新应用补丁并独立判分，生成 `regrade.json` 和 `regrade.md`，保留原报告。`real` 复评需要 Docker 和本地 `python:3.11-slim` 镜像，`smoke` 仅比较 AST。0.2.1 的历史结果没有保存补丁，只可重新汇总。`--cases dag retry` 可指定题目。

### 真实代码回归评测

[查看 0.2.1 两轮付费对照与逐题数据](https://github.com/xsank/deep-coder/blob/main/benchmarks/RESULTS-0.2.1.md)。两轮各 36 次试验。Auto 的外部测试通过数均为 9/12，完整交付由 6/12 增至 7/12，每完成一题估算费用由 ¥0.1241 降至 ¥0.0694。本轮全 Flash 和混合并行均完成 6/12。每种策略每轮仅跑一次，结果受模型输出和缓存影响。

`--suite real` 包含 12 项基于[本项目 0.1.0 源码](https://github.com/xsank/deep-coder/tree/125f17acbe1fcb345e435d00c28166c1dac22182)的修复与功能任务，涉及依赖图、重试、模型别名、记忆解析、分步撤销、换行符、目录遍历和跨模块修改。每题都会先确认初始代码失败、参考修复通过。模型仅能看到题目和初始模块，使用读取、编辑和写入工具。验收在 Agent 之外执行行为断言，允许不同实现。

```bash
# 使用已有 python:3.11-slim 镜像核验容器环境，不调用模型
python benchmarks/compare.py --suite real --docker --variants auto > real-docker.json

# 付费对照，36 次试验，每次软预算 0.08 元
python benchmarks/compare.py --suite real --live --variants auto flash parallel --jobs 6 \
  --budget 0.08 --total-budget 2.88 > real-live.json
```

实测需本机 Docker 和预先准备好的 `python:3.11-slim` 镜像。评测不会拉取镜像。每次在禁网、非特权、只读根文件系统、限制内存与进程数的临时容器中执行，不挂载宿主目录。无容器时不会在宿主机执行模型生成的代码。`--jobs` 控制同时运行的独立试验数，默认为 1，与单次试验内 Worker 并发独立。并发、缓存命中和计费时段均可能影响数据。

对比 `pass_rate`（行为测试通过率）、`completion_rate`（通过且报告完成的比例）、`false_complete` 和 `cny_per_completed`。离线回放固定使用参考答案，费用字段为 `null`。样本来自单一项目，重复试验可用 `--repeat`，不要将一次实测泛化到其他仓库。

[版本说明](https://github.com/xsank/deep-coder/blob/main/CHANGELOG.md) · [AGPL-3.0](https://github.com/xsank/deep-coder/blob/main/LICENSE)
