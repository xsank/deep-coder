# 安装与升级 0.2.5

[文档目录](README.md) · [项目首页](../README.md)

从 0.2.0 起，Deep Coder 仅在 [GitHub Releases](https://github.com/xsank/deep-coder/releases/tag/v0.2.5) 发布。升级时请下载新版本的独立程序、wheel 或插件。详见[更新日志](https://github.com/xsank/deep-coder/blob/v0.2.5/CHANGELOG.md)。

## 使用独立程序

按操作系统和处理器选择发布页中的附件，解压后将 `deep-coder` 或 `deep-coder.exe` 放入 `PATH`。独立程序已包含 Python 运行环境。

| 环境 | 下载文件 |
|---|---|
| Linux x86_64 | [deep-coder-0.2.5-linux-x86_64.tar.gz](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5-linux-x86_64.tar.gz)。若系统的 glibc 低于 2.28，请使用下方的 wheel。 |
| Windows x64 | [deep-coder-0.2.5-windows-amd64.zip](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5-windows-amd64.zip) |
| macOS | 按 `uname -m` 结果选择 [arm64](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5-macos-arm64.tar.gz) 或 [x86_64](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5-macos-x86_64.tar.gz)。 |
| VS Code | [deep-coder-0.2.5.vsix](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5.vsix)，需配套同版本 CLI |

## 使用 Python 3.10 或更高版本

在虚拟环境中直接从 GitHub 安装或升级。

```bash
python -m pip install --upgrade "https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep_coder_cli-0.2.5-py3-none-any.whl"
deep-coder --version
```

若已手动下载 [wheel](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep_coder_cli-0.2.5-py3-none-any.whl)，可在下载目录执行 `python -m pip install --upgrade ./deep_coder_cli-0.2.5-py3-none-any.whl`。pip 会从当前配置的依赖源安装所需的第三方库。从源码安装可在项目根目录执行 `python -m pip install .`。

## 校验与迁移

下载同一发布页中的 [SHA256SUMS](https://github.com/xsank/deep-coder/releases/download/v0.2.5/SHA256SUMS)，核对对应文件的 SHA-256。以 Linux 上的 wheel 为例，安装前在下载目录执行以下命令。

```bash
grep -F '  deep_coder_cli-0.2.5-py3-none-any.whl' SHA256SUMS | sha256sum -c -
```

**从 0.1.0 升级**时，请同步更新 CLI 与 [VS Code 插件 0.2.5](https://github.com/xsank/deep-coder/releases/download/v0.2.5/deep-coder-0.2.5.vsix)，关闭旧服务并重载 VS Code 窗口。项目配置中的服务地址、模型、预算及验收命令请迁移至 `~/.deep-coder/config.toml`。新版本默认自动选择模型，联网检索和文档上传仍需单独开启。

## 配置 DeepSeek

从 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取 API Key。以下 Bash 命令在当前终端静默读取密钥。

```bash
read -rs -p 'DeepSeek API Key > ' DEEPSEEK_API_KEY
export DEEPSEEK_API_KEY
deep-coder --doctor
deep-coder
```

`--doctor` 只检查本地配置，退出码 0 表示有密钥，1 表示缺少密钥。它不会发送请求或验证余额。也可把密钥放在用户目录下的 `~/.deep-coder/config.toml` 中，注意限制文件权限。请勿把密钥提交到项目。

要长期保存密钥或设置费用上限，请参阅[配置、路由与预算](configuration.md)。首次使用可从[终端操作与选取代码](usage.md)开始。
