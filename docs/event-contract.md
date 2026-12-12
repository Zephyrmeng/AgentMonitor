# Agent Monitor 统一事件协议 V1

**冻结范围**为单台 Mac、单个权威中继与多个只读客户端共享的观察协议。采集器发送事件，中继串行归约并发布快照，手机读取快照和增量。字段、必填性和枚举以 [JSON Schema](../shared/protocol/schema.json) 为准，状态转移以 [Python 参考实现](../shared/protocol/reducer.py) 为准。[场景夹具](../fixtures/events/)按数组顺序模拟实际到达顺序。

## 三个独立维度

| 维度 | 字段 | 客户端含义 |
| --- | --- | --- |
| 工作状态 | 每个 run 的 `work_state` | 当前回合有证据支持的执行状态。值为 `running`、`approval_requested`、`awaiting_reply`、`idle`、`turn_ended`、`completed`、`failed`、`cancelled`、`unknown`。 |
| 链路健康 | `link_health` | 优先级从高到低为客户端连接已断开 `relay_disconnected`、重连后等待同步或从未见心跳 `unsynced`、心跳年龄严格超过 90 秒 `collector_stale`、其余 `online`。阈值可配置，恰好 90 秒仍在线。 |
| 数据新鲜度 | 版本、游标和四个时间 | 分别表达中继出图、Mac 最后心跳、业务观察覆盖时点、客户端收图时点。客户端并列展示工作状态与链路健康。 |

链路变化只影响链路标记。心跳、轮询、重复收图、手机离线均保留原工作状态和待处理队列。V1 所有线上时间采用 UTC RFC3339 大写 `T`、末尾 `Z`，允许 1–6 位小数秒，使用有效日历日期。比较时解析为时间值。

## 采集事件与归属

`MonitorEvent` 包含 `protocol_version=1`、`event_id`、`producer_id`、`producer_epoch`、`seq`、`observed_at`、`event_type` 和 `payload`。可选 `is_replay` 默认为 false。采集时确定观察时间，重发时保留原 ID、序号和观察时间。`collector.heartbeat` 独立使用 `HeartbeatPayload`，必填 `{"status":"alive"}`，并支持可选的只读配额与用量摘要 `usage_summary`。业务事件使用以下归属字段。

| 字段 | 生产与消费约定 |
| --- | --- |
| `source` | 运行来源为 `codex_cli`、`codex_desktop`、`antigravity` 或 `claude_code`。观察同一 run 的多个生产者沿用该来源。 |
| `project_id`、`worktree_id` | 使用项目配置的显式项目映射。工作树有独立的脱敏 ID，未知填 null。共享目录、相同任务名称或时间相近均不足以建立关联。 |
| `task_id`、`task_id_confirmed` | 有业务任务依据时发送 ID 和 true。缺少依据时发送 null 和 false，快照按项目内的独立 session 分组。 |
| `run_id`、`parent_run_id` | 每个执行实例在权威流内唯一。只有 launcher 或来源提供明确父子关联时才填父 ID，缺少依据填 null。父运行可晚于子运行出现。 |
| `session_id`、`turn_id` | 使用有依据的稳定标识，每个新回合使用新 turn ID。等待与结束事件均绑定具体回合。 |
| `request_id` | 保留请求标识，来源未提供时显式填 null。普通活动通常填 null。 |
| `capabilities` | 每次业务观察携带 `approval_wait` 与 `parent_relation`，值为 `supported`、`unsupported` 或 `unknown`。反映来源覆盖能力；单次状态仍须有直接证据。 |
| `error_code` | 仅 `tool.failed` 必填，枚举为 `timeout`、`nonzero_exit`、`denied`、`unavailable`、`other`。 |

