# Deep Coder 开发指南

项目由 Python 3.10+ CLI、aiohttp 本机服务以及 VS Code 扩展组成。项目名为 `deep-coder-cli`，命令名为 `deep-coder`。默认使用 DeepSeek 官方接口，开发测试使用模拟响应。

- `deep_coder/agent/` 实现计划解析、DAG 调度、Worker 和验收。保持新任务和重试共享并发限制，验收使用单个 JSON 对象，补做仍需校验依赖和权限。验收失败时保留证据。
- `deep_coder/agent/acceptance.py` 根据任务范围、文件快照与磁盘状态验收。`evidence.py` 从校验后的快照生成跨轮净差异，复核请求可压缩，回滚和恢复保留原始数据。仅在本轮依赖有可核验的写入时复用修改证据，不能跳过复核与独立检查。诊断对外仅导出固定状态、分类和计数。`checkpoints.py` 保存本机工作区任务。模型计划不应提供运行时状态。
- `deep_coder/repo_map.py` 管理增量索引、两跳依赖排序、符号定位和手选代码。`source_index.py` 处理 Go、Java 和 TypeScript 等语言。自动附加源码须遵守读取授权，手选片段优先。`prompt_context.py` 按模型窗口与可用预算裁剪自动片段。`python -m benchmarks.context_size` 仅比较离线输入体积。`benchmarks/compare.py --suite real` 使用历史源码行为测试，默认离线。实测需要显式 `--live` 和本地 Docker。
- `deep_coder/agent/routing.py` 在本地为每条请求选择模型。保持 `economy` 仅用 Flash，路由不得扩大工具权限。新增分支需要覆盖审批、失败和费用影响。常规重试和首次补做留在 Flash，敏感任务须保留加强复核。
- `agent/generation.py` 绑定文件生成目标，`agent/drafts.py` 只暂存完整分段。最终写入须经过原有工具审批和快照记录。修改结构验收时同步更新 `agent/artifacts.py` 和 `tests/test_generation.py`。
- `deep_coder/tools/` 实现工具、工作区约束与文件快照。模型通过 ToolRegistry 分派，修改操作由 Worker 申请审批。Shell 规则只读取用户级配置，禁止项目或无交互模式继承交互式放行权限。
- `deep_coder/client.py` 负责兼容协议、流式结果与人民币估算。并发请求需要先预留再发起。复核预留独立于已记账费用，中断和失败都要释放。`config.py` 区分全局配置和受限的项目配置。
- `cli.py`、`display.py` 和 `skills/` 负责终端体验。`server.py` 与 `plugins/vscode` 配套，变更消息时同步前后端与 WebSocket 集成测试。
- `make check` 检查 Python、测试、版本与离线回放。`make coverage` 报告整个 Python 包的覆盖率。`make vscode` 打包扩展。

- `execution.py` 负责 `exec` 和 `stats`。无交互模式只接受本次显式授权，保留工作区限制。验收结果来自调度器，禁止从模型返回文本推断。`reporting.py` 只保存计量数据。
- `benchmarks/batch.py` 由父进程在派发前写入预算预留。`patches.py` 只重放题目文件。`real` 和 `locate` 的实测和补丁复评仅允许在 Docker 执行候选代码。不要将批次目录提交到仓库。
- 更新评测基线时同步 `scripts/benchmark_report.py` 的数据源与 README 版本说明，运行 `python scripts/benchmark_report.py --write`。仅用可公开的实测逐题记录，区分回放、缓存及真实调用。

## 发布 0.2.5

1. 同步 `pyproject.toml`、`deep_coder/__init__.py`、插件 `package.json` 与 `package-lock.json`。更新项目和插件各自的 README、CHANGELOG、`doc/installation.md` 的下载地址，以及本文中的发布示例。项目更新日志最上方的二级标题使用版本号。
2. 执行 `python scripts/check_version.py v0.2.5`、`make check`、`make vscode` 和 `python -m build`。按[评测说明](doc/benchmark.md)核对同一批次 36 次完整交付的实测和复评报告，执行 `python -m scripts.check_delivery`。检查打包内容，提交发布所需的改动。
3. 在干净的 `main` 分支执行 `make release V=0.2.5`。脚本再次检查版本和测试，创建本地标签并原子推送分支与标签。若推送中断，先比较本地与远端引用，避免覆盖已有标签。
4. 标签触发 `.github/workflows/release.yml`。GitHub Release 使用项目更新日志的当期内容，附带 wheel、源码包、各平台独立程序、VSIX 和校验文件。从 0.2.0 起只通过 GitHub Releases 分发。核对附件、安装说明和 `SHA256SUMS`，确认下载的 CLI 与插件版本一致。

首页保留快速开始、文档导航和可复算的历史表格。完整配置与操作边界见 [文档目录](doc/README.md)。不要把 API Key、构建产物、node_modules 或私有包源写入仓库。
