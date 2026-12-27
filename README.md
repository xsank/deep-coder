# Deep Coder

[![CI](https://github.com/xsank/deep-coder/actions/workflows/ci.yml/badge.svg)](https://github.com/xsank/deep-coder/actions/workflows/ci.yml)
[![GitHub Release](https://img.shields.io/github/v/release/xsank/deep-coder)](https://github.com/xsank/deep-coder/releases/latest)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![Coverage](https://raw.githubusercontent.com/xsank/deep-coder/main/assets/coverage-badge.svg)
[![License](https://img.shields.io/badge/License-AGPL--3.0-blue)](https://github.com/xsank/deep-coder/blob/main/LICENSE)

Deep Coder 是一款面向中文开发者的终端编程助手，提供配套的 [VS Code 插件](https://github.com/xsank/deep-coder/blob/main/plugins/vscode/README.md)。输入一个任务，查看计划，逐项确认文件修改和命令，再检查差异与验收结果。

默认直连 `https://api.deepseek.com`。根据本地规则判断任务复杂度，自动选择 `deepseek-flash` 或 `deepseek-v4-pro`。Python 依赖 `openai` 负责兼容协议通信，无需 OpenAI 账号或海外模型。默认关闭联网搜索、抓取和文件上传。运行模型仍需要网络和 DeepSeek API Key。

**0.2.4** 支持按符号定位源码、检查跨文件改名和[配置命令授权](doc/configuration.md)。可在本地运行[多语言定位评测](doc/benchmark.md)。

## 快速开始

从 [GitHub Releases 下载稳定版 0.2.4](https://github.com/xsank/deep-coder/releases/tag/v0.2.4)，选择对应系统的独立程序，解压并加入 `PATH`。日常使用无需 Docker。也可在 Python 3.10+ 虚拟环境中从源码安装，运行 `python -m pip install .`。

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取密钥。在可信项目根目录使用 Bash 运行以下命令。已配置密钥可跳过前两行。

```bash
read -rs -p 'DeepSeek API Key > ' DEEPSEEK_API_KEY
export DEEPSEEK_API_KEY
deep-coder --doctor
deep-coder
```

`--doctor` 仅检查本地配置。开始对话会调用模型并产生费用。可以先试一个小任务。

> 先阅读登录模块和现有测试，修复用户名首尾空格导致的登录失败，补充回归测试。

核对计划后输入 `y` 同意、`e` 修改或 `n` 拒绝。默认会在写文件和执行命令前询问。用 `/diff` 看改动，`/test` 跑测试，`/cost` 查看人民币费用估算。重要任务请配置独立验收命令。

## [使用文档](doc/README.md)

| 想做什么 | 入口 |
|---|---|
| 安装 CLI、配置 API Key 或连接 VS Code | [安装与升级](doc/installation.md) · [VS Code 插件](plugins/vscode/README.md) |
| 熟悉命令、指定文件或函数 | [终端操作与选取代码](doc/usage.md) |
| 选择模型、控制权限和预算 | [配置与路由](doc/configuration.md) |
| 开启联网搜索、解析文件或识别图片 | [搜索与 OCR](doc/tools.md) |
| 排查补做原因、恢复中断任务、撤销多文件改动 | [验收与回滚](doc/acceptance.md) |
| 在脚本中运行并统计费用 | [无交互执行与报告](doc/automation.md) |
| 本地开发、复现评测和复评补丁 | [开发与评测](doc/benchmark.md) |

[版本记录](CHANGELOG.md) · [0.2.4 付费验收报告](benchmarks/RESULTS-0.2.4-fix4.md)

最终复验对同一道 TypeScript 跨文件改名题独立执行 3 次，均首轮交付并通过隔离复评，估算合计 ¥0.01932。报告同时列出此前的漏报、修复和预算差异。

## 历史实测与复现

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

[版本说明](https://github.com/xsank/deep-coder/blob/main/CHANGELOG.md) · [AGPL-3.0](https://github.com/xsank/deep-coder/blob/main/LICENSE)