V1 对每个 run 固定来源、项目、工作树、任务与确认标记、父 run 和 session。复用 run ID 却携带冲突归属的事件只进时间线，不能移动任务、改变能力或清除等待。需要修订归属时，由权威端用纠正后的来源映射重建并发布更高版本的全量快照。Antigravity 缺少观测证据时可发送 `run.observed` 和两个 `unknown` 能力；首次观察的工作状态为 `unknown`。能力字段不推导运行状态或父子关系。

### 可选的自然语言展示字段（v0.9.0）

| 字段 | 事件与快照位置 | 文本长度 |
| --- | --- | --- |
| `project_name` | 业务事件 payload、Run、Project | 1–64 个 Unicode 码点 |
| `task_title` | 业务事件 payload、Run、TaskGroup。未确认任务的 payload 和 Run 只能省略此键或填 null | 1–80 个 Unicode 码点 |
| `run_title` | 业务事件 payload、Run | 1–80 个 Unicode 码点 |

三个字段都允许省略或填 null。字符串可含中文、英文、数字、标点、emoji 和内部空格，必须单行且首尾无空白。禁止 C0/C1 控制字符（含 DEL）、Unicode 换行与段落分隔符、未配对的代理码点。心跳及其他对象仍使用各自的封闭字段表。协议版本仍为 1，快照保持 `read_only=true`，原 ASCII ID 继续用于去重、归属、路由和深链。

每个 run 的三个字段分别记录已采用的值、该值的观察位置和各生产者流已见的最高 seq。身份一致且生产者位置无冲突的非空字段可以补齐缺失值。每次这样的观察都推进该字段在本流的高水位，包括因跨流时间较早而未被采用的观察。已有值只接受超过本流此前高水位的更新，跨流还须晚于已采用值的 observed_at。省略和 null 均保留原值及高水位。工作状态、回合和告警仍按原规则独立归约。单纯补标题可产生普通快照更新，历史重放保持静默。

快照只输出有值的键。已映射的 Project 从项目内全部 run 选择项目名，允许项目更名。未映射的聚合桶 `project-unmapped` 始终省略 Project.project_name，各 run 保留各自的目录展示名。TaskGroup 从同项目、同任务的已确认 run 选择任务标题。分组取名按该字段最后接受的 observed_at 取最新值，同时刻取 ASCII run_id 字典序较大者。同值的更新也刷新该字段的观察时间。

采集器在截断前审查整段候选文本。凭据检查覆盖 GitHub、GitLab PAT、Stripe live/test 密钥、Slack、npm、PyPI、Hugging Face、JWT、Bearer、私钥头、带凭据的 URL 和敏感键值等可识别格式。路径检查拦截常见系统根目录（如 `/Users/`、`/Volumes/`、`/home/`、`/etc/`、`/private/` 等）、家目录 `~/`、Windows 盘符与 UNC 共享以及行首/空白后的裸根路径，同时允许标题中保留正常的斜杠词组（如 `HTTP/WS`、`读/写（浅/深色）`）与普通文件名描述，避免误杀自然语言标题。命中上述凭据、系统路径、命令、源码或栈标记即丢弃整个候选值。安全文本折叠空白并剔除控制字符，超长时保留前缀并以 `…` 收尾。

Codex 优先审查显式 `run_title` 或 `title`。UserPromptSubmit 从 prompt 提取标题时，凭据检查覆盖整个 prompt。仅当**首条非空行**以 1–6 个井号加空白开头，或以“标题”“任务”“Title”“Task”加中英文冒号开头时，才取标记后的内容，按 80 码点上限审查。普通单句、未标记的首行以及它后面的标题都不产生 prompt 标题。子实例可使用来源提供的角色或描述。Antigravity 只取明确的标题字段。Launcher 审查 runner 的 `--title` 和 `--task-title`。现有 runner 的 `--reason` 是本地模型选择理由，新回执省略该字段。导入历史回执时，其中的 `reason` 也经相同审查，可作为实例标题后备。

项目名优先取 `workspaces[cwd].project_name`，Launcher 也支持 `aliases.project_names[project_id]`，之后才取本地目录末段。内容过滤由生产者在入队前执行，Schema 只验证结构、字符及长度。

