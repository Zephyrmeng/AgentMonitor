# Mac 用户级安装与回滚方案

状态为**待二次审批**。P0-B 实测只用了项目 worktree 和历史只读事件源。下面的命令供审批后的维护窗口执行。审批对象包括两个全局 Hook 文件、Codex 新增观察器的信任决定、一个用户 LaunchAgent、私有状态目录，以及向指定中继发送 V1 事件。这些 Hook 对使用同一用户配置的其他项目也生效。

## 安装前提与影响面

- 使用已审查、路径稳定且仅本用户可写的项目 checkout 和 Python 3.12+。Hook 以绝对路径调用解释器和脚本，脚本读取本地映射并快速写 SQLite。更换解释器、命令或 checkout 后重新审查。Codex 的命令定义哈希不能替代对脚本内容的审查。
- 若本机 Codex 或 Antigravity 全局配置已有其他 Hook 监听方，模板会在每个相关事件的最后追加一个组，保留既有组、matcher、下标和命令。Antigravity 增加独立命名组 `agent_monitor`，保留既有分组。已有相同命名、同一 launchd label、备份冲突或文件漂移时先检查。
- Antigravity 2.38.0 内置规范把 `PreToolUse.decision` 列为必填。普通工具试验应先单独批准，在**一次性测试项目**的 `.agents/hooks.json` 注册这一个事件。用相同无害操作比较安装前后的审批提示、返回值和工具执行结果。项目级加载或空对象中性语义尚待实测。全局模板默认五类事件，不注册该项。不用 `allow` 替代 `{}`。
- 使用新的空闲测试会话，保护正在执行的 Agent。维护窗口内暂停其他 Hook 配置编辑、Codex 信任操作及同名服务管理。审批需涵盖原监听方继续工作、撤销新增信任、回滚并保留本地队列。部署锁只串行化使用同一备份目录的模板命令。外部编辑器、其他部署工具和 launchd 不持这把锁。维护窗口应持续到摘要登记或回滚结束，特别要防止其他进程在服务归属核对与 bootout 之间替换同名作业。
- 中继需提供明确的写入端点及专用写凭据。默认 P0-A 本机地址为 `http://127.0.0.1:8765/api/v1/events`。远程使用 HTTPS。sender 只查看 HTTP 状态码，错误响应留队，无控制监听端口。单台 Mac 只运行一个 sender。

## 审批后的步骤

从批准的稳定 checkout 根目录执行。下面以主仓库的虚拟环境为例。状态目录只允许当前用户访问。

```sh
set -eu
umask 077
ROOT="$(pwd -P)"
PY="$ROOT/.venv/bin/python"
PLAN="$ROOT/collector/install_plan"
STATE="$HOME/Library/Application Support/AgentMonitor-P0"
mkdir -p "$STATE/logs"
chmod 700 "$STATE" "$STATE/logs"
```

首次建立本地映射。将后续已人工确认来源的 session ID 作为 `codex_sessions` 的键，值为 `codex_desktop` 或 `codex_cli`。脚本会保留已有映射。已知项目/worktree 的公开别名可继续按此格式添加。未知工作树输出 null，未知项目使用 `project-unmapped`。

```sh
"$PY" -IB - "$ROOT" "$STATE/mapping.json" <<'PY'
import json, pathlib, sys
root, path = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
if not path.exists():
    with path.open("x") as f:
        json.dump({"workspaces": {str(root): {"project_id": "project-agent-monitor", "worktree_id": "wt-main"}},
                   "aliases": {"project": {"agent-monitor": "project-agent-monitor"}},
                   "codex_sessions": {}, "max_queue_size": 4096}, f, indent=2)
PY
```

由中继负责人将**本次测试专用**写凭据置入 `$STATE/relay-write.secret`（单行、0600）。plist 仅引用这个私有文件的路径。业务 Agent 的认证文件不参与安装。发送器的 stdout/stderr 分别进入 `$STATE/logs/sender.out` 与 `sender.err`，Hook 的 stdout 只用于中性结果。

```sh
test -s "$STATE/relay-write.secret"
chmod 600 "$STATE/relay-write.secret"
"$PY" -IB "$PLAN/deployment.py.template" stage
plutil -lint "$STATE/install-backup/service.after"
```

`stage`、`install`、`record-trust`、`rollback` 共用 `$STATE/install-backup/deploy.lock`（0600）的独占 `flock`，从读取基线到保存最后一步都持锁。等待期间保留锁文件。每次 stage 需要空的备份目录（锁文件除外）。若目标 plist 已存在、同名 label 已加载或无法确认服务状态，stage 会退出并保留现有配置。

