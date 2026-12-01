# 安装与环境准备

[文档首页](Home.md) · [快速开始](Quick-Start.md) · [构建发行包](Build-and-Release.md)

GUI 发行包包含桌面工作台与完整命令行；CLI / Shell 包适合终端、服务器和 SSH 环境。源码环境用于开发与调试。正式版本以[安装页](https://argusai.sh/install)和 [GitHub Releases](https://github.com/HG-ha/Argusai/releases/latest) 为准。

## 一键安装

以下命令安装 CLI；需要桌面版时，将 `cli` 改成 `gui`。

Windows PowerShell：

```powershell
& ([scriptblock]::Create((irm https://argusai.sh/install.ps1))) -Edition cli
```

macOS / Linux：

```sh
curl -fsSL https://argusai.sh/install.sh | sh -s -- cli
```

脚本识别本机系统与架构，读取正式发行清单，下载后校验 SHA-256。可先查看 [install.ps1](https://argusai.sh/install.ps1) 或 [install.sh](https://argusai.sh/install.sh)，也可在[安装页](https://argusai.sh/install)直接下载。

CLI 安装完成后，重新打开终端运行 `argusai --help`。Windows 脚本会添加用户级命令入口；macOS / Linux 将入口放在 `~/.local/bin`，需要在 `PATH` 中包含这个目录。macOS GUI 安装到 `~/Applications/ArgusAI.app`，Windows GUI 打开安装向导，Linux GUI 可通过 `argusai --gui` 启动。

### 卸载 CLI

通过官网脚本安装的 CLI 可使用下面的命令预览并执行卸载。

```sh
argusai uninstall --dry-run
argusai uninstall
```

第一条列出将移除的版本目录和启动入口。第二条在确认后执行。无人值守环境用 `argusai uninstall --yes` 确认，配合 `--json` 可读取结果。Windows 上卸载会等 CLI 进程退出后执行，命令会给出结果文件路径。macOS 和 Linux 保留共享的 `bin` 目录和 PATH 配置。

卸载保留配置、模型端点、会话和工作区。若用户数据位于待卸载的程序目录内，须先迁出。在这套 CLI 上安装过后台服务时，先运行 `argusai serve uninstall`，再卸载 CLI。手动解压的便携包使用原解压目录管理，通过包管理器安装的版本用同一个包管理器卸载。Windows 桌面版使用系统的应用卸载入口。

## 发行包

从 [GitHub Releases](https://github.com/HG-ha/Argusai/releases) 下载与你的系统、架构和版本形态匹配的产物及 `.sha256` 文件。下文文件名中的 `VERSION` 需替换为选定的正式版本号。

| 平台 | GUI 桌面版 | CLI / Shell 版 | GUI 额外运行环境 |
| --- | --- | --- | --- |
| Windows x64 | `ArgusAI-VERSION-win-x64-setup.exe` | `ArgusAI-VERSION-shell-win-x64.zip` | WebView2 Runtime |
| Windows ARM64 | `ArgusAI-VERSION-win-arm64-setup.exe` | `ArgusAI-VERSION-shell-win-arm64.zip` | 原生 WebView2 Runtime 与 Microsoft .NET Desktop Runtime |
| macOS Apple Silicon | `ArgusAI-VERSION-macos-arm64.dmg` | `ArgusAI-VERSION-shell-macos-arm64.tar.gz` | 对应 macOS 环境；桌面自动化另需权限 |
| Linux x64 | `ArgusAI-VERSION-linux-x64.tar.gz` | `ArgusAI-VERSION-shell-linux-x64.tar.gz` | GTK、WebKitGTK 等桌面运行库 |
| Linux ARM64 | `ArgusAI-VERSION-linux-arm64.tar.gz` | `ArgusAI-VERSION-shell-linux-arm64.tar.gz` | 对应 ARM64 发行版的 GTK、WebKitGTK 等桌面运行库 |

这些是自动工作流目前配置的发布平台。其他架构应在对应环境中从源码运行或自行构建，不能仅修改文件名来转换架构。

### 校验下载文件

将产物与对应 `.sha256` 放在同一目录。校验用于确认文件与公布摘要一致。

Windows PowerShell：

```powershell
Get-FileHash .\ArgusAI-VERSION-win-x64-setup.exe -Algorithm SHA256
Get-Content .\ArgusAI-VERSION-win-x64-setup.exe.sha256
```

比较两者的哈希，不要把摘要文件中的文件名也纳入比较。

Linux：

```sh
sha256sum -c ArgusAI-VERSION-linux-x64.tar.gz.sha256
```

macOS：

```sh
shasum -a 256 -c ArgusAI-VERSION-macos-arm64.dmg.sha256
```

### Windows

运行与系统架构匹配的 NSIS 安装包，按安装器完成安装，然后从开始菜单或桌面入口打开。缺少 WebView2 Runtime 时，先安装对应架构的运行时再启动。Windows ARM64 还需要原生 Microsoft .NET Desktop Runtime；缺失时 WinForms 桥接无法初始化。

企业设备可能对未知程序、脚本或浏览器运行时有限制。按组织的软件准入流程处理，保留被拦截的错误和版本信息用于排查。

### macOS

打开 DMG，将应用拖到 Applications。当前 CI 的 macOS 产物使用临时签名，没有 Developer ID 公证；Gatekeeper 可能限制首次运行，应按系统提示和组织要求核实来源。自行分发的签名与公证流程见[构建与发布](Build-and-Release.md)。

需要桌面观察或输入自动化时，在系统设置中授予对应的辅助功能、屏幕录制权限。只做离线文件分析时，可以先不启用这些能力。

### Linux

解压 tar.gz 后进入版本目录，启动桌面：

```sh
tar -xzf ArgusAI-VERSION-linux-x64.tar.gz
cd ArgusAI-VERSION-linux-x64
./ArgusAI --gui
```

ARM64 系统将文件名和目录名中的 `linux-x64` 替换为 `linux-arm64`。

交互终端中直接执行 `./ArgusAI` 会进入交互控制台。Linux 桌面依赖按发行版准备；Ubuntu 示例：

```sh
sudo apt-get install libgtk-3-0 libwebkit2gtk-4.1-0 \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-soup-3.0
```

Linux 发布包包含 Python 的 GTK 桥接与相应 typelib，系统仍需提供 GTK、WebKitGTK 及其运行库。应在实际目标发行版上验证兼容性；缺少共享库时记录错误，不要用不同架构或其他发行版的二进制文件替代缺失库。源码环境需要额外的开发依赖，见下节。

### 自动检查与安装更新

包含自动更新功能的桌面发行包会在启动后检查官网版本清单；也可在“设置 → 软件更新”中点击“检查更新”。检查和下载可以在后台进行。确认新版本后下载安装包，程序会核对平台、文件大小和 SHA-256，校验失败时不会进入安装。

下载完成后，选择“安装并重启”。有运行中的 Agent、扫描、代理或其他活动工作时，先完成或停止相应工作，再重试安装。Windows 会通过系统权限提示启动安装器；macOS 和 Linux 需要安装目录可写。安装过程保留旧程序备份，应用配置、会话与数据目录不随程序目录替换。若自定义数据位于安装目录内，先用设置中的迁移功能移到安装目录外。

包含缓存回收修复的版本会在启动时清理更新专用缓存中已经安装的版本及更早版本的安装包、安装脚本和有效下载记录。尚未安装的新版本或失败后待重试的安装包继续保留；日志、安装结果和旧程序备份保留用于排查与恢复。`0.1.4` 至 `0.1.7` 的发行包没有这项自动回收逻辑。

Windows 旧客户端若在“安装并重启”时提示更新助手提前退出，按[更新安装故障处理](Troubleshooting.md#windows-更新助手提前退出)手动完成本次安装。

安装目录不可写、当前平台没有发行包，或使用源码环境时，按页面提示打开下载目录或 GitHub Release 手动更新；源码环境仍通过 Git 和依赖管理器升级。更新检查读取官网静态清单，安装包从对应 GitHub Release 下载，不需要配置 GitHub 令牌。早期发行包没有内置更新入口，需要先手动安装包含该功能的新版本。

## 从源码运行

### 基础依赖

| 依赖 | 用途 |
| --- | --- |
| Python 3.12+ | 应用与 Python 内核；发布 CI 使用 Python 3.12 |
| uv | 安装锁定依赖、运行项目命令 |
| Node.js 18+ 和 npm | 安装与构建 Vue 前端；发布 CI 使用 Node.js 22 |
| 系统桌面运行库 | WebView2、macOS 系统组件或 Linux GTK/WebKitGTK |

从仓库根目录执行以下命令。命令在 PowerShell 和常见 Unix 命令行环境中均可使用：

```sh
git clone https://github.com/HG-ha/Argusai.git
cd Argusai
uv sync --locked
npm --prefix argusai/webui ci
npm --prefix argusai/webui run build
uv run argusai --gui
```

`uv sync --locked` 使用现有锁文件，不会静默替你重新选择依赖版本。前端必须先构建，pywebview 才能加载 `argusai/webui/dist`。

要修改前端代码，可以另开终端启动 Vite：

```sh
npm --prefix argusai/webui run dev
```

Vite 页面用于前端开发；需要真实 Python 桥接的功能仍依赖桌面宿主。发布构建使用 `npm run build`。

### Linux 的 Python 图形后端

Linux 构建使用 GTK 3、WebKitGTK 4.1、Soup 3 与 Cairo。项目为 Linux 单独锁定 PyGObject 3.50.2，并由它引入 Pycairo；此版本使用 `gobject-introspection-1.0`，可配合 Ubuntu 24.04 的系统开发库。Windows 和 macOS 不安装这组 Python 依赖。

Ubuntu 24.04 从源码安装前，先准备开发库，再同步锁定依赖：

```sh
sudo apt-get install build-essential pkg-config python3-dev \
  libgirepository1.0-dev libcairo2-dev libffi-dev \
  libgtk-3-dev libwebkit2gtk-4.1-dev \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-soup-3.0
uv sync --locked
uv run python -c "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1'); gi.require_version('Soup', '3.0'); gi.require_foreign('cairo'); from gi.repository import Gtk, WebKit2, Soup; import webview.platforms.gtk; print('GTK/WebKitGTK backend available')"
```

应使用运行或构建 ArgusAI 的同一个 Python 完成自检。仅安装系统的 `python3-gi`，不会自动把它提供给独立 Python 或 uv 虚拟环境。若缺少 `gi`、Cairo、typelib 或共享库，先核对该环境与系统依赖，再按 [pywebview 官方 Linux 安装说明](https://pywebview.flowrl.com/guide/installation.html)补齐。`build.py` 会在编译前检查完整 GTK 后端，封包时检查 Python 原生桥接与必要 typelib。版本选择依据见 [PyGObject 3.50.2 官方源码](https://download.gnome.org/sources/pygobject/3.50/pygobject-3.50.2.tar.gz)。

### 验证安装

```sh
uv run argusai version --json
uv run argusai --help
uv run argusai doctor
```

预期版本为当前源码版本，帮助列出 CLI 命令，诊断输出指出已配置与缺失的环境。诊断发现可选工具缺失时，先判断是否需要该功能。

## 首次配置

### AI 端点

在设置页填写 AI 服务地址、协议、模型与凭据。先测试连接，再用一个非敏感短消息测试对话。凭据只保存在用户级配置中，不要放到仓库、截图或问题报告。

CLI 提供 `ai providers`、`ai list`、`ai add` 等命令；涉及密钥时建议通过设置页输入，避免出现在终端历史和进程参数中。用法见[CLI 参考](CLI-Reference.md)。

### 数据目录

选择用于任务、会话、证据、样本和知识库的本地数据目录。历史记录与目录绑定，换用户环境、改变目录或用不同配置启动，都可能看到不同的记录。

需要迁移时使用软件提供的数据目录迁移流程；不要在程序运行时手动搬运数据或日志。目录、凭据和留存边界见[数据与安全](Data-and-Safety.md)。

### 浏览器与外部工具

浏览器功能默认探测系统 Chrome。Playwright 的驱动和浏览器环境应按诊断与设置提示准备，不需要为了启动界面就安装所有浏览器。

按计划使用的功能准备外部工具：

| 功能 | 常用环境 |
| --- | --- |
| JS/WASM 分析 | 按需安装的 Node.js、JS 工具或 WABT |
| Android 分析 | JADX、APKTool；动态操作需要 adb 可见的已连接设备 |
| 原生二进制分析 | Ghidra、capa、yara；动态操作按需使用 Frida |
| 外部扫描 | 所需的 nuclei、ffuf、sqlmap 等工具及其授权范围 |
| 桌面自动化 | 对应 OS 能力与权限 |

工具可以通过 PATH 或设置中的路径发现。相关操作见[逆向工作台](Reverse-Workbench.md)与[集成](Integrations.md)。

## 离线与企业内网

应用本地保存工作资料，但模型请求会发往配置的端点，搜索、下载、通信渠道和带外验证也可能联网。

内网部署前准备依赖与模型服务，明确允许访问的域名和工具来源。按需运行时不能在完全离线时首次下载；已有运行时也应先检查版本和健康状态。企业使用建议先用脱敏材料验证，参见[企业工作流](Enterprise-Workflows.md)。

## 常见安装问题

| 现象 | 排查方向 |
| --- | --- |
| 找不到 `argusai` | 源码环境使用 `uv run argusai`；确认工作目录含 `pyproject.toml` |
| 找不到 `webui/dist/index.html` | 安装 npm 依赖并构建前端 |
| `uv sync --locked` 报锁文件不一致 | 核对分支与文件是否完整；开发者更新依赖后应同步锁文件 |
| GUI 空白或 WebView 初始化失败 | WebView2 / WebKitGTK、系统 WebView、图形环境与错误日志 |
| 模型测试失败 | 地址、协议、模型、凭据、网络与服务端错误 |
| 设备列表为空 | 在外部先验证 adb 连接；软件不会自动启动模拟器 |

更多问题见[故障排查](Troubleshooting.md)。


## 桌面版与 Shell 版

桌面版同时提供 GUI 和命令行；Shell 版保留命令行服务，不包含图形工作台和桌宠。服务器和 SSH 环境可选择名称中带 `shell` 的便携包，按操作系统和 CPU 架构下载。不要用桌面安装器覆盖 Shell 目录。

Windows 解压 ZIP，macOS/Linux 解压 tar.gz 后，进入包含 `ArgusAI-shell.exe` 或 `ArgusAI-shell` 的目录运行：

```powershell
# Windows
.\ArgusAI-shell.exe chat
.\ArgusAI-shell.exe ai --help
.\ArgusAI-shell.exe update --check
.\ArgusAI-shell.exe update --download
```

```bash
# macOS / Linux
./ArgusAI-shell chat
./ArgusAI-shell channels --help
./ArgusAI-shell update --download
```

`update --download` 从官网读取正式版本信息，从 GitHub 下载对应 Shell 包并校验 SHA-256。下载完成后会显示文件路径；停止旧进程，将新包解压到新目录后运行。用户数据沿用原数据目录，不要把个人配置放入安装目录。预发布包用于测试，不会成为正式更新源的最新版本。

Shell 包仍需按功能准备外部运行时，例如浏览器、Node.js、逆向工具和 ACP Agent。移除 GUI 不会把这些依赖打进便携包；诊断方法见命令行手册中的 `doctor`。
