# ArgusAI v0.1.27

- 修复 macOS/Linux 渠道流 sidecar 残留进程阻塞自动更新的问题：为 `--channel-stream-sidecar` 新增 POSIX 父进程 watchdog（父进程退出或 `ppid` 变更后自动退出），在 `StreamSDKAdapter._loop()` 的进程锁内二次检查停止标志消除启动/停止竞态，并传入 `parent_pid`。
- 加固 macOS/Linux 自动更新替换脚本（`install-*.sh`）：补充时间戳 `install.log` 诊断日志，在退出或失败时清理 `.argusai-update-*` 临时目录；`instance_check` 增加 5 秒宽限重试，并仅回收同一可执行文件遗留的 `--channel-stream-sidecar` / `--mcp-tool-proxy` 辅助进程（真实第二个 GUI 实例仍拒绝覆盖）；在实例检查失败或替换/回滚失败时自动重新拉起原应用并展示错误，避免更新失败后应用无响应无法重启。
- 修复本地 ACP Agent 在全部通讯渠道发 `/model` 或点击「刷新」时无回复的 P0 缺陷：移除 `fetch_acp_config_options()` `finally:` 块中误拷贝的未定义 `pool` 释放逻辑（改为直接 `await process.close()`），恢复 `NameError` 导致的渠道模型刷新中断；补齐实机 `fetch_acp_config_options()` 回归测试与 macOS 更新器真实子进程测试。
