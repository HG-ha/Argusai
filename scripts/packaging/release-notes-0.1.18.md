# ArgusAI v0.1.18

- 新增出口代理与双平面网络策略（设置 → 出口代理与网络）：支持 `http://`、`https://`、`socks5://`、`socks5h://` 及 `host:port:user:pass` 格式直贴，默认远端解析 DNS（`socks5h://`）以防止源 IP 与本地 DNS 泄露，并提供连通性与出口 IP 一键自检。
- 目标测试出口代理全链路生效：自动覆盖内置扫描、Playwright 托管浏览器、被动 MITM 抓包上游、内置安全工具，并默认无感透明注入沙箱 Shell、Python、Node、JVM 与常用 CLI（`curl`/`ssh`/`nmap`/`dig`/`whois`/`ping` 等），macOS 下可选开启 `sandbox-exec` 内核防直连围栏。
- AI 端点网络与目标出口代理完全解耦：默认跟随系统代理且自动规避内置 MITM 抓包自环，支持全局策略与单端点独立覆盖；新增 `argusai scan --proxy`、新建扫描代理覆盖与助手顶栏「出口代理」状态徽章。
- 本地 Agent 运行时新增 Antigravity ACP 预设，改进 POSIX 环境下的二进制探测。
- 修复 HTML 扫描报告自动转义与中文 locale 规范化问题，优化 macOS 输入法（IME）按键防误触及工作台界面与弹窗细节。
