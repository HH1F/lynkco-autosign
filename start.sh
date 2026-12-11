#!/bin/sh
# 领克签到 · 一键启动
#
#   ./start.sh              检查环境 -> 校验 env.json -> 试跑一次 -> 安装定时任务
#   ./start.sh --check      只校验配置，不跑不装
#   ./start.sh --once       校验 + 试跑一次，不装定时任务
#   ./start.sh --install    校验通过后只装定时任务
#
# 配置位置只有一个：本目录下的 env.json（看 env.example.json）。
set -u

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$DIR" || exit 1

MODE=all
case "${1:-}" in
  --check)   MODE=check ;;
  --once)    MODE=once ;;
  --install) MODE=install ;;
  -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) echo "[错误] 未知参数：$1（用 --help 看用法）"; exit 1 ;;
esac

ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo; echo "[错误] $*"; exit 1; }

# ---------- 1. 环境 ----------
echo "=== 1/4 环境检查 ==="
command -v python3 >/dev/null 2>&1 || die "没找到 python3，请先安装 Python 3.9+"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || die "Python 版本过低（需要 3.9+），当前 $(python3 -V 2>&1)"
ok "$(python3 -V 2>&1)"

MISSING=$(python3 - <<'PY'
import importlib.util
print("" if importlib.util.find_spec("requests") else "requests")
PY
)

if [ -n "$MISSING" ]; then
  echo "  ! 缺少依赖：$MISSING，尝试安装…"
  # 只试一次、超时收紧：没外网的机器上要快速失败而不是卡住
  timeout 120 python3 -m pip install -q --timeout 10 --retries 0 -r requirements.txt 2>/dev/null \
    || timeout 120 python3 -m pip install -q --timeout 10 --retries 0 --break-system-packages -r requirements.txt 2>/dev/null \
    || die "装不上请求库 requests。请手动执行：pip3 install requests（或 pip3 install --break-system-packages requests）"
  python3 -c 'import requests' || die "依赖装上但导入仍失败，检查 pip 装到了哪个 Python"
  ok "依赖已安装"
else
  ok "依赖齐全"
fi

# ---------- 2. 配置 ----------
echo
echo "=== 2/4 配置检查（env.json）==="
if [ ! -f env.json ]; then
  cp env.example.json env.json
  chmod 600 env.json
  warn "已生成 env.json（权限 600），但里面是空的"
  echo
  echo "  请打开 env.json 填这 5 项，然后重跑 ./start.sh"
  echo
  echo "    user.token            登录态"
  echo "    user.refreshToken     登录态续期   ← 这三项：抓包 apply_capture.py 自动填"
  echo "    user.deviceId         设备 ID"
  echo "    secrets.nativeAppKey     网关密钥 ← 见 README「配置」第 3 步"
  echo "    secrets.nativeAppSecret  网关密钥 ← 见 README「配置」第 3 步"
  echo
  echo "  也可以用 python3 lynk_login_web.py 登录，但那会把手机 App 顶下线。"
  echo "  详细说明见 README「配置」第 2 步。"
  echo
  exit 1
fi

chmod 600 env.json 2>/dev/null || true

CHECK_OUT=$(python3 - <<'PY'
import json, os, sys

try:
    with open("env.json", encoding="utf-8") as f:
        d = json.load(f)
except Exception as e:
    print("BAD|env.json 不是合法 JSON：%s" % e)
    sys.exit(0)

user = d.get("user") or {}
sec = d.get("secrets") or {}

need = [
    ("user.token", user.get("token"), "登录 token"),
    ("user.refreshToken", user.get("refreshToken"), "登录续期 token"),
    ("user.deviceId", user.get("deviceId"), "设备 ID"),
    ("secrets.nativeAppKey", sec.get("nativeAppKey"), "网关 AppKey"),
    ("secrets.nativeAppSecret", sec.get("nativeAppSecret"), "网关 AppSecret"),
]
miss = [(k, label) for k, v, label in need if not str(v or "").strip()]
if miss:
    for k, label in miss:
        print("MISS|%s|%s" % (k, label))
else:
    print("OK|%s" % ((d.get("device") or {}).get("model") or "未指定机型"))
PY
)

echo "$CHECK_OUT" | while IFS='|' read -r tag a b; do
  case "$tag" in
    BAD) echo "  ! $a"; echo "    → 检查多删了逗号、或缺少双引号；不确定就 rm env.json 重新生成" ;;
    MISS) echo "  ! 未填写：$a（$b）" ;;
    OK)  echo "  ✓ 5 项必填都已就位" ;;
  esac
done

case "$CHECK_OUT" in
  BAD*|MISS*)
    echo
    echo "  填完再跑 ./start.sh。token 三项有两个来源："
    echo "    mitmdump -s capture_token.py   →  python3 apply_capture.py   # 抓包，不影响手机"
    echo "    python3 lynk_login_web.py                                   # 网页登录，会顶掉手机 App"
    echo "  网关密钥两项见 README「配置」第 3 步。"
    exit 1
    ;;
esac

if [ "$MODE" = "check" ]; then
  echo
  echo "[完成] 配置校验通过，可以跑 ./start.sh 了"
  exit 0
fi

# ---------- 3. 试跑 ----------
echo
echo "=== 3/4 试跑一次（真实签到，日志 logs/）==="
if [ "$MODE" = "install" ]; then
  warn "跳过试跑（--install）"
else
  ./run_sign.sh
  RC=$?
  echo
  if [ "$RC" -eq 0 ]; then
    ok "试跑成功，签到接口已跑通"
    # 把日志里最关键的一两行提出来，免得用户还要自己翻文件
    grep -aE "今日已签到|签到成功|积分" "logs/sign_$(date +%Y%m%d).log" 2>/dev/null \
      | grep -av "^### " | head -n 1 | sed 's/^/    /' || true
  else
    warn "试跑返回 $RC，看下面的日志尾部，或 python3 watch_key.py --status 查密钥状态"
    tail -n 15 "logs/sign_$(date +%Y%m%d).log" 2>/dev/null || true
    echo
    echo "  常见原因：token 过期（重新抓包 apply_capture.py）、"
    echo "            网关密钥被官方换掉（python3 watch_key.py --status 看是不是 400/403）"
    die "试跑未通过，先修好再装定时任务"
  fi
fi

if [ "$MODE" = "once" ]; then
  echo
  echo "[完成] 试跑通过。要装定时任务就再跑：sudo ./start.sh --install"
  exit 0
fi

# ---------- 4. 安装定时任务 ----------
echo
echo "=== 4/4 安装定时任务 ==="
if [ "$(id -u)" -eq 0 ]; then
  ./install_services.sh
else
  if [ -t 0 ]; then
    echo "  需要 root 安装 systemd 定时器，下面会让你输一次密码"
    sudo ./install_services.sh || die "安装失败，可手动执行：sudo ./install_services.sh"
  else
    warn "当前不是 root 也没有终端，跳过安装"
    echo
    if [ "$MODE" = "install" ]; then
      echo "[完成] 配置校验通过。请手动执行一次：sudo ./start.sh --install"
    else
      echo "[完成] 试跑通过。请手动执行一次：sudo ./start.sh --install"
    fi
    exit 0
  fi
fi

echo
echo "[完成] 已开始自动签到。看下次执行时间：systemctl list-timers 'lynkco-*'"
