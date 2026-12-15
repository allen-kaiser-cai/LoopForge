#!/bin/bash
# LoopForge 生产重建（2026-12-09）：Go 修复 + 平台镜像；带回滚标签与健康校验
set -euo pipefail
TS=$(date +%Y%m%d-%H%M%S)
LOG="/var/log/lf-rebuild-$TS.log"
exec > >(tee -a "$LOG") 2>&1
echo "=== 重建开始 $TS ==="

# 0) 记录当前镜像并打回滚标签
CUR=$(docker inspect -f '{{.Image}}' loopforge-platform-1)
docker tag "$CUR" "loopforge-gitlab:0.4.3-rollback-$TS"
echo "当前镜像已打标签: loopforge-gitlab:0.4.3-rollback-$TS"

# 1) 编译二进制
mkdir -p /opt/lf-bin-v043
docker run --rm -v /opt/lf-043-port:/src -v /opt/lf-bin-v043:/out -v /opt/lf-gocache:/go/pkg/mod \
  -w /src -e GOPROXY=https://goproxy.cn,direct -e GOFLAGS=-buildvcs=false \
  golang:1.26.11-bookworm bash -c "bash scripts/build-binaries.sh --platform /out" 2>&1 | tail -3
echo "二进制构建完成"

# 2) 构建平台镜像
cd /opt/lf-bin-v043
docker build -t loopforge-gitlab:0.4.3-test -f Dockerfile.test . 2>&1 | tail -3
echo "镜像构建完成"

# 3) 重建平台容器
cd /opt/LoopForge
docker compose --profile platform up -d --force-recreate platform 2>&1 | tail -3

# 4) 健康检查
OK=0
for i in $(seq 1 40); do
  code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/api/health || true)
  echo "health $i: $code"
  [ "$code" = "200" ] && { OK=1; break; }
  sleep 3
done

if [ "$OK" != "1" ]; then
  echo "!!! 健康检查失败，回滚到 $TS 之前的镜像"
  docker tag "loopforge-gitlab:0.4.3-rollback-$TS" loopforge-gitlab:0.4.3-test
  docker compose --profile platform up -d --force-recreate platform 2>&1 | tail -3
  sleep 10
  curl -s -m 5 -o /dev/null -w 'after-rollback health=%{http_code}\n' http://127.0.0.1:8090/api/health || true
  exit 1
fi

# 5) 关键项自检
echo "=== 自检 ==="
docker exec loopforge-platform-1 printenv LOOPFORGE_GIT_IDENTITY_EMAIL || echo "env 缺失"
echo "镜像: $(docker inspect -f '{{.Image}}' loopforge-platform-1 | cut -c1-20)"
echo "=== 重建完成 $TS（日志 $LOG）==="
