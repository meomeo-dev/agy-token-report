# 五工具分层模型

本目录为统一原始属性采集器提供 Python 数据模型。文件按“层级（layer）/工具
（tool）”组织，当前覆盖 `agy`、`codex`、`claude`、`opencode` 和 `pi`。
模型使用 Python 标准库 `dataclasses` 与 `typing`，兼容 Python 3.8+，不增加运行时
依赖。

## 层级职责

| 层级 | 职责 | 是否允许会话正文 |
| --- | --- | --- |
| `source` | 按工具读取器抽取的原始属性，保留 provider 字段名称 | 不允许长期保存 |
| `canonical` | 映射到统一事件信封，保留可重新分析的结构化属性 | 不允许 |
| `privacy` | 为字段声明 `keep`、`hmac`、`redact`、`drop`、`local_only` 动作 | 不适用 |
| `storage` | Hub/event-store 的事件键、版本、质量和扩展字段 | 不允许 |
| `analytical` | 星型模型的事实表投影（fact projection），可由事件重建 | 不允许 |

数据流为：

```text
source -> canonical/privacy projection -> storage -> analytical projection
```

`source` 层可以在设备本地短暂接触工具日志中的正文，以完成定位和字段抽取；
正文、代码、diff、shell 命令、工具参数和完整路径不得进入 canonical、outbox、
storage 或 analytical 模型。原始标量属性（时间、模型名、token usage、成本来源、
工具类别和版本）应保留，以便后续重新定价或重算指标。

## 文件矩阵

每个单元格都是一个可独立演化的 Python 模块：

| 工具 | source | canonical | privacy | storage | analytical |
| --- | --- | --- | --- | --- | --- |
| AGY | `source/agy.py` | `canonical/agy.py` | `privacy/agy.py` | `storage/agy.py` | `analytical/agy.py` |
| Codex | `source/codex.py` | `canonical/codex.py` | `privacy/codex.py` | `storage/codex.py` | `analytical/codex.py` |
| Claude | `source/claude.py` | `canonical/claude.py` | `privacy/claude.py` | `storage/claude.py` | `analytical/claude.py` |
| OpenCode | `source/opencode.py` | `canonical/opencode.py` | `privacy/opencode.py` | `storage/opencode.py` | `analytical/opencode.py` |
| Pi | `source/pi.py` | `canonical/pi.py` | `privacy/pi.py` | `storage/pi.py` | `analytical/pi.py` |

跨工具共享的值对象位于 `_shared.py`：`TokenUsage`、`CostObservation`、
`ActivityMetrics`、`SourceReference`、`RawAttributeEvent`、`StorageEvent` 和
`UsageFact`。设备与账号关系由 `DeviceIdentity`、`AccountRef`、
`ToolInstallationRef` 和 `DeviceAccountBinding` 表达。共享对象只表达稳定的跨
provider 语义；provider 特有字段留在对应工具模块的 `attributes` 或事实扩展字段
中，避免为了统一而丢失原始属性。

## 设备与账号关系

`RawAttributeEvent` 保留兼容字段 `device_id`，并提供 `device_key` 只读别名；新增的
`account_key`、`account_status`、`tool_installation_key` 和 `binding_key` 是事件级
关联键。账号无法识别时使用显式的 `account_key="unknown"` 与
`account_status="unknown"`。

`DeviceAccountBinding` 是时间化 bridge，而不是设备或账号上的单值属性。它允许一个
账号关联多台设备、一台设备关联多个账号，并用 `valid_from`/`valid_to` 表达账号
切换。原始 source 层的 `account_id` 与 `installation_id` 仅作为本地线索；五个工具
的 privacy profile 对这些字段执行 HMAC，远程层只接收投影后的键。

## 模型版本

各工具模块通过 `MODEL_SLUG` 声明采集器契约版本，而不是声明工具发布版本。首批
source slug 与源结构注册表对应：