读取标题须在每次 `GET /api/v1/snapshot`、`GET /api/v1/events` 和 `/ws/v1/stream` 的 WebSocket 握手中声明 `X-Agent-Monitor-Features: display_titles`。特性名按逗号分隔，忽略首尾空白和大小写，按完整名称匹配。未声明该特性的 V1 客户端始终收到符合旧封闭 Schema 的内容，省略 `project_name`、`task_title`、`run_title` 三个键。协商覆盖 HTTP 快照和历史，以及 WS 的 `snapshot`、`snapshot_update`、`critical_update`（含 alert_event）、`replay_events` 和 `cursor_reset_required`。新旧订阅可同时读取同一权威流，各连接独立协商。中继归约和 SQLite 均保留完整标题。

### 实时细粒度活动态与本地配额摘要（`live_telemetry`）

协议在保持 `protocol_version=1`、`read_only=true` 与全部对象 `additionalProperties: false` 的前提下，扩展三类向后兼容观测字段：

1. **来源枚举扩展**：`Source` 新增 `claude_code`（支持 Claude Code 只读生命周期 Hook）。
2. **实例实时活动态**：`RunPayload` 与 `Run` 新增可选可空字段 `activity`（`ActivityKind` 枚举：`thinking`、`reading`、`searching`、`editing`、`executing`、`testing`、`browsing`、`delegating`）与 `activity_detail`（复用 `NullableDisplayTitle`，1–80 码点单行脱敏进度，如仅保留文件 basename 或测试套件名）。`Reducer._Run` 仅按当前活跃回合 `_Order` 新鲜度更新 `activity` 与 `activity_detail`；切换活跃而未附带新 `activity_detail` 时清空上一工具的进度文本；当回合进入任意终态（`turn_ended`、`completed`、`failed`、`cancelled`）、收到 `run.idle` 或切换到新回合时，自动归空两者；`Run.view()` 仅在非空时输出对应键。
3. **只读配额与今日用量摘要**：`HeartbeatPayload` 与 `MonitorSnapshot` 新增可选可空字段 `usage_summary`（`UsageSummary`），包含 `captured_at`（`UtcTime`）与最多 8 项 `sources`（`UsageSourceSummary`：`source`、0–100 数值型 `window_5h_used_pct` / `window_7d_used_pct`、对应 `UtcTime` 重置时刻，以及非负 64 位整数 `today_total_tokens`、`today_input_tokens`、`today_output_tokens`、`today_cached_input_tokens`）。`Reducer` 仅在收到非空 `usage_summary` 时按 `(captured_at, observed_at)` 新鲜度更新最新副本；后续普通无摘要心跳保留已有摘要；从未收到摘要时快照省略 `usage_summary` 键。

客户端通过 `X-Agent-Monitor-Features: display_titles,live_telemetry` 协商启用上述遥测扩展。未声明 `live_telemetry` 的旧版客户端读取快照、历史页或任何 WebSocket 帧时，中继自动剥离 `activity`、`activity_detail`、`usage_summary`（参见 `strip_telemetry_fields_event` / `strip_telemetry_fields_snapshot`），并将旧客户端未知的 `claude_code` 来源降级为 `codex_cli`，与 `display_titles` 独立正交组合。

旧采集器和旧夹具可直接用于新中继。较旧版本的中继若对未知扩展字段返回 422，新版发送器执行最多两级自动降级重试：若批次含 `live_telemetry` 扩展（`activity`、`activity_detail`、`usage_summary` 或 `claude_code` 来源），先剥离遥测扩展并将 `claude_code` 降级为 `codex_cli` 重试一次，从而完整保留支持 `display_titles` 中继上的自然语言标题；若仍返回 422 且含展示字段，再移除三个可选标题键重试一次，始终保留整批事件的 ID、序号、观察时间和排空提示。收到 2xx 后才确认出队，失败沿用原退避，持久队列保留原始事件。升级后重新导入同一 Launcher 回执时，若队内旧事件仅缺展示字段，保留首次入队的原文及在途批次。

