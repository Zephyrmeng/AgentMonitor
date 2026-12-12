# Agent Monitor v1.4.0 — Relay 历史保留与投影 Checkpoint 架构方案（L3 预研规格）

> 状态：**v1.4.0 L3 预审规格**（源自 v1.3.4 审计 F05 深度分析与交叉复核；不改变 `v1.3.5` 补丁版零迁移/零破坏契约边界）。

---

## 1. 背景与不可破坏的既有契约

在 `v1.3.4` 基线中，[relay/store.py](../relay/store.py) 永久保留 `events` 全量表，[shared/protocol/reducer.py](../shared/protocol/reducer.py) 永久驻留全量 `_ids`、`_positions` 与历史 `_runs`。虽然个人常规负载下数周内不会立即 OOM（30,000 条合成心跳约 9.1 MiB 库体积、Linux 测试进程峰值 RSS 69.4 MiB），但长期常驻后 SQLite 体积、冷启动全量回放时间与单次 `MonitorSnapshot` 广播字节将持续线性增长。

`v1.4.0` 引入历史裁剪与归档时，**必须严守以下四项已有契约，禁止简单 `DELETE FROM events` 或粗暴 `del reducer._runs`**：

1. **`EventStore.restore_reducer` 连续游标不变量**：`relay/store.py` 冷启动回放要求游标从初始基线连续递增至最新 `durable_cursor`，否则 `relay/stream.py` `_recover_locked()` 会触发 `RuntimeError("Invalid durable arrival order")`。
2. **Android 增量分页连续性**：[SyncCoordinator.kt](../android/app/src/main/java/dev/agentmonitor/SyncCoordinator.kt) 要求增量帧满足 `entry.cursorSeq == cursor + 1`；若客户端游标已被裁剪，服务端必须显式返回重置信号引导其重拉快照基线。
3. **幂等去重与终态防回退**：`Reducer` 依赖已见 `event_id`、`(producer_id, producer_epoch)` 高水位 `_high_seq` 以及已封存 `_Run` 的 `identity`/`closed_at` 来拦截迟到重传与防止已结束任务回退为 `running`。
4. **单文件与 Python 版本硬红线**：
   - 主源码单文件 `<= 500` 行（`shared/protocol/reducer.py` 已接近上限，新增逻辑必须拆入新模块 `shared/protocol/_retention.py`）；
   - `shared/protocol/` 与 `relay/` 必须兼容 **Python 3.10+**（`pyproject.toml` `requires-python = ">=3.10"`）：**严禁**使用 Python 3.11+ 的 `datetime.UTC`、`StrEnum`、`typing.Self`，且**严禁对 `'...Z'` 结尾的 ISO 时间戳直接调用 `datetime.fromisoformat()`**（Python 3.10 会抛 `ValueError`，必须复用 `shared.protocol.telemetry._parse_iso_utc` 或先 `.removesuffix("Z") + "+00:00"`）。

---

## 2. 总体架构设计

### 2.1 模块拆分

- 新增 **`shared/protocol/_retention.py`**：承载 `RetentionPolicy`、`RunTombstone`、Checkpoint 序列化/反序列化（`serialize_checkpoint` / `restore_from_checkpoint`）、有界去重状态与旧运行墓碑归档逻辑。
- 修改 **`shared/protocol/reducer.py`**：保持在 `<= 500` 行内，仅通过组合/委托调用 `_retention.py` 的 Checkpoint、Tombstone 与快照预算裁剪接口。

### 2.2 SQLite `projection_checkpoint` 表与 `base_cursor_seq` 增量恢复

在 `EventStore`（`relay/store.py`）新增单行状态快照表：

```sql
CREATE TABLE IF NOT EXISTS projection_checkpoint (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    authority_id TEXT NOT NULL,
    cursor_seq INTEGER NOT NULL,
    snapshot_version INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
```

- **Checkpoint 内容（`state_json`）**：保存 `base_cursor_seq`、`snapshot_version`、所有未归档 `_runs`（含各自 `identity`、`turns`、`pending` 与状态时间戳）、紧凑 `_tombstones`、有界 `_high_seq` / `pruned_seq_floor` 水位、`recent_event_ids`（窗口尾部最近事件 ID）、`_mac_seen`、`_data_as_of` 与 `_usage_summary`。
- **冷启动恢复流程（`EventStore.restore_reducer`）**：
  1. 若存在 `projection_checkpoint` 且 `authority_id` 匹配当前库，调用 `Reducer.from_checkpoint(...)` 恢复基线状态与 `base_cursor_seq`（若无则从空 `Reducer` 与 `0` 开始）。
  2. 仅查询并回放增量尾部：`SELECT ... FROM events WHERE cursor_seq > ? ORDER BY cursor_seq ASC`（参数为 `base_cursor_seq`）。
  3. 桌面只读离线看板 `_status_board.py:_load_readonly_relay_snapshot` 同步遵循“先读 Checkpoint 再回放尾部 `events`”。

### 2.3 事务内滑动裁剪 `events` 表

- 默认保留参数（可通过 CLI / 环境变量配置，如 `--max-history-events 50000 --history-retention-days 7`）：
  1. 在同一 SQLite `BEGIN IMMEDIATE` 事务中，先按当前安全保留边界 `cutoff_cursor` 持久化最新的 `projection_checkpoint`；
  2. 再执行有界批量清理：`DELETE FROM events WHERE cursor_seq <= ?`（`cutoff_cursor`）；
  3. 同步更新 `meta` 中的 `min_retained_cursor = cutoff_cursor + 1`。
