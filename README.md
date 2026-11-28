# Codex TokenY1 统计浮窗

用于 Windows 版 Codex 的用量统计条，默认停靠在输入栏的权限按钮与模型选择器之间。平时显示本轮速度和对话累计 token，单击可查看模型、本轮耗时、推理占比、缓存命中率、历史速度、账户额度和人民币费用估算。速度按输出 token 除以整轮耗时计算，包含工具调用和等待。运行中的估算带有 `~`，轮次结束后按日志记录校准。

![暗色与浅色桌面下的极简胶囊、展开面板、精简速率卡与预警态](dist/ui-preview.png)

## 安装

需要 Windows、Python 3.10 及以上版本，以及支持 `codex plugin` 的 Codex CLI。推荐安装 `PySide6-Essentials` 以启用 Windows 11 磨砂玻璃（Acrylic）、平滑展开动效与矢量图标 HUD；未安装时会自动回退至内置 Tkinter 渲染。

```powershell
python -m pip install PySide6-Essentials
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

- **输入栏统计条（默认）** 随输入栏的可用宽度切换为“速度与累计用量”或“仅速度”。单击展开详情，点面板右上角的向下箭头收起。右键「面板设置 → 悬停打开详情面板」可开启移入展开、移出收起。在右键菜单的“视图模式”中选择“独立悬浮胶囊”，可恢复此前的拖放位置。
- **输入栏外观** 使用与模型选择器一致的 Windows 界面字体和两级文字颜色。速度和累计用量直接以文字显示，字号跟随输入栏缩放，详情面板沿用所选浮窗主题。
- **费用估算** 在「账户额度」内查看本轮和本对话金额。按请求所属模型及速度使用 Codex 企业公开美元价，再按欧洲央行参考汇率折算人民币。普通输入、缓存输入和输出分别计价。识别到新模型时自动更新费率。
- **快捷交互** 双击卡片切换输入栏、精简卡和完整面板。点击面板标题选择对话，点击异常横幅重新读取。在独立浮窗中，解锁位置后可拖动卡片，通过边角手柄或 **Ctrl + 滚轮**调整大小。
- **外观主题**：内置「磨砂暗夜」「凝霜浅雾」「透明反色」「奶油暖纸」「森林像素（保留复古点阵数字）」五套主题。
- **零侵入设计**：严格保持无任务栏图标、不抢夺 Codex 键盘焦点（`WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` + `WM_MOUSEACTIVATE`）、零 TCP/UDP 监听端口。更多统计口径见[浮窗手册](plugins/codex-usage-meter/README.md)。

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

打包以当前 Git 提交为输入。插件目录有待提交变更时，脚本会在更新本机市场前提示。要打包已提交的发行分支，可运行 `python scripts/package.py --revision 分支名`。脚本核对两份插件清单与运行时的版本，导出可独立安装的 ZIP，最后更新本机安装来源 `dist/marketplace`。GitHub Actions 会在 Windows 上运行单元测试和打包检查。

在有桌面会话和微软雅黑字体的 Windows 上，可运行额外的界面验证。脚本使用独立浮窗和示例数据，生成 `dist/ui-preview.png`。

```powershell
python -m pip install "Pillow>=12.1"
python scripts/verify_ui.py
```

许可和实现参考分别见 [MIT License](LICENSE) 和[开源实现对照](plugins/codex-usage-meter/开源实现对照.md)。