## 状态转移、等待与迟到事件

| 事件类型 | 对归约结果的影响 |
| --- | --- |
| `run.observed` | 首次登记实例，同一当前回合的新鲜观察可更新能力。其他回合的观察保留当前回合、状态、能力与等待项，可按字段顺序补充展示文本。 |
| `run.started`、`turn.started`、`tool.started`、`tool.finished` | 新鲜且回合开放时记为运行。已打开的等待项继续显示。 |
| `tool.failed` | 开放回合按活动归约为运行，并按观察顺序保留最近工具错误的事件 ID、turn ID、时间与分类。等待项继续显示，后续工具成功仍保留错误记录。 |
| `run.idle` | 有明确空闲证据时记为 idle。 |
| `approval.requested`、`reply.requested` | 打开审批或等待答复；当前开放回合优先显示队列中最高优先级等待项的状态。 |
| `approval.resolved`、`reply.received` | 关闭精确匹配且类型对应的等待。匹配成功且属于新鲜的当前开放回合时，基础状态转为运行。 |
| `activity.confirmed` | 来源确认对应请求恢复执行时，可用可选字段 `payload.wait_state` 指定 `approval_requested` 或 `awaiting_reply`。省略时，仅在同键恰有一个未解决项时消解并记录该类型。若两类并存或均不存在，保留队列且不写解决记录。 |
| `turn.ended` | 封闭本回合，表示本轮交互已结束。单次 Stop 或本轮输出结束只能按已证实的回合语义映射。 |
| `run.completed` | 仅在明确的任务完成事件或可靠的业务完成依据下发送。可将同回合的 `turn_ended` 细化为 `completed`。 |
| `run.failed`、`turn.failed`、`stop_failure`、`run.cancelled` | 明确失败或取消证据封闭回合，也可细化 `turn_ended`。已接受的具体结果 completed、failed、cancelled 固定，冲突结果保留在时间线。 |

等待绑定为 `(run_id, session_id, turn_id, request_id)`，解决时同时检查等待类型和 run 的固有归属。null 只匹配 null。每个请求键在同回合、同等待类型下只用一次。无请求 ID 且无法区分多个同类请求的来源，须由适配器保留不确定性，不能猜测哪个请求已解决。类型明确时，即使解决事件先到，也要记住解决记录，晚到的同键请求只进时间线。

已接受的回合终态（`turn.ended`、`turn.failed`、`stop_failure`）按本回合的请求键结算等待。无键终态自行结算顺序允许的同回合无键等待。采集器只为其余已知绑定生成伴随解决事件。

采集器在同一事务中先写伴随事件，最后写原始终态。所有会话和回合终态都占一个 FIFO 槽位。容量为 N 时，单次 hook 最多写入 N−1 条伴随事件；容量为 1 的空队列直接接收终态。受保护的在途事件或其他不可淘汰事件导致空间不足时，整组回滚。回合终态仍遵循 V1 精确键规则，接收端此前已见、且伴随事件被截断的其他键会继续显示，直到收到适用的解决事件或会话终态。

已接受的会话终态（`run.completed`、`run.failed`、`run.cancelled`）若属于 Reducer 的当前回合，会清除该 run 的待处理事项并封口已知回合。采集器只在本地会话确认该回合为当前回合时，才扩展到已登记的退役回合。缺少会话记录或终态属于其他回合时，采集器仅结算终态指定的回合。IPC 接收端在同一写事务中按此范围核对旧版提交的伴随事件。重复或冲突终态保留在时间线，展示字段按自身顺序处理。冲突终态及其前置伴随事件均不能结清等待或推进会话活动时间。

`turn_ended` 可细化为具体终态。当前回合细化为会话终态时，符合顺序的观察推进 run 水位。观察时间早于或等于会话封口时间的其他回合首次开始或上报活动时，该回合归入历史并封口。晚于封口时间且通过顺序检查的全新回合可以成为当前回合。

