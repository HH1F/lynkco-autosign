#!/bin/sh
# 安装 / 恢复领克签到的 systemd timer（需要 root）
#
# 用在：首次启用、新增账号、或 NAS 系统更新后 unit 丢失时重新安装。
# 幂等：重复执行只会覆盖同样的 unit 文件并重新 enable，不会产生重复任务。
#
# 用法：
#   sudo ./install_services.sh        （在本目录下执行即可，路径自动识别）
#
# 会先调用 gen_units.py 按 env 文件重新生成 unit（一个账号一套），再安装。
set -e

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SRC="$DIR/systemd"
DST=/etc/systemd/system

if [ "$(id -u)" -ne 0 ]; then
  echo "[错误] 需要 root 权限，请用: sudo $0"
  exit 1
fi

echo "=== 0. 按账号生成 unit 文件 ==="
python3 "$DIR/gen_units.py" || exit 1

echo
echo "=== 1. 安装 unit 文件 ==="
INSTALLED=""
for f in "$SRC"/lynkco-*.service "$SRC"/lynkco-*.timer; do
  [ -f "$f" ] || continue
  name=$(basename "$f")
  install -m 644 "$f" "$DST/$name"
  INSTALLED="$INSTALLED $name"
  echo "  ✓ $name"
done

echo
echo "=== 2. 清理已废弃的 unit（账号被删掉后残留的） ==="
for f in "$DST"/lynkco-*.service "$DST"/lynkco-*.timer; do
  [ -f "$f" ] || continue
  name=$(basename "$f")
  case " $INSTALLED " in
    *" $name "*) ;;
    *)
      systemctl disable --now "$name" >/dev/null 2>&1 || true
      rm -f "$f"
      echo "  - $name（已废弃，停用并删除）"
      ;;
  esac
done

echo
echo "=== 3. 重载 systemd 并启用所有定时器 ==="
systemctl daemon-reload
for f in "$SRC"/lynkco-*.timer; do
  [ -f "$f" ] || continue
  t=$(basename "$f")
  systemctl enable "$t" >/dev/null 2>&1 || true
  # 时间表变更后必须 restart，否则 systemd 沿用旧的 NEXT 触发点
  systemctl restart "$t" >/dev/null 2>&1 || true
  if systemctl is-enabled "$t" >/dev/null 2>&1; then
    echo "  ✓ $t 已启用"
  else
    echo "  [警告] $t 启用失败"
  fi
done

echo
echo "=== 4. 清理 crontab 里会导致重复执行的旧任务 ==="
# 跑 unit 的用户：优先 sudo 发起者
RUN_USER="${SUDO_USER:-$(id -un)}"
if crontab -u "$RUN_USER" -l 2>/dev/null | grep -qE 'run_sign\.sh|check_health\.py'; then
  crontab -u "$RUN_USER" -l 2>/dev/null \
    | grep -vE 'run_sign\.sh|check_health\.py|lynk-auto-sign/logs|领克' > /tmp/ct_clean 2>/dev/null
  crontab -u "$RUN_USER" /tmp/ct_clean 2>/dev/null
  rm -f /tmp/ct_clean
  echo "  已从 crontab 移除签到相关任务（改由 systemd 调度）"
else
  echo "  crontab 里没有重复任务，无需处理"
fi

echo
echo "=== 5. 定时器状态（NEXT 就是下次执行时间）==="
systemctl list-timers 'lynkco-*' --no-pager 2>/dev/null || true

echo
echo "=== 6. 时区确认（必须是 CST +0800）==="
date

echo
echo "[完成] 手动验证某个账号：sudo systemctl start 'lynkco-sign.service'"
echo "       查看输出：journalctl -u lynkco-sign -n 30 --no-pager"
