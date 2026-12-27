# 更新日志

## 0.2.5

2026-12-27

- 按查询、分析、检查和修改分别验收。问“文件保存在哪儿了”时，符合条件的请求可直接在本地查找并返回路径、大小和修改时间，无需调用模型或 Shell。只读任务不再要求修改文件。
- 长源码、文档和 SVG 可分段暂存，合并后一次审批写入。输出被截断时丢弃不完整调用，预算允许时改用短分段。启用检查点后可用 `/restore <ID>` 继续。
- 修复“先读原稿，再决定覆盖或另存”被提前锁定到备用文件的问题。后续写入、恢复和校验沿用实际选择的路径。终端审批显示新建或覆盖、文件名、大小和预览，明确拒绝后不会自动重放。
- Auto 可在本地规划目标明确的单文件 SVG 绘图。保存前后检查 XML、根节点和命名空间，按需检查 `viewBox`、脚本和外部引用，报告元素数和字节数。画面效果仍需预览确认。
- 复核保留工具结果摘要和命令退出码，限制只读补做与多节点编辑的写入范围。已有修改但复核格式异常时可单独重试复核，仍失败则列出已保存的文件与恢复方式。
- 调整小额预算下的规划与复核费用预留。发布前逐题检查三种模型策略的真实交付和隔离复评记录。
- VS Code 插件内置的 WebSocket 客户端 `ws` 升级到 8.23.4。