带键等待按回合、请求 ID 与类型记录解决绑定。无键等待保留每次未解决的打开记录，`waiting_since` 取其中最早的观察时间。同流显式解决按序号比较，跨流解决和 `desktop-hook-settlement` 伴随事件按观察时间结算同刻及更早打开的记录。先到的解决事件同样留下顺序记录，采集器重启后继续使用。IPC 生成的伴随事件只记录等待结清，回合状态、活动和顺序水位由原始观察推进。在线归约与离线重放遵循相同规则。

封闭回合拒绝新开等待和普通执行活动。较新的不同 turn 可以开始运行，之后已退役的旧 turn 永久失去成为当前回合的资格，仍可处理原有等待的精确解决事件。若先收到新回合、后补到旧回合的未解决请求，且该旧回合没有终态证据，队列补记该请求并抑制告警。单独收到别的回合的解决记录不会切换已有 run 的当前回合。

## 顺序、时间线与告警

1. `event_id` 在整个权威流内唯一。验证后相同 ID 只记一次，重复返回 `applied=False, duplicate=True, should_alert=False` 和首次的游标。每个唯一且结构有效的事件获得下一个中继到达游标，含过时历史。相同生产者位置出现不同事件 ID 为输入冲突，保留后一条的时间线记录并抑制状态更新。
2. V1 线格式的所有整数均以有符号 64 位为界，正整数和非负整数的上限同为 `2^63 - 1`（9223372036854775807）。生产者重启更换 `producer_epoch`。`seq` 为从 1 起的正整数，可有缺口。按 `(producer_id, producer_epoch)` 记录最高序号；低于高水位仍可补齐另一 run 或另一请求的事实。检查具体状态更新时，同流比较序号，跨流比较 `observed_at`；跨流同时刻保留已有普通状态。独立请求的精确解决记录、每回合终态优先于普通活动。游标只表示接收顺序。
3. 审批请求、等待答复、明确失败、本轮结束、任务完成属于 `critical`，其他类型属于 `normal`。同一语义的重复通知不再次告警。参考实现返回事件类别 `alert_level` 及本次通知资格 `should_alert`；中继按下述批次规则裁决取得资格的关键事件。普通更新由中继按 10 秒窗口合并，归约器每次摄入即更新状态。
4. 明示 `is_replay=true` 或调用方传 `is_replay=True` 均静默归约，两者取或。已解决、已被终态覆盖或已退役回合的历史请求静默留痕。低序号但仍未解决且独立的待处理事项可以是有效新发现。客户端安装快照或补历史时间线时不逐条重发告警。
5. 中继在同一写锁下提交整批事件并依到达顺序归约。普通请求的关键帧保留各自事件游标。整批归约成功且最高待发布版本持久化后才广播。投影或版本写入失败时，中继清空暂存告警，断开订阅并从 SQLite 静默重建。重连可读取最新快照和历史。
6. `POST /api/v1/events` 接受单个 V1 事件或批次信封 `{"events":[...],"drain_more":true}`。每批 1–256 条，Collector 默认发 64 条。`drain_more` 只在批次外层有效，省略等同于 `false`。非布尔值、额外字段或把提示写进事件均整批返回 422。`true` 表示读取 FIFO 时还有下一批，`false` 表示当时已到队尾。
7. Collector 优先原样发送事件，旧中继的 422 回退见上文。在短 SQLite 事务中读取队首及一条前瞻记录，持久化在途批次的范围。其他写入者只能淘汰范围外的可淘汰行。2xx 原子删除已发事件并释放保护。网络故障、响应丢失或非 2xx 后，跨退避、进程重启仍按原 ID 重投。旧库的 `acked_events`、`delivered_waits` 无须迁移或查询。
8. POST 回执 `results[].should_alert` 表示逐条归约时取得的资格。对等待类告警，Relay 在每个业务批次归约后用权威 `pending_items` 核对完整的 `(run_id, session_id, turn_id, request_id, work_state)`。含至少一个非心跳事件即为业务批次。中间批只暂存仍待处理的等待，后续批消解绑定即移除。`drain_more=false` 的业务末批（含省略提示、单条业务事件及全重复业务批次）同时裁决此前及本批的等待，每个仍存活绑定发一个 `critical_update`。失败、本轮结束、任务完成沿用原有即时发布规则。
9. Relay 按单调时钟计算业务批次之间的空闲时间，默认 5 秒，可用 `create_app(drain_defer_timeout_seconds=...)` 配置。每个有效的 `drain_more=true` 业务批次都为全部暂存等待重新计时。空闲达到超时值后，Relay 自行唤醒，核对并发布仍存活的等待。两个写入入口的纯 `collector.heartbeat` 请求只更新心跳及链路健康，无论排空提示取值如何，均不结算暂存等待，也不延长空闲期限。延迟发布帧保留原始 `alert_event`、`server_received_at`，携带发布时的快照游标和新版本，使已收到普通更新的客户端仍可安装告警帧。普通快照始终展示当前权威状态。Relay 重启后的历史重建保持静默。

