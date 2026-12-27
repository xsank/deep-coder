# Deep Coder for VS Code 更新日志

## 0.2.1

2026-12-27

- 侧栏显示已启用的会话预算余额。配套 CLI 在执行前预留最终复核费用，预算暂停时可查看任务恢复提示。
- 按依赖层级展示任务、进度与阻塞原因，支持跳转到前置节点。
- 编辑器和资源管理器可选择文件与行范围。侧栏新增上下文查看、任务记录、恢复与回滚入口。
- 请配合 CLI 0.2.1 使用，更新后重启服务并重载窗口。

## 0.2.0

2026-12-27

- 侧栏支持 `/mode` 和 `/model`，显示任务的模型选择与人民币费用估算。
- 新增计划审批、差异预览、取消和结果回传，修复审批等待阻塞与 `/review`。
- 支持搜索、网页抓取、文件问答和 OCR。联网查询及上传默认关闭。
- 本版起，插件以 VSIX 形式随 [GitHub Release](https://github.com/xsank/deep-coder/releases/tag/v0.2.0) 分发。请配合 Deep Coder CLI 0.2.0 使用。升级后关闭旧服务并重载窗口，详见[安装与升级](https://github.com/xsank/deep-coder/blob/main/plugins/vscode/README.md)。
