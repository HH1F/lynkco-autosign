#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按账号自动生成 systemd unit 文件（写进 ./systemd/）。

账号来源：本目录下的 env.json（主账号）以及 env.<N>.json（第 N 个账号）。
每个账号产出三个定时任务，时间依次错开 2 分钟，避免同时打接口：

    账号 i  ->  00:01+2i 签到 / 12:30+2i 兜底重试 / 20:00+2i 自检

另外全局还有一个与账号无关的「密钥哨兵」（lynkco-keywatch），
每 3 小时探一次网关是否仍放行当前 AppKey，并检查官方是否发了新版本。

主账号沿用原有 unit 名（lynkco-sign 等），第 N 个账号加 -N 后缀
（lynkco-sign-2 等），因此老服务不受影响。

用法：
    python3 gen_units.py          # 生成 / 刷新 ./systemd/
    sudo ./install_services.sh    # 安装并启用（gen_units 会被自动调用）

加账号：把 env.3.json 放进来，重跑 sudo ./install_services.sh 即可。
"""
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "systemd")
# 写进 unit 的绝对路径：默认取脚本所在目录，clone 到哪里都能直接用。
# 需要特殊值时用 LYNKCO_BASE_DIR 覆盖（例如源码与运行目录分离）。
BASE_DIR = os.environ.get("LYNKCO_BASE_DIR") or HERE

# unit 里以哪个用户运行：优先 LYNKCO_SERVICE_USER，其次 sudo 的发起者，最后当前用户
SERVICE_USER = (
    os.environ.get("LYNKCO_SERVICE_USER")
    or os.environ.get("SUDO_USER")
    or os.environ.get("USER")
    or "root"
)

SERVICE_TMPL = """[Unit]
Description=领克 App 每日签到（{hhmm} 正常执行并推送）{acc}
After=network-online.target
Wants=network-online.target
# 保证源码目录已挂载再执行（Persistent 补跑可能发生在开机早期）
RequiresMountsFor={base}

[Service]
Type=oneshot
User=__SVC_USER__
WorkingDirectory={base}
ExecStart={base}/run_sign.sh{args}
TimeoutStartSec=900
"""

NOON_TMPL = """[Unit]
Description=领克 App 签到兜底重试（{hhmm}，已签到则静默）{acc}
After=network-online.target
Wants=network-online.target
RequiresMountsFor={base}

[Service]
Type=oneshot
User=__SVC_USER__
WorkingDirectory={base}
# 兜底只补签到：分享每天一次（00:0x 那次已做），重复上报同一 shareCode
# 会被风控判成异常（11/15 就是这样把账号刷进 geetest 的）
Environment=LYNKCO_DO_SHARE=0
ExecStart={base}/run_sign.sh --quiet-if-signed{args}
TimeoutStartSec=900
"""

HEALTH_TMPL = """[Unit]
Description=领克签到每日自检（{hhmm}，异常才推送）{acc}
After=network-online.target
Wants=network-online.target
RequiresMountsFor={base}

[Service]
Type=oneshot
User=__SVC_USER__
WorkingDirectory={base}
ExecStart=/usr/bin/python3 {base}/check_health.py{args}
TimeoutStartSec=300
"""

TIMER_TMPL = """[Unit]
Description={desc}

[Timer]
OnCalendar=*-*-* {hhmm}:00
# Persistent=true：到点时 NAS 若在关机/休眠，开机后自动补跑一次
Persistent=true
AccuracySec=30s
RandomizedDelaySec=30
Unit={unit}

[Install]
WantedBy=timers.target
"""

# 密钥哨兵：与账号无关，全局只跑一份
KEYWATCH_TMPL = """[Unit]
Description=领克 App 签名密钥哨兵（存活探针 + 版本检查，异常才推送）
After=network-online.target
Wants=network-online.target
RequiresMountsFor={base}

[Service]
Type=oneshot
User=__SVC_USER__
WorkingDirectory={base}
ExecStart=/usr/bin/python3 {base}/watch_key.py
# 自愈时要等 GitHub Actions 跑完模拟器提取（约 3~8 分钟）+ 补签，给足时间
TimeoutStartSec=2400
"""

KEYWATCH_TIMER_TMPL = """[Unit]
Description={desc}

