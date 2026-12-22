# Codex TokenY1 统计浮窗

在 Windows 版 Codex 输入栏查看本轮输出速度和对话累计 token。单击统计条，可查看模型、思考档位、缓存命中率和账户额度快照，还能逐笔核对请求的人民币费用估算。

[下载最新版安装 ZIP](https://github.com/yydmw7/codex-tokeny1-meter/releases/latest) · [查看全部发行版本](https://github.com/yydmw7/codex-tokeny1-meter/releases)

## v0.23.0 更新

本次正式版合并了 v0.22.0 的统计修复。使用 v0.21.x 的用户可以[直接升级](#从-zip-安装)。[查看完整更新说明](docs/releases/v0.23.0.md)

### 在展开面板手动检测模型指纹

单击统计条，在展开面板底部选择「模型指纹 → 手动检测」。核对本轮日志记录的模型、思考档位和预计消耗后，单击「开始检测」。主浮窗保持原样，平时查看统计不会触发检测。

**每次检测会消耗账号额度。** 三组临时请求独立于当前对话，首次实测约 80 秒、3.5 万 Token。面板单列检测消耗，常规用量和费用统计不计入这些请求。插件使用 [Dubias 离线参考库](plugins/codex-usage-meter/dubias/README.md) 比对新答卷的行为特征，结果仅供参考，无法验证历史对话的实际模型。

![模型指纹检测示例，从左到右为手动入口、消耗确认和样本回放结果](docs/preview-v0.23.0.png)

### 统计修复与无数据时的显示

- **子代理与分支**分别归账。分支的「历史累计」包含继承用量，「分支新增」只显示分支自身消耗。跨会话汇总和分支费用只计新增部分。
- **日志延迟写入**时，逐轮核对请求与快照，在 `usage_summary` 中标明记录完整性和暂估缺口。后续记录补齐时重新核算。
- **历史索引**在从旧解析器升级后首次扫描时自动重建。归档和迁移不会重复计数，所有来源都已移除的记录会从索引中清除。
- **初始化、切换对话或暂无有效统计**时静默隐藏，取得读数再显示，不留「读取中」占位。

## 以往更新

### v0.21.2 输入栏适配

- **收起左侧栏后**，插件会从聊天工具栏识别移到窗口左侧的对话标题。
- **展开或收起侧栏时**，统计条会跟随输入栏移到新位置。即使速度和累计用量没有变化，Qt 和 Tk 两种界面也会重绘统计条。
- **输入栏按钮分组显示时**，插件会在同一个输入栏内查找权限按钮和模型选择器，避开上下文用量圆环。无法确定唯一位置时，统计条会暂时隐藏。

从 v0.21.x 升级可保留界面设置。已启用自动启动的用户，请按[安装与升级步骤](#从-zip-安装)更新启动任务。

### v0.21.1 修复对话识别与用量条显示

- **打开侧边聊天时**，统计条会定位到主对话的输入栏，显示主对话用量。无法确定主输入栏时，统计条会暂时隐藏。
- **空白侧边聊天沿用主对话标题时**，插件会核对两者的关联，避免主对话卡在「同名对话待识别」。已有消息或用量的同名对话仍会单独识别。
- **Windows 日志路径**支持带 `\\?\` 前缀的本地盘符路径。插件仍只读取会话目录和归档目录中的日志。

### v0.21.0 模型与用量统计

- **GPT-6.3 Astra** 的模型名和思考档位显示在详情顶部。快速档单独标注，长名称会在 Qt 面板中换行。
- **同一轮切换模型**时，汇总报表优先按每笔请求记录的模型归类。单次改用其他模型不会改变后续请求的归属。
- **按模型查询**时，`usage_summary` 同时接受 `GPT-6.3 Astra` 和 `gpt-6.3-astra`。升级后首次查询会重建本机统计索引，原始日志保持不变。

<img src="docs/preview-v0.21.0.png" width="348" alt="v0.21.0 示例面板，顶部显示 GPT-6.3 Astra、Persistent 思考档和快速档，下方显示本轮用量、对话累计、额度及费用估算">

## 从 ZIP 安装

需要 Windows、Python 3.10 或更高版本，以及支持 `codex plugin` 的 Codex CLI。可选安装 `PySide6-Essentials` 启用 Qt HUD 和 Windows 11 磨砂效果。也可使用随 Python 安装的 Tkinter 渲染浮窗。

```powershell
python -m pip install PySide6-Essentials
```

如需使用[手动指纹检测](plugins/codex-usage-meter/README.md#手动模型指纹检测)，请在运行浮窗的 Python 环境中安装以下可选依赖。安装包已包含检测器和离线参考数据。仅使用常规统计可跳过此步。

```powershell
python -m pip install "numpy>=1.26" "httpx>=0.28"
```

在最新发行页的 **Assets** 中下载并解压 `codex-tokeny1-meter-v<版本>.zip`。在包含 `.agents/plugins/marketplace.json` 和 `plugins/` 的目录中打开 PowerShell。

**从旧版升级**时，先运行 `codex plugin marketplace list` 检查市场路径。如果 `codex-usage-local` 指向旧目录，先运行 `codex plugin marketplace remove codex-usage-local`。如果已经指向当前目录，跳过下面第一行。

```powershell
codex plugin marketplace add (Get-Location).Path
$plugin = codex plugin add codex-usage-meter@codex-usage-local --json | ConvertFrom-Json
```

如需让浮窗随 Codex 自动启动和退出，运行以下命令。已启用自动启动的用户升级时也要运行一次，让已有任务使用新版浮窗。

```powershell
python (Join-Path $plugin.installedPath 'lifecycle.py') install
```

也可以直接双击解压目录中 `plugins/codex-usage-meter/打开对话浮窗.vbs` 启动浮窗。用 `codex plugin list --marketplace codex-usage-local` 确认版本为 `0.23.0`，状态为 `installed, enabled`。如果已打开的对话仍在使用旧版 MCP 工具，等当前任务结束后重启 Codex。

## 使用

- **输入栏统计条**会随可用空间显示速度和累计用量，空间较窄时仅显示速度。单击展开详情，也可在右键菜单中启用悬停展开，或切换为独立悬浮胶囊。
- **模型与档位**在面板顶部显示本轮最近一笔用量对应的模型和思考档位，例如 `GPT-6.3 Astra · High`。按模型汇总时优先使用每次请求记录的模型，支持同轮切换。
- **用量与速度**按当前对话显示本轮输出、近两轮加权均速、累计 token、缓存命中和推理占比。速度计算包含工具调用和等待，运行中显示带 `~` 的估算值，轮次结束后按日志校准。
- **额度与费用**在「账户额度」区域展示最近的额度快照及采集时间。在「本轮」或「本对话」中查看人民币费用估算。「本对话 → 按轮次查看」可回看各轮明细，「按请求查看」可展开单次请求的模型、思考档位、速度倍率和三类 token 费用。估算采用公开费率和欧洲央行参考汇率。

用量计算在本机完成。插件通过 stdio 和 Windows 命名管道工作，不监听 TCP/UDP 端口。后台联网读取公开费率、速度倍率和汇率。更多操作与统计口径见[浮窗手册](plugins/codex-usage-meter/README.md)。

[查看逐请求费用明细示例](docs/preview-v0.20.0.png)

## 从源码构建与验证

```powershell
git clone https://github.com/yydmw7/codex-tokeny1-meter.git
cd codex-tokeny1-meter
python -m unittest discover -s plugins/codex-usage-meter/tests -q
python scripts/package.py
```

打包以当前 Git 提交为输入。可用 `python scripts/package.py --revision <提交或标签>` 指定版本。脚本校验运行时与插件清单的版本，在 `dist/` 生成安装 ZIP，并更新 `dist/marketplace`。将安装命令中的市场路径替换为 `(Resolve-Path .\dist\marketplace).Path` 即可从本地构建安装。GitHub Actions 在 Windows 上运行单元测试和打包检查。

在有桌面会话和微软雅黑字体的 Windows 上，可以安装 `PySide6-Essentials` 和 `Pillow` 后运行 `python scripts/verify_ui.py`，用示例数据生成 `dist/ui-preview.png`。

## 发布新版本

在要发布的提交中更新 `plugins/codex-usage-meter/meter.py` 和同目录下 `plugin.json`、`.codex-plugin/plugin.json` 的版本。推送与这三个版本号一致的标签即可发版。

```powershell
$version = 'X.Y.Z' # 替换为本次发布的版本
git tag -a "v$version" -m "Release v$version"
git push origin "v$version"
```

GitHub Actions 会检出标签对应的提交，在 Windows 上运行测试。通过后才打包、校验 ZIP，并将安装包发布到 Releases。带后缀的版本标签（如 `vX.Y.Z-rc.1`）发布为预发行版。也可在 Actions 手动运行 **Windows checks and release**，预检测试和打包并下载 ZIP 工件。

## 反馈与贡献

欢迎提交 Pull Request。功能建议和普通故障请通过 [GitHub Issues](https://github.com/yydmw7/codex-tokeny1-meter/issues) 反馈，附上 Windows、Codex 和插件版本及复现步骤。分享日志或截图前，请先移除对话内容、本机路径和认证信息。

安全漏洞请通过 [GitHub 的私密漏洞报告](https://github.com/yydmw7/codex-tokeny1-meter/security/advisories/new) 提交。

## 许可证

本项目采用 [MIT License](LICENSE)。随附的 Dubias 组件保留[上游 MIT 许可证](plugins/codex-usage-meter/dubias/LICENSE)。实现参考见[开源实现对照](plugins/codex-usage-meter/开源实现对照.md)。