### 旧库隔离

升级前应保存与旧版 Relay 匹配的 SQLite 备份。新版库一旦写入含展示字段的事件，回滚旧版 Relay 时必须恢复该升级前备份。直接用旧程序打开新版库会将这些事件判作非法历史，触发隔离、游标重排和 `authority_id` 更换。读取接口的特性协商仅作用于网络输出。

新 HTTP 事件及 Outbox 入队继续使用完整 V1 校验。Relay 启动重放遇到旧格式非法事件时，将其原权威 ID、到达游标、事件 ID、JSON 原文、接收时间和原因保存在 `quarantined_events`。隔离、合法历史游标按原序连续重排、切换 `authority_id` 在同一事务内完成。已有客户端依权威变化重置历史，后续重启沿用修复后的权威 ID。`GET /healthz` 的 `quarantined_count` 给出累计隔离数。HTTP 历史和 WS 回放均只输出合法事件。

Outbox 在首次读取旧行时按当前 Schema 校验，遇到坏行就把原队列位置、事件 ID、原文和原因写入 `quarantined_queue`，在同一事务内移出活跃 FIFO 并递增 `stats()["quarantined_invalid"]`。后续合法事件继续发送。

## 快照、分组与重连

| 字段 | 精确定义 |
| --- | --- |
| `authority_id` | 可选 V1 ASCII ID（1–96 字符）。P1 中继总是提供，由 SQLite `meta` 持久化。常规同库迁移或进程重启沿用原值；隔离并重排旧游标时生成新值，新库生成新值，已有 P0 库首次升级时生成一次。|
| `snapshot_version`、`generated_at` | 同一权威流每生成一份快照，版本严格递增，包括无新事件时的链路变化；生成时间来自中继。 |
| `mac_last_seen_at` | 已接收心跳的最大原始观察时间，首次心跳前为 null。补发历史心跳保留原时间。 |
| `data_as_of` | 已记录且生产者位置未冲突的业务观察的最大 `observed_at`，包括历史观察。首次业务事件前为 null。 |
| `cursor_seq` | 已纳入时间线的最大中继到达游标，空流为 0，与快照版本独立。 |
| `received_at` | 客户端成功安装新版本时记录的本机 UTC 接收时间；只存在于本地副本。 |
| `pending_items` | 单独置顶显示的所有未解决项，审批先于等待答复，同级按等待开始时间升序，再以 run、turn、请求 ID 稳定排序。 |
| `runs`、`projects` | 前者是按 ID 排序的实例明细，后者以 `tasks[].run_ids` 和 `independent_sessions[].run_ids` 引用明细。独立会话在同一项目内部按 session 分组。 |
| `summary` | `pending_attention_count` 数请求；`running_count`、`failed_count` 数当前可见状态的 run；`recent_ended_count` 数当前回合处于四种终态且终态观察时间在过去 24 小时（含端点）的 run；`total_runs` 数全部实例。计数允许重叠。 |
| `capabilities_summary`、`read_only` | 每种能力分别汇总各枚举值的 run 数，便于显示未知覆盖。只读标志恒为 true。 |

