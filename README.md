# Codex TokenY1 统计浮窗

用于 Windows 版 Codex 的像素浮窗。切换对话时，浮窗跟随当前窗口，显示本轮输出速度、近两轮加权均速、对话累计用量和最近的账户额度快照。速度以输出 token 除以整轮耗时计算，包含工具调用和等待。运行中的读数带有 `~`，轮次结束后按日志中的正式耗时校准。

![完整、极简与折叠三种布局的示例数据](docs/preview.png)

## 安装

需要 Windows、带 Tkinter 的 Python 3.10 及以上版本，以及支持 `codex plugin` 的 Codex CLI。从 Git 仓库安装时，在仓库根目录的 PowerShell 中执行以下命令。

```powershell
python scripts/package.py
codex plugin marketplace add (Resolve-Path .\dist\marketplace).Path
$plugin = codex plugin add codex-usage-meter@codex-usage-local --json | ConvertFrom-Json
```

首次启用「随 Codex 开关浮窗」时，执行下面的命令注册当前用户的登录任务。

```powershell
python (Join-Path $plugin.installedPath 'lifecycle.py') install
```

通过 ZIP 安装时，先解压，再把解压目录作为 `marketplace add` 的路径。已装用户可用 `codex plugin list --marketplace codex-usage-local` 查看版本和启用状态。

## 使用

将鼠标移到浮窗上可显示控制按钮。**T** 切换主题，**M** 切换极简模式，**P** 锁定位置。解锁后可拖动文字或拖动条，拖动角上的手柄调整大小。数据读取异常时，右键文字可选择「重新读取当前对话数据」。

用量取自本机结构化日志。插件通过 stdio 和 Windows 命名管道工作，运行时监听的 TCP/UDP 端口数为零。更多操作、统计口径和数据有效期见[浮窗手册](plugins/codex-usage-meter/README.md)。

## 开发与验证

| 路径 | 用途 |
| --- | --- |
| `plugins/codex-usage-meter/` | 浮窗、统计、MCP 入口、启动脚本和插件清单 |
| `plugins/codex-usage-meter/tests/` | 隔离的测试数据与回归用例 |
| `.agents/plugins/marketplace.json` | 仓库与便携发布包的 Codex 插件市场入口 |
| `scripts/` | 打包工具与 Windows 原生界面验证 |
| `dist/` | 本地构建生成的 ZIP、插件市场和界面预览 |

```powershell
python -m unittest discover -s plugins/codex-usage-meter/tests -q
python scripts/package.py
```

打包以当前 Git 提交为输入。先提交要发布的变更，再运行打包命令。脚本核对两份插件清单与运行时的版本，导出可独立安装的 ZIP，最后更新本机安装来源 `dist/marketplace`。GitHub Actions 会在 Windows 上运行单元测试和打包检查。

在有桌面会话和微软雅黑字体的 Windows 上，可运行额外的界面验证。脚本使用独立浮窗和示例数据，生成 `dist/ui-preview.png`。

```powershell
python -m pip install "Pillow>=12.1"
python scripts/verify_ui.py
```

许可和实现参考分别见 [MIT License](LICENSE) 和[开源实现对照](plugins/codex-usage-meter/开源实现对照.md)。