`stage` 在私有备份目录生成两个 Hook 文件的原始字节、合并结果、槽位清单和渲染后的 plist，最后原子写入 `manifest.json`（0600）。清单记录版本、安装 ID、checkout、各目标的绝对路径和安装前后 SHA-256、Codex 配置的基线 SHA-256、安装前为空的精确信任槽位、Antigravity 命名组，以及服务的 domain、label、plist 路径与摘要、工作目录和完整程序参数。初始 `verified_trust_hashes` 和 `applied_steps` 均为空，`service_loaded` 为 false。审核新增组的事件、绝对命令路径、超时与日志路径，确认原监听器逐项相等。默认上限为 4096；如调整容量，在私有映射和 plist 的 sender 参数 `--max-queue-size` 中保持一致，再生成待审模板。

```sh
"$PY" -IB "$PLAN/deployment.py.template" install
```

安装先核对目标和服务占用状态。每项写入先验证待安装备份的摘要。两个共享 Hook 以同目录临时文件替换，紧邻 `os.replace` 重读 Codex 配置和本项目标，对照 stage 基线。新 plist 在复查 label 和文件基线后，以 `O_WRONLY | O_CREAT | O_EXCL`、权限 0600 直接创建。即使其他进程在末次检查后抢先创建，安装也会退出并保留先到文件。bootstrap 前再次复查 label。发现漂移立即退出，此前已完成的步骤保留在清单内。

每次替换后，模板立即原子更新 `applied_steps`，写入步骤名和实际安装内容对应的 SHA-256。bootstrap 成功后登记加载步骤、服务归属及 `service_loaded: true`。如果进程在替换或加载后、确认写入清单前退出，`pending` 用于恢复核验。Hook 文件按临时文件的设备号、inode 和预期摘要识别。新 plist 登记排他创建所得文件描述符的设备号、inode，并核对完整内容的摘要。如果进程在 inode 登记前或内容写完前中断，保留现场供人工核查。服务按磁盘 plist 和 launchd 报告的身份识别。有歧义时需人工核查。安装中断后使用下方 rollback 命令。