[12 道 Python 题付费验收](https://github.com/xsank/deep-coder/blob/v0.2.5/benchmarks/RESULTS-0.2.5.md)的第三批中，Auto、Flash 和 Parallel 各完整交付 12/12，34 次首轮交付，36 份补丁全部通过隔离复评。本批费用估算 ¥0.7249。结果仅覆盖这组题，报告保留前两批的失败记录。

升级前请关闭旧服务。可下载对应系统的[独立程序](https://github.com/xsank/deep-coder/releases/tag/v0.2.5)或安装 [CLI wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep_coder_cli-0.2.5-py3-none-any.whl)。请同步升级 [VS Code 插件](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5.vsix)，安装后重载窗口。

[安装说明](https://github.com/xsank/deep-coder/blob/v0.2.5/doc/installation.md) · [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.5/SHA256SUMS) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.2.4...v0.2.5)

## 0.2.4

2026-12-27

- 仓库地图按符号、路径和两跳导入关系排序。编辑任务可以从用户给出的唯一符号定位源码，自动片段随剩余上下文和费用预算调整。
- 多轮验收保留已批准的文件目标，检查 Python 和 JavaScript/TypeScript 的部分具名导入在重命名后是否失效。
- Auto 在改名范围明确时把定义与直接具名导入方放在同一任务里，限制写入路径，保留审批、独立复核和恢复时的范围检查。
- 复核可查看当前可用工具和实际导入关系。已定位并修改源码后，候选路径探查失败可按证据消解。必需输入缺失、拒绝和写入失败仍会阻塞交付。
- 修复把“保持不变”或“仅供参考”的文件列为必改目标的问题。逐轮保留文件校验错误和工具失败分类，连续失败且没有进展时停止重复请求。
- 合并重复编辑。前序任务已经完成后续目标时，核对实际写入和净差异，再交给复核。`exec` 和评测 JSON 增加失败类别和逐项诊断。
- 压缩成功编辑的历史参数中与替换文本重复的部分，保留完整的新内容、审批和撤销记录。
- 允许在用户配置按完整命令设置放行、询问和拒绝规则。无交互执行仍需单次授权。
- 新增 `--suite locate` 三道不提示路径的 Go、Java 和 TypeScript 题，可离线回放、隔离判分和复评补丁。

[TypeScript 跨文件改名付费复验](https://github.com/xsank/deep-coder/blob/v0.2.4/benchmarks/RESULTS-0.2.4-fix4.md)中，最终版本连续 3 次首轮交付并通过隔离复评，估算合计 ¥0.01932。该结果仅覆盖同一道题，报告列出了各轮预算和失败记录。

升级前请关闭旧服务。可下载对应系统的[独立程序](https://github.com/xsank/deep-coder/releases/tag/v0.2.4)或安装 [CLI wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.4/deep_coder_cli-0.2.4-py3-none-any.whl)。请同步升级 [VS Code 插件](https://github.com/xsank/deep-coder/releases/download/v0.2.4/deep-coder-0.2.4.vsix)，安装后重载窗口。

[安装说明](https://github.com/xsank/deep-coder/blob/v0.2.4/doc/installation.md) · [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.4/SHA256SUMS) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.2.3...v0.2.4)

## 0.2.3

2026-12-27

- 仓库地图优化路径、限定名、拆词和导入关联排序，新增 Go、Java、TypeScript/TSX 符号范围选择。无需安装语言服务器。
- 已批准的编辑任务可在自动读取权限内预载小文件或目标符号。长文件读取保留相关行，重复读取和复核摘要去重，精确编辑失败时提示候选行。
- 验收使用单个 JSON 对象返回报告或补做计划，兼容既有分段格式。继续检查实际文件差异、工具错误、必跑检查、任务依赖和授权。
- 评测 JSON 增加首轮交付率和验收格式纠正次数，新增 `python -m benchmarks.context_size` 离线输入体积对照。
- 复核根据已校验的文件快照重建跨轮净差异。小补丁完整保留，大补丁优先展示关键分支和各处修改，恢复检查点后仍可核对。
- 已有改动时，补做后若文件和检查均无新进展，复核再次请求重复补做会保留未通过状态并提前停止。`exec` 和评测 JSON 记录补做原因、运行时问题与处理决定。
- 首页精简为快速开始、文档导航和历史评测。配置、使用、验收和评测移至 [doc/](https://github.com/xsank/deep-coder/tree/v0.2.3/doc)。

[小规模付费验收](https://github.com/xsank/deep-coder/blob/v0.2.3/benchmarks/RESULTS-0.2.3-review.md)覆盖 DAG 和 Retry 两道 Python 题。6 次试验均首轮交付并通过独立复评，估算共 ¥0.12956。其中一次需要更正验收格式。样本有限，费用和交付率会因项目而异。

升级前请关闭旧服务。可下载对应系统的[独立程序](https://github.com/xsank/deep-coder/releases/tag/v0.2.3)或安装 [CLI wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.3/deep_coder_cli-0.2.3-py3-none-any.whl)。请同步升级 [VS Code 插件](https://github.com/xsank/deep-coder/releases/download/v0.2.3/deep-coder-0.2.3.vsix)，安装后重载窗口。

[安装说明](https://github.com/xsank/deep-coder/blob/v0.2.3/doc/installation.md) · [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.3/SHA256SUMS) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.2.2...v0.2.3)

## 0.2.2

2026-12-27

- 新增 `deep-coder exec` 无交互执行，支持显式文件与命令授权、独立验收、JSON 输出、超时和工作区断点恢复。
- 新增 `deep-coder stats`，按策略统计本机任务与评测报告中的费用、成功率和耗时，区分模型报告与独立检查。
- 评测支持批次总预算、预检、断点续跑及显式结果缓存。判分前持久化补丁，支持在全新容器复评真实代码题，无需再次调用模型。
- 无交互执行、IDE 服务和评测跳过终端渲染。续跑只对待执行和待判分的题目做前置检查。
- 修复任务重试、成功和失败之间残留旧结果或错误的问题。恢复检查点时保留累计重试次数。
- Auto 在补做时提示缺少修改的原因。连续两轮没有有效目标修改时提前停止，避免重复复核或升级 Pro。评测报告增加每轮写入和净变更统计。
- README 评测表由历史逐题实测记录生成，持续集成会核对数据。

升级前请关闭旧服务。独立程序可在 [GitHub Release](https://github.com/xsank/deep-coder/releases/tag/v0.2.2) 下载，也可安装 [CLI wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep_coder_cli-0.2.2-py3-none-any.whl)。请同步更新 [VS Code 插件](https://github.com/xsank/deep-coder/releases/download/v0.2.2/deep-coder-0.2.2.vsix)。

[安装说明](https://github.com/xsank/deep-coder/blob/v0.2.2/README.md) · [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.2/SHA256SUMS) · [付费验收报告](https://github.com/xsank/deep-coder/blob/v0.2.2/benchmarks/RESULTS-0.2.2-acceptance.md) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.2.1...v0.2.2)

## 0.2.1

2026-12-27

- Auto 的常规重试、格式修复和首次补做保留 Flash。敏感操作维持加强复核，重复补做按剩余额度决定是否升级。
- 开启 `budget_cny` 后，按轮预留复核费用，并发请求共享余额，动态限制输出。`/cost` 显示可用额度，预算不足时保留已获批任务的检查点。
- 常规修改计划按本次请求的净变化验收。只读、空写、还原和沿用旧差异会被拦截。
- 新增工作区任务检查点、跨进程恢复及带冲突预检的多文件回滚。详见 `/checkpoints`、`/restore` 和 `/rollback`。检查点会在用户目录保存明文文件快照和对话。
- 新增 Python AST 仓库地图、增量索引和 `/context` 文件、行范围与符号选择。VS Code 可展示依赖层级并跳转到前置任务。
- 新增 12 项真实代码行为评测，支持隔离验收与按策略统计成功率和每次成功成本。

升级前请关闭旧服务。从 [GitHub Release](https://github.com/xsank/deep-coder/releases/tag/v0.2.1) 下载独立程序或安装 [CLI wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.1/deep_coder_cli-0.2.1-py3-none-any.whl)。使用 VS Code 时请同步升级[插件](https://github.com/xsank/deep-coder/releases/download/v0.2.1/deep-coder-0.2.1.vsix)，然后重载窗口。

[安装说明](https://github.com/xsank/deep-coder/blob/v0.2.1/README.md) · [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.1/SHA256SUMS) · [实测报告](https://github.com/xsank/deep-coder/blob/v0.2.1/benchmarks/RESULTS-0.2.1.md) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.2.0...v0.2.1)

## 0.2.0

2026-12-27

从本版起，Deep Coder 仅在 [GitHub Releases](https://github.com/xsank/deep-coder/releases/tag/v0.2.0) 发布。默认按任务选择 DeepSeek 模型，增加独立验收、中文交互和可选的搜索与文档工具。

### 安装与升级

- 下载与系统和处理器匹配的独立程序，使用 [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.0/SHA256SUMS) 核验后解压。若遇到 `GLIBC` 版本错误，可使用兼容包或 wheel。
- 使用 Python 3.10 或更高版本时，可直接安装或升级 [wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.0/deep_coder_cli-0.2.0-py3-none-any.whl)。

```bash
python -m pip install --upgrade "https://github.com/xsank/deep-coder/releases/download/v0.2.0/deep_coder_cli-0.2.0-py3-none-any.whl"
```

- 执行 `deep-coder --version` 确认版本，使用 `deep-coder --doctor` 检查本地配置。后者不会调用模型。
- 使用 VS Code 时，请同步安装 [deep-coder-0.2.0.vsix](https://github.com/xsank/deep-coder/releases/download/v0.2.0/deep-coder-0.2.0.vsix)，关闭旧服务并重载窗口。
- 从 0.1.0 升级时，请把项目中的服务地址、模型、预算、验收命令和自动审批偏好迁移到用户配置 `~/.deep-coder/config.toml`。项目配置无法放宽用户授权。费用显示改为人民币估算。

### 模型选择与费用

- `auto` 默认在本地判断复杂度。普通任务优先 Flash，复杂或敏感任务由 Pro 规划与复核。可安全重试的执行失败和验收异常可触发升级。
- CLI 与 VS Code 支持 `/mode economy`、`/mode quality` 和 `/mode auto`。使用 `/model` 查看上次任务的选择，`/cost` 查看会话费用估算。命令行也可使用 `--mode` 或 `DEEP_CODER_MODE`。
- 支持 `deepseek-flash`、缓存命中计价和会话软预算。预算触发后阻止新请求，已发出的请求仍可能计费。

### 工具、审批与验收

- 新增 `/search`、`/images`、`/fetch`、`/ocr` 和 `/parse`。联网查询和文件上传默认关闭，可按需启用 `--web`、`--documents`。文档工具会上传完整文件，使用前请确认内容可以外发。
- 修复依赖任务在重试成功后未启动、错误上下文丢失与重试超出并发上限的问题。增加依赖图校验、任务超时和 `verify_command`。独立检查失败会阻止报告完成。
- 简单任务可在本地生成受限计划。单文件定向编辑需要真实差异，独立检查通过时可省略模型复核。文件操作增加工作区校验、按次撤销和覆盖冲突检测。
- VS Code 支持计划与操作审批、进度、差异和报告回传，修复同一连接上的审批阻塞与 `/review`。本机服务采用连接令牌。

[配置与使用说明](https://github.com/xsank/deep-coder/blob/main/README.md) · [插件说明](https://github.com/xsank/deep-coder/blob/main/plugins/vscode/README.md) · [完整变更](https://github.com/xsank/deep-coder/compare/v0.1.0...v0.2.0)

## 0.1.0

2026-05-13

首次发布 Deep Coder 命令行程序及 VS Code 扩展，支持 DeepSeek 规划、并行执行和结果复核。
