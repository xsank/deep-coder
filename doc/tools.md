# DeepSeek 搜索、文件解析与 OCR

[文档目录](README.md) · [项目首页](../README.md)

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

参阅[配置与迁移](configuration.md)了解工具开关、审批策略和费用预留。