安装完成后，在新测试 CLI 的 `/hooks` 中核对新增事件与命令，再逐项执行信任。Codex 自行写入 `[hooks.state."…"] trusted_hash`。现有定义与信任决定由原监听方保有。一般 Hook 的信任操作见 [Codex 官方说明](https://developers.openai.com/codex/hooks)。

仅当操作者已从可信的 Codex 命令定义证据中独立核实**本次新增命令**的精确 `sha256:…` 值及槽位时，才在同一维护窗口登记。将下列两个参数设为核实的值。只知道 `config.toml` 中的当前摘要时，保留空映射，回滚后在 `/hooks` 人工复核。

```sh
"$PY" -IB "$PLAN/deployment.py.template" record-trust "$SLOT" "$VERIFIED_COMMAND_HASH"
```

登记时模板检查安装状态、槽位清单、已安装 Codex Hook 文件的完整摘要，以及该槽位当前唯一的 `trusted_hash`。全部符合才将操作者提供的摘要写入清单的 `verified_trust_hashes[slot]`。既有绑定与输入不同会拒绝覆盖。

## 验证命令与最小触发

```sh
plutil -lint "$HOME/Library/LaunchAgents/com.agentmonitor.collector.plist"
launchctl print "gui/$(id -u)/com.agentmonitor.collector" >/dev/null
sqlite3 -readonly "$STATE/outbox.sqlite" 'SELECT name,n FROM counts ORDER BY name'
sqlite3 -readonly "$STATE/outbox.sqlite" 'SELECT failures,next_at FROM retry'
sqlite3 -readonly "$STATE/outbox.sqlite" "SELECT json_extract(body,'$.event_type'),count(*) FROM queue GROUP BY 1"
```

- **Codex CLI**。在单独测试终端以 `AGENT_MONITOR_CODEX_SOURCE=codex_cli` 启动已批准的测试 CLI，或将**已知的精确 session**登记进映射。完成一次普通调用、一次非零退出、一次确实需要审批的无害调用和一次明确提问。核对手机/中继只在对应 run 上显示等待，原有审批界面与三个监听方行为正常。不要把标记全局导出到整个用户环境。
- **Codex 桌面**。从 UI 获取新测试会话 ID 并将对应来源登记为 `codex_desktop`。登记后触发一轮工具和一次 Stop。若应用不可提供可信 session 来源，保留该项待验证。共享 Hook 无可靠宿主字段时跳过未登记、未显式标记的 Codex 来源。历史在途会话单独验证热加载；仅在测试会话边界重新打开，不能依赖一次修改立刻覆盖存量会话。
- **Antigravity**。新建测试会话运行普通工具，观察 PostToolUse、调用边界及 Stop。分别触发提问、保持后台命令运行后 Stop、创建一个子 Agent 和一次 Swarm。记录 UI 结果与脱敏事件顺序，核对后台工作不会被标为任务完成。工具审批前后的状态对照须在项目级隔离试验中完成。
- **发送/恢复**。先用隔离本地中继，短暂停止它，确认 Outbox 有积压、`failures` 递增；恢复后按相同事件 ID 入库一次。正常排空后队列可能为零，应在中继读取时间线核对计数。不要将验证时的真实 stdout、原始 Hook stdin 或私有配置写进项目。

### 单独获批的项目级 PreToolUse 试验

使用已完成 stage 的同一批配置。将 `TRIAL` 指向经批准、与正在工作的 Agent 无关的空测试目录。下列命令只在该目录创建新的项目 Hook；已有 hooks.json 会使排他创建失败。它复用已审查的中性命令，只注册一个事件。用全新测试会话验证加载和工具结果后，移除本次创建的文件并关闭测试会话。

```sh
"$PY" -IB - "$STATE/install-backup/antigravity.after" "$TRIAL" <<'PYTHON'
import json, pathlib, sys
group = json.loads(pathlib.Path(sys.argv[1]).read_bytes())["agent_monitor"]["PostToolUse"]
folder = pathlib.Path(sys.argv[2]).resolve(strict=True) / ".agents"
folder.mkdir(exist_ok=True)
with (folder / "hooks.json").open("x") as f:
    json.dump({"agent_monitor_trial": {"PreToolUse": group}}, f, indent=2)
PYTHON
```

## 一键回滚

从同一批准 checkout 执行。rollback 持锁核对清单，先检查已安装文件和相关信任段，再按已完成步骤的逆序撤销。若只写成 Codex Hook，就恢复该文件，信任记录按下述摘要绑定规则处理。若 bootstrap 已确认且服务仍在运行，先核对当前 plist 的 SHA-256，再逐项比对 `launchctl print` 的 domain/label、plist 路径、程序、工作目录及完整参数。参数必须明确包含相邻的 `--install-id <本次安装 ID>`。即使 checkout、程序、环境变量和其他参数相同，缺失、不同或无法解析的 ID 都会阻止 bootout。`pending=bootstrap` 的崩溃恢复执行同一核验。删除本次 plist 前还会复查 label 已空及文件摘要。同名服务指向异主、plist 被替换或输出无法判定时，命令以非零状态退出，保留现场供人工核查。

恢复每个共享 Hook 前再次核对已安装版本的摘要。对安装前为空的 Codex 信任槽位，只有已绑定本次命令摘要且当前段仅含完全相等的 `trusted_hash` 时才自动清理。任一现存槽位未绑定或摘要不同，整个 `config.toml` 保留原字节，模板在输出和清单 `manual_trust_review` 中列出待核对槽位，其他已确认归属的安装步骤继续回滚。维护人员须在 `/hooks` 逐项复核保留的信任记录。模板核验 TOML 语义，并在替换 config 前重读刚才核对过的内容；其他设置保留原始字节。遇到 Hook 漂移、信任段格式改变或出现额外设置时，请对照备份人工合并。每撤销一步即更新清单，修正冲突后可再次 rollback；完成时 `applied_steps` 为空，`service_loaded` 为 false，`status` 为 `rolled_back`。

```sh
"$PY" -IB collector/install_plan/deployment.py.template rollback
```

验证恢复结果。维护窗口后开启新的测试会话确认原监听方继续工作。本地 SQLite、备份和隔离日志留作核查，含凭据的私有状态目录由用户另行处置。

```sh
cmp "$STATE/install-backup/codex.before" "$HOME/.codex/hooks.json"
cmp "$STATE/install-backup/antigravity.before" "$HOME/.gemini/config/hooks.json"
test ! -e "$HOME/Library/LaunchAgents/com.agentmonitor.collector.plist"
if launchctl print "gui/$(id -u)/com.agentmonitor.collector" >/dev/null 2>&1; then exit 1; fi
```
