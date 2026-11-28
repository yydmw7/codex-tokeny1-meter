# Codex TokenY1 统计浮窗

用于 Windows 版 Codex 的超轻量磨砂悬浮 HUD（PySide6 优先渲染，自动兼容无第三方依赖的 Tkinter 回退）。默认以极简胶囊常驻停靠于 Codex 右下角，悬停或点击平滑展开完整面板，清晰区分「本轮实时」与「对话累计」统计，并补齐模型名、本轮耗时、推理占比、缓存命中率、近期多轮速率走势与账户额度重置倒计时/低额度预警。速度以输出 token 除以整轮耗时计算，包含工具调用和等待；运行中的读数带有 `~` 与脉冲状态灯，轮次结束后按日志中的正式耗时校准。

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

- **自动胶囊 HUD（默认）**：静息时仅显示脉冲状态灯、实时/校准速率与智能副标签（生成耗时 / 均速 / 低额度预警 / 异常按钮）。悬停或单击即可锚定边角平滑展开完整统计卡片，移开自动收起。
- **快捷交互**：顶部矢量图标栏带悬停气泡提示（切换主题 / 固定展开面板 / 锁定位置 / 切换对话 / 暂停）；**双击**卡片循环切换「自动胶囊 HUD ↔ 常驻精简速率卡 ↔ 常驻完整面板」；点击标题打开可搜索的对话选择器；读取异常横幅支持**左键直接重读或选对话**；解锁后可拖动任意非按钮区域，拖边角手柄或 **Ctrl + 滚轮**可等比缩放（75%–200%）。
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