[Timer]
# 每 3 小时探一次：网关是否仍放行当前 AppKey（失效时 00:01 签到必失败）
OnCalendar=*-*-* 01,04,07,10,13,16,19,22:20:00
Persistent=true
AccuracySec=1min
Unit={unit}

[Install]
WantedBy=timers.target
"""


def discover():
    """返回 [账号编号, ...]，主账号编号为空串。顺序稳定。"""
    accounts = [""]
    for path in glob.glob(os.path.join(HERE, "env.*.json")):
        name = os.path.basename(path)[len("env."):-len(".json")]
        if name and name.isdigit() and name != "1":
            accounts.append(name)
    accounts[1:] = sorted(accounts[1:], key=int)
    return accounts


def shift(hhmm, minutes):
    h, m = (int(x) for x in hhmm.split(":"))
    total = (h * 60 + m + minutes) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def write(name, content):
    content = content.replace("User=__SVC_USER__", f"User={SERVICE_USER}")
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return name


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    accounts = discover()
    written = []

    for idx, acc in enumerate(accounts):
        suffix = "" if not acc else f"-{acc}"
        acc_note = "" if not acc else f"（账号{acc}）"
        args = "" if not acc else f" --account {acc}"
        sign_at = shift("00:01", 2 * idx)
        noon_at = shift("12:30", 2 * idx)
        health_at = shift("20:00", 2 * idx)

        written.append(write(
            f"lynkco-sign{suffix}.service",
            SERVICE_TMPL.format(hhmm=sign_at, acc=acc_note, base=BASE_DIR, args=args),
        ))
        written.append(write(
            f"lynkco-sign{suffix}.timer",
            TIMER_TMPL.format(
                desc=f"每天 {sign_at} 触发领克签到{acc_note}",
                hhmm=sign_at,
                unit=f"lynkco-sign{suffix}.service",
            ),
        ))
        written.append(write(
            f"lynkco-sign-noon{suffix}.service",
            NOON_TMPL.format(hhmm=noon_at, acc=acc_note, base=BASE_DIR, args=args),
        ))
        written.append(write(
            f"lynkco-sign-noon{suffix}.timer",
            TIMER_TMPL.format(
                desc=f"每天 {noon_at} 触发签到兜底重试{acc_note}",
                hhmm=noon_at,
                unit=f"lynkco-sign-noon{suffix}.service",
            ),
        ))
        written.append(write(
            f"lynkco-health{suffix}.service",
            HEALTH_TMPL.format(hhmm=health_at, acc=acc_note, base=BASE_DIR, args=args),
        ))
        written.append(write(
            f"lynkco-health{suffix}.timer",
            TIMER_TMPL.format(
                desc=f"每天 {health_at} 触发签到自检{acc_note}",
                hhmm=health_at,
                unit=f"lynkco-health{suffix}.service",
            ),
        ))

    # 全局密钥哨兵（与账号无关，只生成一份）
    written.append(write(
        "lynkco-keywatch.service",
        KEYWATCH_TMPL.format(base=BASE_DIR),
    ))
    written.append(write(
        "lynkco-keywatch.timer",
        KEYWATCH_TIMER_TMPL.format(
            desc="每 3 小时检查领克密钥是否仍有效 / 官方是否发新版",
            unit="lynkco-keywatch.service",
        ),
    ))

    # 清掉已不再生成的旧 unit（比如删掉 env.3.json 之后）
    stale = []
    for path in glob.glob(os.path.join(OUT_DIR, "lynkco-*")):
        name = os.path.basename(path)
        if re.match(r"^lynkco-(sign|health|keywatch).*\.(service|timer)$", name) and name not in written:
            os.unlink(path)
            stale.append(name)

    print(f"[账号] {len(accounts)} 个：{', '.join('主账号' if not a else '账号' + a for a in accounts)}")
    print(f"[生成] {len(written)} 个 unit -> {OUT_DIR}")
    for name in written:
        print(f"  + {name}")
    for name in stale:
        print(f"  - {name}（已废弃，删除）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
