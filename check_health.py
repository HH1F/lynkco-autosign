#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日自检：确认今天真的跑过签到，异常才推送。

放在 systemd timer 里每天 20:00 执行。检查项：
1. 今天的日志文件是否存在（不存在 = 定时任务没跑）
2. 日志里是否有「结束 (exit=0)」
3. 是否出现 [失败] / Traceback / 推送失败

一切正常时完全静默，不打扰。

用法：
    python3 check_health.py              # 主账号
    python3 check_health.py --account 2  # 第 2 个账号
"""
import datetime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import account  # noqa: E402  必须最先调用：它决定读哪个 env 文件

ENV_PATH, ACCOUNT_LABEL, _ = account.parse()

LOG_DIR = os.path.join(HERE, "logs")


def send_alert(title: str, body: str) -> None:
    try:
        from lynkco_notify import send_bark_notification

        resp = send_bark_notification(title + account.title_suffix(), body)
        print(f"[告警] 已发送: {resp}")
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 告警发送失败: {exc}", file=sys.stderr)


def main() -> int:
    today = datetime.date.today()
    log_name = account.log_filename(ENV_PATH, today)
    log_path = os.path.join(LOG_DIR, log_name)

    if not os.path.exists(log_path):
        send_alert(
            "领克签到 · 今天没有记录",
            "\n".join(
                [
                    "### ⚠️ 今天没有签到记录",
                    "",
                    f"- 账号：**{ACCOUNT_LABEL or '主账号'}**（{os.path.basename(ENV_PATH)}）",
                    f"- 日期：**{today:%Y-%m-%d}**",
                    f"- 期望日志：`logs/{log_name}`",
                    "",
                    "#### 可能原因",
                    "- 定时任务被清空（NAS 系统更新后常见）",
                    "- systemd 没启动 / unit 文件丢失",
                    "- NAS 在 08:30 和 12:30 都处于关机状态",
                    "",
                    "#### 处理",
                    "```bash",
                    f"cd {HERE}",
                    "systemctl list-timers 'lynkco-*'   # 看定时器还在不在",
                    "sudo ./install_services.sh         # 不在就一键恢复",
                    "./run_sign.sh                      # 手动补签一次",
                    "```",
                ]
            ),
        )
        return 1

    with open(log_path, encoding="utf-8", errors="replace") as fh:
        content = fh.read()

    problems = []
    if f"结束 (exit=0)" not in content:
        problems.append("- 日志里没有「结束 (exit=0)」，脚本可能中断")
    for marker in ("[失败]", "Traceback", "推送失败"):
        if marker in content:
            problems.append(f"- 日志出现 `{marker}`")

    if not problems:
        print(f"[正常] {today:%Y-%m-%d} 签到记录完整，静默")
        return 0

    tail = "\n".join(content.strip().splitlines()[-12:])
    send_alert(
        "领克签到 · 今天执行异常",
        "\n".join(
            [
                "### ⚠️ 今天的执行有异常",
                "",
                f"- 账号：**{ACCOUNT_LABEL or '主账号'}**（{os.path.basename(ENV_PATH)}）",
                f"- 日期：**{today:%Y-%m-%d}**",
                *problems,
                "",
                "#### 日志尾部",
                "```",
                tail[-900:],
                "```",
            ]
        ),
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
