#!/bin/bash
# LoopForge 0.4.3 → 0.4.5 生产切换（带回滚）
set -euo pipefail
TS=$(date +%Y%m%d-%H%M%S)
LOG="/var/log/lf-switch-045-$TS.log"
exec > >(tee -a "$LOG") 2>&1
cd /opt/LoopForge
echo "=== 0.4.5 切换开始 $TS ==="

PW=$(grep '^LOOPFORGE_DB_ROOT_PASSWORD=' .env | cut -d= -f2-)
CUR_IMG=$(docker inspect -f '{{.Image}}' loopforge-platform-1)
echo "当前镜像: $CUR_IMG"

echo "--- 1) 全量备份 ---"
mkdir -p /opt/lf-backups/switch-045-$TS
cp .env /opt/lf-backups/switch-045-$TS/env.bak
cp compose.yaml /opt/lf-backups/switch-045-$TS/compose.yaml.bak
docker exec loopforge-mysql-1 sh -c "mysqldump -uroot -p'$PW' --single-transaction --quick --routines --triggers loopforge" \
  | gzip > /opt/lf-backups/switch-045-$TS/loopforge-before-045.sql.gz
gzip -t /opt/lf-backups/switch-045-$TS/loopforge-before-045.sql.gz
echo "备份完成: $(du -h /opt/lf-backups/switch-045-$TS/loopforge-before-045.sql.gz | cut -f1)"

echo "--- 2) 打回滚标签 ---"
docker tag "$CUR_IMG" "loopforge-gitlab:0.4.3-rollback-$TS"
echo "回滚镜像: loopforge-gitlab:0.4.3-rollback-$TS"

echo "--- 3) 停平台（保留 MySQL）---"
docker compose stop platform

echo "--- 4) 执行迁移 047–054 ---"
for f in /opt/lf-045-port/migrations/04[7-9]_*.sql /opt/lf-045-port/migrations/05[0-4]_*.sql; do
  echo "  应用 $(basename "$f")"
  docker exec -i loopforge-mysql-1 sh -c "mysql -uroot -p'$PW' loopforge" < "$f" || { echo "迁移失败: $f"; exit 1; }
done

echo "--- 5) 切换镜像并启动 ---"
sed -i "s|^LOOPFORGE_IMAGE=.*|LOOPFORGE_IMAGE=loopforge-gitlab:0.4.5-test|" .env
docker compose up -d platform

echo "--- 6) 健康检查 ---"
ok=0
for i in $(seq 1 40); do
  if [ "$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/api/health)" = "200" ]; then ok=1; break; fi
  sleep 3
done
if [ "$ok" != "1" ]; then
  echo "健康检查失败，开始回滚"
  sed -i "s|^LOOPFORGE_IMAGE=.*|LOOPFORGE_IMAGE=loopforge-gitlab:0.4.3-rollback-$TS|" .env
  docker compose up -d platform
  echo "已回滚到 0.4.3（数据库保留新增表，向后兼容）"
  exit 1
fi

echo "--- 7) 自检 ---"
curl -s http://127.0.0.1:8090/api/health; echo
docker exec loopforge-platform-1 printenv LOOPFORGE_RELEASE_VERSION || true
echo "=== 切换完成 $TS ==="
