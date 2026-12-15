# LoopForge 运维脚本（版本管理）

平台依赖的**定时任务与运维脚本**。服务器迁移或重装后，用本仓库恢复，避免功能丢失。

## 目录

| 目录 | 内容 | 部署位置 |
|---|---|---|
| `notify/` | 审批/失败/催办通知（钉钉）、用户映射 | `/opt/lf-notify/` |
| `sync/` | 禅道 bug 同步（ssp/erp/robot）、重试包装 | `/opt/lf-sync/` |
| `orchestrator/` | 三段式自动衔接、编排 | `/opt/lf-orchestrator/` |
| `scripts/` | Jenkins 映射、镜像保留、切换脚本 | `/opt/lf-scripts/` |
| `systemd/` | 对应 service/timer 单元与 drop-in | `/etc/systemd/system/` |
| `state/` | 通知去重、同步游标等状态快照 | 各运行目录 |

## 恢复步骤（迁移后）

```bash
# 1. 目录
install -d /opt/lf-notify /opt/lf-sync /opt/lf-orchestrator /opt/lf-scripts
cp -a notify/. /opt/lf-notify/
cp -a sync/. /opt/lf-sync/
cp -a orchestrator/. /opt/lf-orchestrator/
cp -a scripts/. /opt/lf-scripts/
chmod +x /opt/lf-sync/retry.sh

# 2. 单元（含 drop-in）
cp systemd/lf-*.service systemd/lf-*.timer /etc/systemd/system/
cp -a systemd/overrides/. /etc/systemd/system/*.service.d/ 2>/dev/null || true
systemctl daemon-reload
systemctl enable --now lf-chain.timer lf-notify.timer lf-ssp-ingest.timer \
  lf-erp-ingest.timer lf-robot-ingest.timer lf-ide-task-watchdog.timer \
  lf-clear-bindings.timer lf-release-stale-admission.timer lf-keep-image.timer

# 3. 状态（可选，恢复去重游标）
cp -a state/. /opt/lf-notify/ 2>/dev/null || true
```

## 环境变量（不纳入版本管理）

各目录下的 `env` 文件含令牌/密钥（`LF_TOKEN`、`DING_APPKEY`、`DING_APPSECRET`、数据库口令等），**不入库**；迁移时从旧机复制或重新配置。

## 维护约定

- 改脚本先改这里，再部署到运行目录，并在提交信息写清影响；
- 新增定时任务同时提交 service + timer；
- `state/` 里的文件是运行快照，冲突时可取服务器实际值为准。