| 工具 | source model slug | canonical | privacy | storage | analytical |
| --- | --- | --- | --- | --- | --- |
| agy | `agy_sqlite_conversation_v1` | `agy_canonical_v1` | `agy_privacy_v1` | `agy_storage_v1` | `agy_usage_fact_v1` |
| codex | `codex_jsonl_rollout_v1` | `codex_canonical_v1` | `codex_privacy_v1` | `codex_storage_v1` | `codex_usage_fact_v1` |
| claude | `claude_jsonl_usage_v1` | `claude_canonical_v1` | `claude_privacy_v1` | `claude_storage_v1` | `claude_usage_fact_v1` |
| opencode | `opencode_sqlite_message_v1` | `opencode_canonical_v1` | `opencode_privacy_v1` | `opencode_storage_v1` | `opencode_usage_fact_v1` |
| pi | `pi_jsonl_usage_v2` | `pi_canonical_v1` | `pi_privacy_v1` | `pi_storage_v1` | `pi_usage_fact_v1` |

`ModelProjectionVersions` 将 source、canonical、privacy、storage、analytical 和
registry revision 写入事件。工具 patch 版本只作为可选的本地观测信息；模型选择
由 `src/model_registry/` 的结构指纹和注册表规则决定。

### Pi 实测字段

Pi 当前会话为 JSONL，抽样确认的事件类型包括 `session`、`model_change`、
`thinking_level_change` 和 `message`。assistant message 提供 `responseId`、
`provider`、`model`、`api`、`stopReason`、`rawStopReason`、时间和 usage；usage
包含 input/output/reasoning/cacheRead/cacheWrite/totalTokens 及分桶 cost。
`content`、text/thinking 内容、tool arguments 和 tool result 只在本地读取时短暂
存在，不能进入 canonical 或远程 storage。Pi 的 source 模型保留 entry/parent 关系、
模型变更和 thinking level，以便后续分析层重建会话树。

进入隐私层后，Pi cost 分桶规范化为 `input_cost`、`output_cost`、
`reasoning_cost`、`cache_read_cost`、`cache_write_cost` 和 `total_cost`。这些字段只含
数值，避免与正文/工具结果使用的 `output` 禁止键混淆。Codex 同时保留 cumulative
usage、last usage 和 context coverage；分析时必须依据 `observation_mode=cumulative`
处理，不能逐条直接求和。

## 使用约定

```python
from datetime import datetime, timezone

from src.models import SourceReference, TokenUsage
from src.models.canonical import AgyCanonicalEvent

event = AgyCanonicalEvent(
    event_id="hmac:event-id",
    event_version=1,
    revision_hash="hmac:revision",
    event_type="model_usage",
    event_time=datetime.now(timezone.utc),
    observed_at=datetime.now(timezone.utc),
    device_id="device:server-assigned",
    source=SourceReference(source_kind="sqlite", source_key="local-db"),
    observation_mode="delta",
    parser_version="agy-1",
    model_name="provider-model-id",
    usage=TokenUsage(input_tokens=100, output_tokens=20),
)
assert event.provider == "agy"
assert event.client == "antigravity-cli"
```

canonical 工具事件的 `provider` 和 `client` 是固定字段，不由调用方覆盖。隐私策略
由各工具模块的 `default_profile()` 提供，策略字段名对应 source 层的原始属性；
`hmac_scopes` 区分设备级和部署级账号级关联；账号级 secret 缺失时必须保留
`account_key=unknown`，不能用设备级 HMAC 冒充跨设备账号关联。
canonical 投影在同一步生成关联键、执行 HMAC/脱敏并删除禁止字段。策略版本必须
随事件保存，事件标识、来源指纹和工作区关联键不得以原值发送。

模型目前作为源码树中的 `src.models` 包维护。构建配置同时包含 `src*`，因此安装
后可继续使用上述导入路径；采集器实现可以在不改变模型契约的情况下替换读取器、
传输层或分析投影。