手机断线后保留最后快照，并用 `link_health(..., relay_connected=False)` 显示本地连接状态。重连时先进入 `unsynced`，保留缓存供展示。获取完整快照后，用其 `authority_id` 和 `cursor_seq` 建立 WS 订阅，即可补齐 HTTP 读取至订阅之间的新事件。回放只更新历史，WS 初始快照完成状态交接。

同一权威（包括双方都省略 ID）只接受 `snapshot_version` 严格递增且 `cursor_seq` 大于或等于当前值的快照。等版、旧版、游标倒退以及发生 ID 变化时，`merge_remote_snapshot` 默认返回原对象，保留 `received_at`。已确认切换至新权威时，调用方可以传 `allow_authority_reset=True` 原子安装整份新快照。旧缓存缺 ID、新中继有 ID 的升级也按显式切换处理。

同 ID 重连时，若**新取的权威基线**比缓存版本低，或当前中继游标小于缓存游标，说明服务端数据发生回退。即使游标相同，也须检查版本。此时客户端须退出 `CONNECTED`，进入 `unsynced`。普通传输中迟到的旧帧直接丢弃。换权威、回退或收到显式重置信号后，先停止消费旧订阅，再用已确认的当前完整快照原子替换状态、历史游标和接收时间。同 ID 回退时，用 `merge_remote_snapshot(None, snapshot, received_at)` 构造新的本地基线，清除旧时间线后从新游标续订。显式切换标志也不会放宽同 ID 的版本和游标检查。重置完成后才恢复已同步显示。

### 读取接口与 `/healthz` 分层

- **匿名 `GET /healthz`**：仅返回最小存活探针 `{"status": "ok", "read_only": true}`（带 `Cache-Control: no-store` 与 `Vary: Authorization`），不在公网泄露 `authority_id`、游标、链路在线状态或 Mac 最近心跳时间。
- **鉴权 `GET /healthz`**（携带有效 `Authorization: Bearer <viewer-or-collector-token>`）：返回完整权威与链路诊断（含 `authority_id`、`cursor_seq`、`snapshot_version`、`quarantined_count`、`link_health`、`mac_last_seen_at`）。
- 全量快照、HTTP 历史响应及所有 WS 数据帧均携带当前 `authority_id`。WS 仅接受 viewer 的 `Authorization: Bearer` 请求头。
- 凭据前缀约定：推荐写密钥使用 `amc_` 前缀、只读查看密钥使用 `amv_` 前缀；配对码生成器与 Android 解析器会拦截 `amc_*` 写密钥前缀并兼容历史无前缀只读密钥。

| HTTP 历史参数 | 契约 |
| --- | --- |
| `after_cursor` | 非负整数，默认 0，正向页从严格大于此游标的位置开始。 |
| `limit` | 整数 1–200，默认 100。 |
| `tail` | 默认 false。冷启动用 `?tail=true&limit=N`，返回最近 N 条，按游标升序。与非零 `after_cursor` 同传返回 422。参数格式或范围无效也返回 422。 |
| `authority_id` | 可选。重连传入本地缓存 ID，以识别换库。 |

