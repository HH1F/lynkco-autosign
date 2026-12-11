#!/bin/sh
# 领克 App 每日签到 —— systemd timer 调用入口
# 通过 run_sign_task.py 执行：正常结果会推送，异常也会推送（失败告警）
#
# 参数透传：./run_sign.sh --quiet-if-signed --account 2
# 账号 2 的日志单独一份（sign_YYYYMMDD_2.log），不与主账号混在一起
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$DIR" || exit 1
mkdir -p logs

# 从参数里捞出 --account 的值，决定日志后缀
ACC=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--account" ]; then ACC="$a"; fi
  case "$a" in
    --account=*) ACC="${a#--account=}" ;;
  esac
  prev="$a"
done
SUF=""
if [ -n "$ACC" ] && [ "$ACC" != "1" ]; then SUF="_$ACC"; fi

LOG="logs/sign_$(date +%Y%m%d)$SUF.log"
{
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 开始 ====="
  python3 -u run_sign_task.py "$@"
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 结束 (exit=$?) ====="
} >> "$LOG" 2>&1