- 在事务外定期执行 `PRAGMA wal_checkpoint(PASSIVE)` 与 `PRAGMA incremental_vacuum`（要求新建/迁移库启用可控增量回收），避免 WAL 与空闲页长期膨胀。

### 2.4 有界去重索引

- **近期精确去重**：内存保留最近 `max_history_events`（默认 `50,000` 条）`event_id` 的有界队列/字典，超限按入队顺序淘汰最老条目。
- **跨重启与跨窗口流序列防重**：按 `(producer_id, producer_epoch)` 保留最近活跃流（如上限 `256` 个 epoch）的 `_high_seq` 水位与已裁剪基线 `pruned_seq_floor`；对于早于裁剪窗口或 `seq <= pruned_seq_floor[stream]` 的陈旧重传包直接按幂等已处理吸收（`applied=False`），不重复投影。

### 2.5 已结束 `_Run` 的紧凑墓碑归档（`_RunTombstone`）与快照预算上限

- **归档触发条件**：当 `_Run` 处于终态（`completed` / `failed` / `cancelled` 或最后一次 `turn_ended` 后持续静默）且满足 `now - closed_at > active_run_retention`（默认 **48 小时**，严格大于 Android/桌面 UI 的 24 小时展示窗口）且 `pending` 队列为空时，将其从实时 `runs` 列表中移出并转为紧凑墓碑：
  - `RunTombstone(run_id, identity, closed_at, final_work_state, last_seq_watermarks)`（单条约 `120 B`，默认上限 `10,000` 条按 `closed_at` LRU 淘汰）。
- **迟到事件防诈尸规则**：
  - 若后续同 `run_id` 事件到达且 `observed_at <= tombstone.closed_at`，或 `identity` 字段与 `tombstone.identity` 冲突，直接静默拒绝（`applied=False`）。
  - 若原终态为可续接的 `turn_ended`（非 `run.completed` / `run.failed` / `run.cancelled` 不可逆终态）且携带一致 `identity` 与严格更新时间戳（`observed_at > tombstone.closed_at`）发起新回合，允许安全唤醒恢复。
- **单次快照硬预算兜底**：`build_snapshot()` 设 `MAX_SNAPSHOT_RUNS`（如 `500`）兜底上限；超限时优先 100% 保留所有非终态（`running` / `approval_requested` / `awaiting_reply` / `idle`）与 24h 内未读 `failed` runs，仅按 `state_observed_at` 淘汰最老的普通已结束 `completed` / `cancelled` / `turn_ended` 条目，确保单次 Snapshot JSON 恒定有界（`< 512 KiB`）。

### 2.6 落后客户端游标重置契约（`_reset_reason = "cursor_pruned"`）

- `EventStore` 暴露 `min_retained_cursor`（未裁剪时为 `1`；裁剪至 `K` 后为 `K + 1`）。
- [relay/stream.py](../relay/stream.py) `_reset_reason(after_cursor, authority_id)` 新增分支：当 `after_cursor is not None and after_cursor < self.store.min_retained_cursor - 1` 时返回 `"cursor_pruned"`。
- **旧版客户端前向兼容已核实**：[MonitorEventModels.kt](../android/app/src/main/java/dev/agentmonitor/MonitorEventModels.kt) 中 `ResetReasonSerializer` 继承 `LenientEnumSerializer`，未知枚举值会安全回落到 `ResetReason.CURSOR_AHEAD` 并触发 `SyncCoordinator` 同权威 `resetBaseline` 重建；`v1.4.0` Android 端只需在 `ResetReason` 枚举补充 `CURSOR_PRUNED("cursor_pruned")` 以展示精确重置日志，正常在线连接不会受到影响。

---

## 3. 验收测试矩阵（v1.4.0 实施前必过）

| 编号 | 验证场景 | 通过标准 |
| --- | --- | --- |
| **R1** | **Checkpoint 裁剪与重启差分一致** | 写入 `50,000` 条跨 epoch、乱序 wait、心跳与终态事件，触发多次 Checkpoint 与 `events` 裁剪后重启 `restore_reducer()`；与未裁剪全量 `Reducer` 对比活跃 runs、`pending`、`cursor_seq`、`snapshot_version` 与 `recent_ended_count` 完全一致，SQLite 行数与内存驻留严格有界。 |
| **R2** | **墓碑防诈尸回归** | 将 `> 48h` 已完成/已取消 Run 归档为墓碑后重放迟到 `turn.started` / `approval.requested`，断言 `applied == False` 且快照不出现幽灵运行或待办；验证合法新回合唤醒 `turn_ended` 正常保留冻结 `identity`。 |
| **R3** | **落后游标重连兼容** | 持已裁剪 `after_cursor` 请求 `GET /api/v1/events` 与 `/ws/v1/stream`，断言返回 `reset_required=True` / `cursor_reset_required(reason="cursor_pruned")`；验证旧版解析逻辑按宽松枚举触发 `resetBaseline`；持窗口内游标仍走正常增量分页。 |
| **R4** | **Python 3.10 语法与时间解析检查** | 在 Python 3.10 运行时（或 AST 静态扫描）验证 `shared/protocol/_retention.py`、`reducer.py`、`relay/` 无 3.11+ 特性及原始 `fromisoformat("...Z")` 调用。 |
| **R5** | **长时间耐久基线实测** | 在容器内存受限环境（如 Compose `256m`）压测持续写入与周期 Checkpoint 裁剪，记录 SQLite 体积、WAL 回收效果、RSS 平台期与冷启动恢复耗时。 |