| `GET /api/v1/events` 响应字段 | 类型及含义 |
| --- | --- |
| `authority_id` | string，当前中继的权威 ID。 |
| `events` | array，按到达游标升序。每项含 `cursor_seq`、原始 `event`、中继 `received_at`、`is_replay=true`、`should_alert=false`。 |
| `cursor_seq` | integer，读取本页时的全库最大游标，空库为 0。 |
| `page_last_cursor` | integer 或 null。有记录时为本页末条游标，有效空页为请求的 `after_cursor`，需重置时为 null。 |
| `has_more` | boolean，正向模式下表示本页之后还有记录。续页传 `after_cursor=page_last_cursor`。尾页与重置响应均为 false。 |
| `cursor_valid`、`reset_required` | boolean，正常为 true / false。请求 ID 不符或游标超过库尾时为 false / true，HTTP 200 且 `events=[]`。 |

| WS 帧 `type` | 读取约定 |
| --- | --- |
| `cursor_reset_required` | 订阅参数 `authority_id` 不符时 `reason="authority_mismatch"`，同权威游标越界时 `reason="cursor_ahead"`。前者优先。帧携带 `authority_id`、当前 `cursor_seq` 和完整 `snapshot`，随后发送同一版本的 `snapshot` 帧。 |
| `replay_events` | 携带有效 `after_cursor` 时，先静默补齐至订阅建立时的库尾。可连续发送多帧，每帧最多 100 条。整帧 `should_alert=false`，顶层 `cursor_seq` 为此次交接的固定库尾，各条目有自己的游标。恰好无增量时发送一帧空数组。 |
| `snapshot` | 初始权威快照。无游标且权威匹配时直接收到此帧。顶层 `cursor_seq` 等于快照游标。 |
| `snapshot_update`、`critical_update` | 均带 `authority_id`、`cursor_seq`、`snapshot` 和 `server_broadcast_at`。仅后者携带 `alert_event` 和 `server_received_at`。 |

## Python 接口及持久化边界

```python
from shared.protocol import Reducer, merge_remote_snapshot, validate_event

reducer = Reducer(snapshot_version=last_published_version, stale_after_seconds=90)
validate_event(event)                     # 校验失败抛 ValueError，异常不含原始内容
result = reducer.apply_event(event)       # 入口也会校验；历史重建传 is_replay=True
snapshot = reducer.build_snapshot(now_utc)
local = merge_remote_snapshot(current, snapshot, received_at=client_now_utc)
```

`ApplyResult` 提供 `applied`、`duplicate`、`should_alert`、`alert_level`、`cursor_seq`、`out_of_order`。其中 `applied` 表示工作投影、展示字段（含分组取名依据）或心跳发生更新；历史事件仍可推进到达游标或补充解决记录。`timeline` 返回含游标、原观察、回放与告警判定的独立副本。参考内核使用标准库，要求单写者串行调用。中继负责串行编号、持久化到达日志和已发布版本上界，重启时按原到达顺序静默重建，再从持久化版本上界继续编号。仅加载面向手机的展示快照不足以恢复去重索引、封闭回合和已解决记录。

## 脱敏与只读边界

允许传输的内容限于 Schema 声明的信封、显式映射的非敏感 ID、上述可选短展示文本、固定枚举、布尔标记、UTC 时间、序号及派生计数。ID 使用 1–96 字符的 ASCII 标记，从字母或数字开始，后续仅允许字母、数字、点、下划线、冒号、连字符。采集器应在进入本地 Outbox 前把原始标识映射为安全别名；合规字符本身不能证明一个值不含秘密。

禁止传输凭据、环境变量、完整命令、原始对话全文、源码内容、原始错误栈和未脱敏的本机工作目录绝对路径（`cwd` 仅提取末段目录名或映射项目名；标题内对明显凭据与系统根路径做上述过滤）。事件与嵌套对象均使用封闭字段表，`validate_event` 在写入时间线前校验。Hook 只观察并中性返回。手机、中继、Mac 均无执行控制入口。`FutureCommandRequest`、`FutureCommandReceipt` 仅预留请求关联和不支持回执，强制 `read_only_v1=true`，不属于 V1 根消息类型。P0-02 的夹具和测试验证协议语义；来源能提供哪些真实证据、手机链路与通知表现分别由后续采集和客户端任务实测。
