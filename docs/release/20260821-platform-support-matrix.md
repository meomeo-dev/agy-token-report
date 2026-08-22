# 平台支持矩阵

## 当前发布声明

| 平台 | 调度后端 | 状态 | 证据要求 |
| --- | --- | --- | --- |
| macOS Darwin arm64 | 用户级 `launchd` | supported | 当前 runner 已实际完成 install、start、stop、upgrade、rollback、uninstall 和 purge |
| Linux | `systemd --user` | pending | 需要 Linux runner 完成同一生命周期及权限、用户会话和升级回滚验收 |
| Windows | Task Scheduler | pending | 需要 Windows runner 完成同一生命周期及 ACL、用户会话和升级回滚验收 |

## 当前 runner 观测

- `uname -s`: `Darwin`
- `uname -m`: `arm64`
- `launchctl`: 可用，且已在 `gui/501` 用户域执行真实服务生命周期；状态检查必须区分
  当前安装根 `owned`、未加载 `not_loaded` 和其他安装根 `foreign`。
- `systemctl --user`: 命令不存在，返回码 `127`。
- `schtasks /Query`: 命令不存在，返回码 `127`。

## 产品边界

macOS 安装器只管理 canonical plist
`~/Library/LaunchAgents/com.agy-token-report.collector.plist`，不得通过 `--plist`
覆盖外部文件。Linux 和 Windows 在获得对应 runner 的完整安装证据前，不得出现在 supported
平台列表中。两个平台可以继续复用 `run-tick --config`、游标、outbox 和状态协议，
但不得通过文档或入口暗示已经完成平台交付。平台升级、回滚、卸载和权限验证必须
在目标系统上独立记录，不得用 macOS 结果替代。
