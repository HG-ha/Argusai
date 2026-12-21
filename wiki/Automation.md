# 定时任务、持续续跑与主动巡检

[文档首页](Home.md) · [Agent 对话](Agent-and-Sessions.md) · [CLI 参考](CLI-Reference.md)

把需要长期完成的目标交给 Agent，让它建立计划、执行巡检并接续未完成工作。ArgusAI 按时间或事件唤醒 Agent，读取待办与证据后继续推进；定时任务页面用于检查计划、运行历史与通知。

可以直接从悬浮球或完整对话发出任务：

```text
请为已确认的测试服务建立每日巡检计划，每天 9 点执行。
按知识库中的资产范围与检查步骤工作，对照基线保存变化和证据。
只在有重要变化、执行失败或需要我处理时通知，并给出首次运行的核对方法。
```

下面说明如何选择持续方式、触发器与会话，以及怎样核对 Agent 创建的计划。

## 先选择持续方式

| 目标 | 优先方式 | 操作要点 |
| --- | --- | --- |
| 一个明确目标需要连续分析数十小时 | 单轮长时间 Agent 执行 | 核对“单次 Agent 最长运行时间”，维护待办与检查点；CLI 另行设置等待超时 |
| 一项扫描或工具执行很慢，但还要继续其他分析 | 支持后台模式的工具任务 | 保存 `job_ref`，在需要时查状态和结果，不把收据当作最终输出 |
| 每天巡检、事件触发，或在后续多轮继续工作 | 本页的 Cron 持久任务 | 选择触发方式、执行目的地、跨次状态与通知策略 |

