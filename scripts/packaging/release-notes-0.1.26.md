# ArgusAI v0.1.26

- macOS 桌面应用环境 PATH 补全：为本地 ACP 运行时发现/启动及 `skill_run_script` 新增零子进程 `effective_runtime_path()`，自动补充 `~/.local/bin`、Homebrew、NVM、Cargo、Bun 等常见用户目录，解决 Finder/程序坞启动的 `ArgusAI.app` 漏检 `agy`、`agent`、`npx` 与 `node` 的问题。
- 通讯渠道回调与卡片全面加固：修复 QQ 按钮回调与原生流式回复误传 `interaction:<uuid>` 作为 `msg_id` 导致的 HTTP 400（复用新鲜真实 `msg_id` 并在失效时回退主动消息）；为 Discord（`ix:` + ACK 容错）、Slack（`cb:` / `thread_ts` 校验）、Telegram（ACK 容错）、QQ（ACK 失败不丢点击）、飞书 Webhook（`toast` 响应）与通用 Webhook（`Content-Length` 校验）补齐回调保护；`/help` 新增按权限生成的快捷操作按钮（QQ 升级内联键盘、企业微信升级 `template_card`，微信/钉钉跳过避免冗余 token 行）；按钮超上限时在正文保留 `/act` token，并拦截跨会话的旧 ACP `/model` 卡片。
- ACP 渠道 `/model` 自动刷新最新模型：在渠道 `/model` 查询时按 5 分钟 TTL 自动向本地 Agent 重新拉取官方模型列表（失败时回退缓存并提示），模型卡片新增「刷新」按钮，不再必须回到桌面端重新检测。
- 思考级别映射修复：修复 `/think none` 与 `effort="none"` 语义反转的问题；为 Gemini OpenAI 兼容层收敛不支持的 `max`/`xhigh` 档位；为 Anthropic 旧版 budget 模式补齐 `budget_tokens < max_tokens` 钳制防 400；对齐渠道/CLI `/think` 别名表；当本地 ACP Agent 未暴露或不支持思考选项时如实回显未同步提示。
- 界面与 CI 优化：补齐侧边栏「技能」入口在暗色、激活与浅色主题下的绿色图标底框；将 `build-shell` 拆为独立 5 平台并行任务，并在推送 `main` 时自动跳过已有同 commit `v*` 标签的重复预发布构建（macOS 流水线耗时由约 `3h49m` 缩短至约 `2h03m`）。
- 技能市场与滚动渐进加载：技能页左侧列表改为滚动渐进加载（初始 30 条，滚到底自动追加或点击「显示更多」，并支持路由/新建/安装后自动展开定位）；新增「技能市场」弹窗（支持 `skills.sh` 在线搜索与任意 GitHub `owner/repo` 仓库浏览，在线预览 `SKILL.md` 与伴随资源，自动把同级 `.md`/`.txt` 文档映射进 `references/`，复用安全 ZIP 流程安装且绝不自动执行脚本）；同时向主 Agent 注册 `skill_marketplace_search`、`skill_marketplace_preview`（只读）与 `skill_marketplace_install`（高风险确认、限制只读子 Agent，安装后热重载并刷新 UI）。
