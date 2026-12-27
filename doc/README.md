# Deep Coder 使用文档

[项目首页](../README.md) · [版本记录](../CHANGELOG.md) · [VS Code 插件](../plugins/vscode/README.md)

## 从第一次运行到验收

1. [安装与升级](installation.md)介绍独立程序、wheel、校验和 API Key 配置。
2. [终端操作与选取代码](usage.md)介绍计划审批、常用命令、按符号定位、自动预读和手选片段。
3. [配置、路由与预算](configuration.md)说明如何选择模型、限制开销、配置命令权限和独立验收。
4. [任务验收与回滚](acceptance.md)说明复核如何使用修改证据、何时停止补做，以及如何恢复中断的任务。

## 其他工作流

- [搜索与文件处理](tools.md)说明怎样开启搜索、抓取、OCR 和文档问答，以及哪些内容会发往服务端。
- [自动化执行与报告](automation.md)适用于脚本和 CI，涵盖一次性授权、退出码和人民币费用统计。
- [开发与评测](benchmark.md)包含本地开发环境、多语言定位题、历史付费记录、离线回放、批次续跑和补丁复评。
- [0.2.5 改进记录](roadmap.md)记录长文件生成问题、修复进度和实测结果。
- [按任务目标执行和验收](task-execution.md)记录查询、分析、测试与修改的离线对照、执行规则和适用边界。

## 常见问题

| 现象 | 先做什么 |
|---|---|
| 配置了 Key 仍无法对话 | 在启动 CLI 的终端运行 `deep-coder --doctor`。它只检查本地配置。若 CLI 正常而插件异常，请核对[插件与 CLI 版本](../plugins/vscode/README.md)和服务启动环境。 |
| 修改前想限定发送的源码 | 用 `/context add 路径:起始行-结束行` 选取代码。需要每次确认读取时，设置 `auto_approve_reads = false`。详见[代码上下文](usage.md)。 |
| 改动已写入，仍提示未通过 | 先看 `/diff` 和独立检查结果，再按[补做记录](acceptance.md)区分缺少目标修改、检查失败或复核证据不足。 |
| 任务因预算暂停 | 用 `/cost` 检查余额和预留，额度充足后在同一工作区运行 `/checkpoints` 和 `/restore ID`。评测批次使用[批次续跑](benchmark.md)。 |
| `exec` 返回 5 | 检查 `reported` 和 `verified`。未配置独立验收命令时，单靠模型报告无法获得退出码 0。参阅[退出码与授权](automation.md)。 |
| 恢复或回滚提示外部修改 | 先保存当前文件并比对 `git diff`。程序会拒绝覆盖与检查点不符的内容。参阅[恢复与回滚](acceptance.md)。 |
