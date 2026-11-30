# Codex TokenY1 统计浮窗

适用于 Windows 版 Codex 的本地用量统计插件。在跟随当前对话的浮窗中查看本轮输出速度、近两轮加权均速、对话累计 token 和最近的账户额度快照。

![使用示例数据展示的完整、极简和折叠三种布局](docs/preview.png)

## 安装

需要 Windows、带 Tkinter 的 Python 3.10 或更高版本，以及支持 `codex plugin` 的 Codex CLI。在 PowerShell 中克隆仓库、生成本地插件市场并安装插件。

```powershell
git clone https://github.com/yydmw7/codex-tokeny1-meter.git
cd codex-tokeny1-meter
python scripts/package.py
codex plugin marketplace add (Resolve-Path .\dist\marketplace).Path
$plugin = codex plugin add codex-usage-meter@codex-usage-local --json | ConvertFrom-Json
```

如需让浮窗随 Codex 自动启动和退出，可注册当前用户的登录任务。

```powershell
python (Join-Path $plugin.installedPath 'lifecycle.py') install
```

打包还会生成 `dist/codex-tokeny1-meter-v<版本>.zip`。在另一台机器上安装时，可先解压该 ZIP，再用解压目录作为 `codex plugin marketplace add` 的路径。用 `codex plugin list --marketplace codex-usage-local` 查看已安装的版本和启用状态。

## 使用

将鼠标移到浮窗上即可显示控制按钮。**T** 切换主题，**M** 切换极简模式，**P** 锁定位置。解锁后可拖动文字或拖动条，拖动角上的手柄可调整大小。数据读取异常时，右键文字，选择「重新读取当前对话数据」。

速度以输出 token 除以整轮耗时计算，包含工具调用和等待。运行中的估算带有 `~`，轮次结束后按日志记录的正式耗时校准。账户额度显示最近的本地快照。更多操作、统计口径和数据有效期见[浮窗手册](plugins/codex-usage-meter/README.md)。

插件从本机结构化日志读取用量，通过 stdio 和 Windows 命名管道通信。运行时监听的 TCP/UDP 端口数为零。

## 开发与验证

| 路径 | 用途 |
| --- | --- |
| `plugins/codex-usage-meter/` | 浮窗、统计逻辑、MCP 入口、启动脚本和插件清单 |
| `plugins/codex-usage-meter/tests/` | 测试数据与回归用例 |
| `.agents/plugins/marketplace.json` | Codex 插件市场清单 |
| `scripts/` | 打包和 Windows 界面验证脚本 |
| `dist/` | 本地生成的 ZIP、插件市场和界面预览 |

```powershell
python -m unittest discover -s plugins/codex-usage-meter/tests -q
python scripts/package.py
```

打包从当前 Git 提交导出文件，并核对插件清单和运行时版本。GitHub Actions 在 Windows 上运行单元测试和打包检查。

在有图形桌面和微软雅黑字体的 Windows 上，可以用示例数据生成界面预览 `dist/ui-preview.png`。

```powershell
python -m pip install "Pillow>=12.1"
python scripts/verify_ui.py
```

## 反馈与贡献

欢迎提交 Pull Request。功能建议和普通故障请通过 [GitHub Issues](https://github.com/yydmw7/codex-tokeny1-meter/issues) 反馈，附上 Windows、Codex 和插件版本及复现步骤。分享日志或截图前，请先移除对话内容、本机路径和认证信息。

安全漏洞请通过 [GitHub 的私密漏洞报告](https://github.com/yydmw7/codex-tokeny1-meter/security/advisories/new) 提交。

## 许可证

本项目采用 [MIT License](LICENSE)。实现参考见[开源实现对照](plugins/codex-usage-meter/开源实现对照.md)。
