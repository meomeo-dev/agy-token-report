# 正式构建、安装与发布契约

## 包元数据

`pyproject.toml` 是唯一的包元数据来源。`setup.py` 只能作为不含元数据的兼容
入口，不能重复声明名称、版本、依赖或 console scripts。包必须同时提供：

- `agy-token-report`：本地 Antigravity 报告命令；
- `agy-tokens`：报告命令的兼容别名；
- `agy-collector`：定时采集、状态、flush 和 launchd 渲染命令。
- `agy-macos-install`：macOS 用户级安装、启动、升级、回滚和卸载命令。

版本只从 PEP 621 `project.version` 读取。wheel 和 sdist 必须包含五工具适配器、
模型注册表和 launchd 模板包数据；安装后的四个入口必须能在干净虚拟环境中
执行 `--help` 和 `--version`，且不读取用户会话内容。

## 制品与可追溯性

每次正式构建生成：

1. wheel；
2. sdist；
3. `SHA256SUMS`，覆盖每个制品和 SBOM/provenance 文件；
4. SPDX 2.3 JSON SBOM，包含项目、运行依赖和构建工具来源；
5. provenance JSON，包含源提交摘要、构建器版本、构建时间、制品摘要和 SBOM 摘要。

构建脚本只使用标准库和 Python Packaging 官方构建前端；签名由发布环境持有的
凭据完成，私钥不得进入仓库、制品或构建日志。缺少签名工具时发布工作流失败，
不能把未签名文件标为 release。

## macOS 支持边界

当前正式验收平台为 macOS 用户级 launchd。安装根目录默认为：

```text
~/Library/Application Support/agy-token-report/
```

目录包含版本化 release、`current` 指针、安装清单、配置和本地状态。launchd
plist 只能位于 `~/Library/LaunchAgents/com.agy-token-report.collector.plist`；`--plist`
不得改写为其他文件名或路径。写入、替换和删除前必须确认最终路径不是 symlink，且
已有文件的 `Label`、程序路径、配置路径和日志路径均属于当前安装根；外部 plist 必须
fail closed。只使用 `ProgramArguments`，不经过 shell。安装、升级和回滚通过原子指针切换，旧 release
保留到显式清理；卸载默认只停止并移除服务和运行时，不删除状态、配置或密钥。
彻底删除必须显式使用 `--purge`，并在执行前确认目标是产品安装根目录。

## 分析密钥生命周期

分析私钥只由分析端的 macOS Keychain service
`com.agy-token-report.analysis-key` 持有。Keychain account 使用不透明的 key ID；
私钥不得进入 collector 配置、命令行参数、标准输出、日志、Git 历史或远程制品。
采集端和 flush 配置只保存 public recipient（`key-id:x25519:<public-bytes>`）。

recipient manifest 是 0600、原子替换的公开元数据文件，记录 `active`、`retired` 和
`revoked` 状态、创建/轮换/撤销时间以及 public recipient，不含任何 private-key 字段。
轮换把旧 active key 变为 retired，保留其 Keychain 内容以读取历史密文；显式 revoke
只允许作用于非 active key，并删除其 Keychain 内容。撤销后的 key 即使仍出现在历史
manifest 中，也不能通过生命周期 API 读取。

生命周期入口为 `agy-collector key generate|rotate|revoke|recipient|status`。这些
命令只输出 key ID、状态和 recipient；不会输出私钥或 Keychain 凭据。

生命周期命令：

```text
install       安装 wheel、写入清单、生成 plist、加载服务
upgrade       安装新 release 并原子切换 current；失败保持旧 release
rollback      切换到清单记录的 previous release
start/stop    通过 launchctl 管理用户服务
status        只报告安装清单和服务状态，不打印配置或密钥；服务归属明确为
               `not_loaded`、`owned` 或 `foreign`。`owned` 只有在 `launchctl print`
               的 plist 路径和程序路径都精确匹配当前安装根时成立。
uninstall     停止并移除服务，默认保留本地数据
uninstall --purge
```

## Linux 与 Windows

Linux systemd user timer 和 Windows Task Scheduler 在没有对应真实 runner 完成
安装、升级、回滚、卸载之前保持 `pending`，产品声明不得标为 supported。两者可以
共享采集 CLI 和状态协议，但不能在文档或脚本中创建未经验证的伪支持入口。

## 发布门禁

- 构建目录干净，wheel/sdist 可独立安装；
- 四个入口的 `--help`、`--version` 和采集器状态命令通过；
- macOS lifecycle 在实际用户 launchd 环境完成 install/start/upgrade/rollback/
  uninstall；
- 安装失败不替换 current，升级失败可回到 previous；
- `git diff --check`、全套测试、编译和制品摘要校验通过；
- SBOM/provenance 与制品摘要匹配；
- 未满足签名、Linux/Windows 或 GitHub Release 凭据门禁时保持 pending，不能伪造完成。