三种方式可以组合：某次计划启动一轮分析，分析中把耗时扫描放到后台，后续再次触发时继续读取证据。应分别查看调度记录、Agent 对话与后台工具状态。单轮数十小时是原生循环与时长配置支持的工作方式，不是已经做过相同时长稳定性测试的结论。配置细节见[Agent 单轮长时间执行](Agent-and-Sessions.md#单轮长时间执行与三种持续方式)。

## 先确定任务的执行约定

创建计划前，应明确目标、允许的工具、每次执行的工作量、跨次状态存放位置和通知条件。把较长操作规范存为知识条目，在计划提示词中引用，便于后续维护。

需要模型、外部工具或网络的任务，依赖相应服务可用。调度器必须在线；保存计划本身不会让已关机的电脑继续运行。

## 四种触发方式

在侧栏 **定时任务** 中选择 **新建计划**，设置名称和任务提示词，再选择触发方式。

| 触发类型 | 配置内容 | 适用场景 |
| --- | --- | --- |
| 固定间隔 `interval` | 每次执行之间的间隔秒数 | 周期巡检、后台扫描状态跟踪、定期复查新发现 |
| Cron `cron` | 五字段 Cron 表达式 | 每日、每周或固定维护窗口的检查 |
| 签名 Webhook `webhook` | 触发地址、签名密钥、可选防抖 | 接收外部构建、告警或业务事件，开展后续分析 |
| 文件变化 `file_change` | 文件或目录、匹配规则、递归、轮询和防抖 | 新日志、扫描报告、样本或构建产物出现后分析 |

Cron 日历规则按运行主机的本地时间解释。迁到另一台主机或修改系统时区后，核对“下次执行”时间。固定间隔允许较短周期，但真实巡检通常应使用分钟级或更长间隔，并限制单次工作量。

文件监听按修改时间和文件大小轮询，保存时先建立基线，不会因为目录已经有文件就立即分析全部内容。它适合发现变化线索，不应当作逐字节文件完整性校验。

## 三种运行方式

触发方式和执行对话可分别选择。

| 界面选项 | 字段值 | 上下文如何保留 | 使用建议 |
| --- | --- | --- | --- |
| 每次新建会话 | `new_session` | 每次有独立运行对话；通过任务上下文、知识库、证据和运行记录传递状态 | 独立巡检、批量材料检查，避免占用人工对话 |
| 任务专属会话 | `dedicated_session` | 首次触发建立该任务私有的会话，以后复用 | 长期跟踪一个资产、项目或调查方向 |
| 固定会话 | `session` | 继续指定会话，保留原有历史、待办和检查点 | 当前 Agent 任务续跑、对现有分析安排复查 |

“每次新建会话”不会复制创建它的完整历史。把必要事实写入任务上下文或知识条目，明确证据引用，不要把密码和 API 密钥写进提示词或上下文。运行历史中的“打开会话”指向该次实际执行的对话。

## 创建一项可验证的计划

1. 在 **定时任务 → 新建计划** 填写名称和提示词。
2. 选择触发方式，并填写间隔、Cron、Webhook 或监听路径。
3. 选择每次新建、任务专属或固定会话；固定会话需要明确目标对话。
4. 设置最大执行次数。`0` 表示不按次数限制；试用任务可先设置有限次数，核对行为后再调整。
5. 配置 **成功时通知**、**失败时通知**、**仅变化时通知** 与 **回报创建会话**。
6. 核对无人值守授权，保存后检查启用状态与下次执行时间。
7. 首次运行后打开 **执行记录**，检查结果、状态和运行会话，确认输出与通知符合预期。

运行中的状态可能是完成、失败、等待会话空闲、等待用户决定、等待工具确认或授权阻止。计划列表存在不代表它正在执行；判断应以实际运行记录为准。

## 用 CLI 安排检查并回传产物

本例继续一个已有的审计或分析任务，任务完成后把报告发到配对的 QQ、飞书或其他渠道。软件使用发行包中的 `argusai` 命令。先按[渠道 CLI 配对示例](Integrations.md#用-cli-接通-qq-并绑定一个工作对话)准备模型、`audit-delivery` 对话与收件身份，取得完整 `IDENTITY_ID`。

### 写下验收和交付约定

在本机进入这份工作对话：

```sh
argusai chat --session audit-delivery
```

先提供实际目标、授权范围和现有扫描任务 ID 或材料，再输入以下执行约定。`IDENTITY_ID` 替换为已经核对的配对身份：

```text
这项工作的完成标准以本对话中确认的验收项为准。
后续 cron-report-handoff 计划只检查本任务并推进授权范围内的未完成事项。
每轮先读取 Todo、checkpoint 和已有 job_ref；后台工具仍在运行时只查询状态，不重复启动。
若尚未完成，保存下一步和阻塞原因；没有需要处理的变化时，完成摘要写“无变化”。
若已满足验收，复核证据，把最终报告保存为当前会话沙盒的 reports/final-review.md。
用 channel_send_file 将该文件发给 identity_id=IDENTITY_ID，并记录 delivery_id 到 checkpoint。
后续轮次先查同一 delivery_id，不重复提交同一文件。sent 后再用 channel_send_message 发简短完成通知，保存通知回执。
文件和通知均为 sent 后，调用 cron_set_enabled 停用 cron-report-handoff。
投递 pending/processing 时保留检查点等待下一轮；failed 时保留产物和错误，请我处理。
缺少授权、材料或必要决定时报告阻塞，不把 blocked 或本轮 completed 当成目标已完成。
```

这是 Agent 对话内容，不是命令行脚本。按提示处理需要的确认；退出 CLI 对话时可输入 `/quit`。在渠道发起的交互轮次中，需要 `channel_reply` 时应放在文件提交和回执记录之后，因为它被接受后会结束本轮。

### 创建计划，核对后启用

先保存为停用状态，避免配置尚未核对就开始执行：

```sh
argusai cron add --id cron-report-handoff --name "检查并交付审计报告" --every 600 --destination session --session audit-delivery --disable --prompt "读取本对话的验收与交付约定，检查 Todo、checkpoint 和后台任务状态，继续下一项可推进工作；按约定保存报告、发送渠道文件并检查投递，达成全部交付条件后停用 cron-report-handoff。"
argusai cron list --json
```

核对计划 ID、提示词、`schedule.every_seconds=600`、`destination=session` 和 `session_id=audit-delivery`，再启用：

```sh
argusai cron enable cron-report-handoff
argusai serve run
```

已有桌面或服务宿主在线时，不再另开 `serve run`。固定会话正在交互、执行工具或等待必要确认时，计划可能延期；它不会因此并发启动另一个同会话任务。计划需要工作宿主保持运行，手机无需一直打开聊天窗口。

### 核对执行和投递

在另一终端查看执行记录：

```sh
argusai cron runs cron-report-handoff --limit 10 --json
argusai channels identities --json
```

运行记录中的 `session_id` 指向实际执行会话；本例始终是 `audit-delivery`。需要查看完整结果时重新进入该对话，让 Agent 查询已记录的 `delivery_id`：

```sh
argusai chat --session audit-delivery
```

```text
读取 checkpoint，用 channel_delivery_status 检查最终报告和完成通知的投递回执。
只报告 state、收件身份和 last_error，不重新发送。再核对 cron-report-handoff 是否已经停用。
```

`queued=true` 只表示已接受入队。`pending` 和 `processing` 尚未完成；`sent` 表示平台适配器发送成功，不代表用户已读；`failed` 需核对错误和已经送出的部分。完整说明见[渠道产物回传](Integrations.md#任务完成后回传结果和文件)。用户也可在绑定私聊中发送 `/file reports/final-review.md` 自行取回本例产物。

要立即停止后续检查，可以手动停用并保留记录：

```sh
argusai cron disable cron-report-handoff
```

一次运行显示 `completed`，只说明该次执行结束，计划仍可能等待下一次触发。达到 `max_runs` 才按次数自动停用；按目标结束则需要 Agent 实际调用 `cron_set_enabled(enabled=false)`，或用户手动停用。上面的投递检查点用于避免“文件已排队、本轮已完成”被误认为最终交付已经完成。

### CLI 能配置到哪里

`cron add` 支持触发器、执行目的地、目标会话、标签、启停和高风险授权。当前没有 `--max-runs`、`--context-json`、`--on-change-only`、`--report-to-origin` 或模型选择参数；需要这些字段时，使用 GUI 或在对话中让 Agent 调用 `cron_upsert`，然后用 `cron list --json` 检查保存值。

例如，在创建会话里提出：

```text
为这项工作建立任务专属会话的计划，每隔 30 分钟执行，max_runs=0。
把资产范围、验收项、基线位置和收件 identity_id 保存到任务 context。
启用 on_change_only 和 report_to_origin，保留失败通知。
每次在实际执行会话生成报告，再按约定调用 channel_send_file 发送给指定身份。
完成目标并确认文件发送成功后停用计划；展示保存后的 job_id 和关键字段让我核对。
```

`cron_upsert` 会记录当前 `origin_session_id`；纯 `cron add` 没有“创建对话”，不会自动获得回报来源。`session` 使用目标对话的历史和模型状态；`new_session`、首次建立的 `dedicated_session` 不应假定继承创建者完整历史或当前模型。需要固定模型时，先在固定会话中选择并验证，再使用 `destination=session`；ACP 会话还要核对对应运行时可在无人值守宿主中使用。

## 四类触发器的 CLI 示例

每次 `cron add` 必须且只能选择一种触发器。以下示例都先保存为停用状态，核对提示词、材料路径和授权后，再用 `cron enable 计划ID` 启用。

```sh
argusai cron add --id cron-daily-review --name "每日材料复查" --cron "0 9 * * *" --destination new_session --disable --prompt "读取已保存的授权范围和基线，复核现有材料并保存变化；无变化时摘要写无变化，不发渠道消息。"
argusai cron add --id cron-inbox-review --name "新增报告分析" --watch-path "/absolute/path/to/report-inbox" --glob "*.json" --poll 5 --debounce 10 --destination dedicated_session --disable --prompt "读取本次文件变化事件，只分析所列变化材料，保存结论和引用；不要修改监听目录中的输入文件。"
argusai cron add --id cron-build-review --name "构建完成后复查" --webhook --debounce 5 --destination new_session --disable --prompt "读取本次触发事件的构建信息和已保存范围，检查可用材料并保存报告；没有授权的目标不发送测试请求。"
```

间隔示例见上面的 `--every 600`。文件监听路径须替换为宿主可访问的真实绝对路径；默认递归，单层目录可加 `--no-recursive`。日历计划按宿主本地时间解释。`new_session` 每轮有独立沙盒，`dedicated_session` 复用自己的沙盒；它们都不能把创建会话的相对文件路径当成本轮已有文件。

Webhook 创建命令会显示触发 URL，以及首次创建时的一次性签名密钥。发送端保管密钥，不把它放进 Agent 提示词。丢失后用以下命令轮换，并同步更新发送端：

```sh
argusai cron webhook-secret cron-build-review --yes
```

签名请求格式见[外部事件驱动分析](#外部事件驱动分析)。Webhook 的 HTTP 成功响应表示事件进入队列，不代表 Agent 已执行成功；后续用 `cron runs cron-build-review --json` 验收。默认回环地址只能由工作宿主本机访问，外部构建系统需要经过已配置的可达 HTTPS 入口。

## 长任务持续续跑

持续续跑使用固定会话，把“保存进度 → 再次唤醒 → 继续下一项”串起来。它是多次执行组成的持久任务，每一段仍受运行时间、上下文、资源和授权约束。

可以在当前对话要求：

```text
为当前分析建立持续续跑计划，每隔 10 分钟检查一次，固定到本对话，执行次数不设上限。
每次读取最近 Todo 和 checkpoint，只继续下一项未完成工作，不重复已完成步骤。
大输出保存为产物，只在对话中保留引用与结论。
全部完成后停用这项续跑计划并总结结果。
如果缺失必要信息、等待人工决定或没有有效授权，保持阻塞并通知我，不得猜测或绕过。
```

对应要点是 `destination=session`、当前会话 ID 与 `max_runs=0`。后者表示无固定执行次数上限，不是无条件、永不停止的单轮模型调用。

用户正在该会话交互、会话忙或等待必要人工处理时，调度会延期，不应启动另一个竞争执行。不要为了续跑设置秒级固定会话计划；高频独立检测更适合每次新建会话。

## 自动巡检与主动发现

### 应用上线前防护验证

一次复杂上线审查若需要持续梳理接口、追踪代码和完成多项验证，可在单轮中连续推进，保持待办、阶段报告与证据。耗时扫描交给支持后台模式的工具。发布后复查或每日基线检查则交给 Cron，避免占用同一个交互回合长期等待。

```text
围绕本次预发布变更持续完成应用安全检查。
以现有接口、JS、HAR 和测试账号为输入，按授权范围整理攻击面并验证新增疑点。
对认证、访问控制、输入处理和安全配置分别记录证据及覆盖情况。
每阶段保存 Todo 与 checkpoint；耗时扫描可使用后台任务，保留 job_ref 并最终读取结果。
交付上线前问题、复现条件、修复建议与发布后复查计划。
不要修改生产配置，不把没有证据的推测写成已确认漏洞。
```

这里的“防护”工作包括风险发现、验证、整改建议和复查。应用阻断、规则上线或自动修复如果要执行，应属于明确任务和权限范围，不能由“发现风险”自动推导出生产变更授权。

### 长期内网巡检与事件溯源

内网日常工作适合用 Cron 周期检查已授权资产的暴露面、服务状态与新增被动线索。每次独立巡检可用 `new_session`；长期追踪同一事件、资产组或问题时，用 `dedicated_session` 保留调查上下文；人工正在推进的调查可用 `session` 在合适时间接续。

```text
为授权的内网测试资产建立长期巡检，按已保存基线和检查手册执行。
定期整理服务变化、新增接口、异常流量与现有告警线索，记录时间和证据来源。
把需要进一步调查的问题汇入该任务专属会话，形成时间线、假设与待验证项。
只有重要变化、执行失败或需要人工处置时通知；无变化时安静结束。
需要跨机器操作时，只使用已授权的连接与命令，不将本机结果冒充远端资产状态。
```

日志、流量和样本可共同支持事件溯源，但结论需要对应的时间线和材料。工作台不会凭空获得组织全部资产或日志，也不会把一个线索自动变成已经确认的攻击路径。

### 持续攻防验证

在约定靶场或测试环境中，可把受控验证、检测观察和修复复测组织成周期任务。单轮用于完成一次多步骤验证，后台任务承载耗时工具，Cron 用于在新构建或固定窗口重新检查。

在提示词中记录允许验证的方法、影响上限、检测侧观察方式和停止条件。每次产物应关联到目标版本、验证证据和检测结果；攻击验证与蓝队观察分别记录，避免把工具运行成功等同于检测有效或问题已修复。

### 每日资产变化检查

先保存已授权目标、基线、检查步骤和发现判定方法，再配置日历计划：

```text
每天在约定检查窗口复核知识库中列出的测试服务。
仅使用已授权的基础探针，检查可达性、TLS、请求头与接口变化。
对照上次记录整理新增资产或配置变化，并保存证据。
无变化时安静结束；出现新增风险、执行失败或需要人工处理时通知我。
不扩大目标，不改写流量，不执行修复或服务重启。
```

输出应包括本次范围、对比依据、变化项和证据引用。新线索需要进一步验证时，建立待办，不能只凭“与上次不同”认定为漏洞。

### 代理新流量复核

使用固定间隔检查代理新增流量与被动发现，按接口、状态码或业务路径筛选。把值得调查的请求关联到 Case 或 ReverseJob，定期汇总“新增线索、已核实、仍待确认”三类结果。

### 新报告或样本出现后分析

监听一个指定目录，设置匹配规则和防抖。提示词应要求只处理本次变化涉及的材料，记录输入路径或产物引用，并避免循环改写被监听文件导致重复触发。

### 外部事件驱动分析

Webhook 适合测试构建完成、外部告警或流程事件。默认监听地址为 `POST http://127.0.0.1:8765/api/cron/webhook/<job_id>`（端口随调度器配置），事件发送端需要对接 ArgusAI 的签名格式：

```text
X-ArgusAI-Timestamp: <Unix 时间戳，允许偏差 ±300 秒>
X-ArgusAI-Event-Id: <本事件的唯一标识，可选；缺失时回退取请求体 event_id>
X-ArgusAI-Signature: sha256=<HMAC-SHA256 十六进制结果>

签名内容 = timestamp + "." + 原始请求体字节
```

> **注意**：定时任务 Webhook 的签名原文包含 `timestamp + "."` 前缀，这与[通讯接入 → 通用 Webhook 渠道](Integrations.md#通用-webhook-渠道请求与回调示例)（仅签原始请求体字节）不同。

`curl` 示例（macOS / Linux）：

```sh
URL="http://127.0.0.1:8765/api/cron/webhook/cron-build-review"
SECRET="<创建或轮换时显示的一次性 signing_secret>"
TS="$(date +%s)"
EVENT_ID="build-20261221-001"
BODY='{"event":"build_finished","version":"0.1.25","artifact":"app.tar.gz"}'

SIG="$(printf '%s.%s' "$TS" "$BODY" \
  | openssl dgst -sha256 -hmac "$SECRET" \
  | awk '{print $NF}')"

curl -i -X POST "$URL" \
  -H "Content-Type: application/json" \
  -H "X-ArgusAI-Timestamp: $TS" \
  -H "X-ArgusAI-Event-Id: $EVENT_ID" \
  -H "X-ArgusAI-Signature: sha256=$SIG" \
  --data-binary "$BODY"
```

Python 示例（仅依赖标准库）：

```python
import hashlib, hmac, json, time, urllib.request

url = "http://127.0.0.1:8765/api/cron/webhook/cron-build-review"
secret = "<signing_secret>"
body = json.dumps({"event": "build_finished", "version": "0.1.25"}).encode("utf-8")
ts = str(int(time.time()))
sig = hmac.new(secret.encode("utf-8"), ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()

req = urllib.request.Request(
    url,
    data=body,
    method="POST",
    headers={
        "Content-Type": "application/json",
        "X-ArgusAI-Timestamp": ts,
        "X-ArgusAI-Event-Id": "build-20261221-001",
        "X-ArgusAI-Signature": f"sha256={sig}",
    },
)
with urllib.request.urlopen(req, timeout=10) as resp:
    print(resp.status, resp.read().decode("utf-8"))
```

请求约束与返回状态码：

- 请求体上限为 `24,000` 字节；非 JSON 正文会包装为 `{"text": "..."}`，非对象 JSON 会包装为 `{"value": ...}`。
- `202`：首次入队成功，返回 `{"ok": true, "duplicate": false, "event_id": "...", "queued": ...}`。
- `200`：重复的 `event_id`，返回 `{"ok": true, "duplicate": true, ...}`（不会重复执行）。
- `401`：缺少/过期时间戳（超过 ±300 秒）或签名不匹配。
- `404` / `409` / `413` / `429`：分别为任务不存在、任务已停用、请求体超限、触发队列已满。

签名密钥在创建或轮换时显示，之后隐藏。轮换会使旧密钥失效，需要同步更新调用方。发送端应对同一事件重试复用事件 ID。默认回环监听只适合本机调用；对外暴露需要结合网络边界、认证 HTTPS 反向代理和可达地址配置。

## 无人值守授权和通知

计划创建或启用后，普通工具、待办计划和可自动处理的决策可以继续执行。高风险工具还需要该计划的独立授权；GUI 中有 **自动审批所有操作（含高风险工具）** 及确认流程。授权后该计划后续触发不会逐次再询问；缺失授权时应失败并报告。

会话输入栏的自动审批只影响当前对话，不能替代定时任务的高风险授权。创建会话的显式工具与 MCP 授权也会影响新执行会话；不要用调度获得比原授权更大的权限。

“仅变化时通知”按完成摘要中的约定词抑制通知：当前实现识别 `no change`、`无变化` 或 `安静`。它不会自动对网页、资产或报告做语义差异分析。业务上什么算变化，应在提示词中写清楚，由 Agent 读取并比较已保存的基线；有变化的摘要应写明变化项，避免混入表示静默的约定词。

本机注意通知、回报创建会话和发送到聊天软件是三条路径。“回报创建会话”把结果写回 `origin_session_id`，空闲时可交给该会话 Agent 处理；创建会话正忙时会保留回源记录。固定会话原地执行时，不另向自己发送回源事件。这些选项不会自动把任意报告文件上传到 QQ 或飞书。需要渠道交付时，在执行约定中明确收件 `identity_id`、文件、发送工具和回执检查。

从新的或专属执行会话给既有身份发送文件时，应明确传入该身份 ID，通过当前会话的确认与计划授权执行。发送不会因此把收件人的后续聊天重新绑定到本轮 Cron 会话；不要为了回传文件每轮修改渠道绑定。文件先保存在实际执行会话的沙盒，投递状态也应在该发送会话查询。

需要给已审核计划增加无人值守高风险授权时，使用任务专属授权；撤销不会删除计划：

```sh
argusai cron authorize 计划ID --yes
argusai cron authorize 计划ID --revoke --yes
```

两行分别展示授权与撤销，按实际需要选择一条执行。普通报告交付不应因为使用 Cron 就扩大为任意主机操作授权。

## 让调度器常驻

桌面运行时可以托管计划；无需桌面窗口时，在终端运行：

```sh
argusai serve run --cron-only
```

同时托管通信渠道与计划：

```sh
argusai serve run
```

这是前台服务，终端关闭或进程退出后停止。需要系统级常驻可查看：

```sh
argusai serve install --dry-run
argusai serve status
```

同一数据根目录的宿主应按程序的单实例管理要求运行，避免 GUI 与另一个服务竞争。源码环境注册系统服务后，不要随意移动仓库或重建对应解释器。完整命令见[CLI 参考](CLI-Reference.md)。

## 检查和停止

在 GUI 关闭某项计划的启用开关可以暂停后续触发。删除计划会永久删除该计划及其运行历史，保留调查依据时优先暂停并导出所需材料。

CLI 可以先查看再操作：

```sh
argusai cron list
argusai cron --help
```

任务没有触发时，依次查看：宿主是否在线、计划是否启用、下次执行时间、目标会话是否忙、事件是否已排队、监听路径或签名是否正确、高风险授权是否缺失。不要仅通过提高频率来排查。

## 本页源码依据

- [任务模型与调度](../argusai/core/assistant/cron.py)
- [Cron CLI 参数](../argusai/cli/commands/cron.py)
- [Agent 计划工具与回源字段](../argusai/core/tools/assistant_cron_tools.py)
- [执行、通知与回源](../argusai/gui/assistant_cron.py)
- [Webhook 与文件变化触发](../argusai/core/assistant/cron_triggers.py)
- [定时任务界面](../argusai/webui/src/components/CronPanel.vue)
- [续跑与授权技能](../argusai/skills/assistant-cron/SKILL.md)

继续阅读：[企业工作流](Enterprise-Workflows.md) · [集成](Integrations.md) · [故障排查](Troubleshooting.md)
