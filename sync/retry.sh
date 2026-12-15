#!/bin/bash
# LoopForge 定时任务重试包装
# 用法: retry.sh <尝试次数> <间隔秒> <命令...>
set -u
attempts="${1:-3}"; delay="${2:-30}"; shift 2 || exit 2
rc=1
for i in $(seq 1 "$attempts"); do
  "$@" && exit 0
  rc=$?
  if [ "$i" -lt "$attempts" ]; then
    echo "attempt $i/$attempts failed (rc=$rc), retrying in ${delay}s" >&2
    sleep "$delay"
  fi
done
echo "all $attempts attempts failed (last rc=$rc)" >&2
exit "$rc"
