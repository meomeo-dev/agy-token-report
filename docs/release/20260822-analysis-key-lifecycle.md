# 分析密钥生命周期（Analysis Key Lifecycle）

## 托管边界

分析端使用 macOS Security.framework Keychain service
`com.agy-token-report.analysis-key`。每个 key ID 对应一个 generic-password item；
私钥字节不进入命令行参数、标准输出、日志、collector 配置、Git 历史或远程制品。
采集端只接收并保存 public recipient。

## Manifest

recipient manifest 使用 schema version `1`，文件权限为 `0600`，父目录权限为 `0700`，
并通过临时文件 + fsync + 原子替换写入。文件只包含：

- `service`、`active_key_id` 和 `keys`；
- 每个 key 的 `key_id`、public `recipient`、`state`、创建时间、轮换时间和撤销时间。

Manifest 禁止出现 private-key、secret 或凭据字段。

## 生命周期

- `generate` 创建新 active key；已有 active key 自动转为 `retired`。
- `rotate` 创建新 active key，旧 key 保留在 Keychain，继续支持历史密文读取。
- `recipient` 导出指定 key（默认 active）的 public recipient。
- `revoke` 只接受非 active key，先标记 `revoked`，再删除 Keychain item；撤销后生命周期
  API 不再返回该私钥。
- `status` 只输出公开状态和 recipient 元数据。

CLI 入口：

```text
agy-collector key generate --key-id <id>
agy-collector key rotate --key-id <id>
agy-collector key recipient [--key-id <id>]
agy-collector key revoke --key-id <id>
agy-collector key status
```

正式部署仍需由部署者决定 Keychain/HSM 的备份、恢复、保留期和人工审批策略；本接口不
自动导出或复制私钥。
