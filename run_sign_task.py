#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron 调用入口：执行签到并推送结果，异常时也推送（失败告警）。

与直接跑 lynkco_daily_tasks.py 的区别：
- 任何阶段的异常（token 失效、接口报错、网络不通）都会推一条失败通知，
  不会静默失败
- 支持 --quiet-if-signed：当天已签到时跳过推送，用于 12:30 的兜底重试

用法：
    python3 run_sign_task.py                    # 主账号（env.json），正常推送
    python3 run_sign_task.py --quiet-if-signed  # 当日已签到时不推送
    python3 run_sign_task.py --account 2        # 第 2 个账号（env.2.json）
"""
import datetime
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import account  # noqa: E402  必须最先调用：它决定读哪个 env 文件

ENV_PATH, ACCOUNT_LABEL, ARGS = account.parse()
QUIET_IF_SIGNED = "--quiet-if-signed" in ARGS

from lynkco_common import env_value  # noqa: E402
from lynkco_daily_tasks import (  # noqa: E402
    build_markdown_report,
    load_token,
    run_daily_tasks,
)
from lynkco_notify import send_bark_notification, send_notifications  # noqa: E402

TITLE = "领克App · 每日任务" + account.title_suffix()
FAIL_TITLE = "领克签到 · 执行失败" + account.title_suffix()
LOG_DIR = os.path.join(HERE, "logs")
LOG_KEEP_DAYS = 60


def cleanup_old_logs() -> None:
    """顺手清理过期日志（原先是单独的 cron 任务，现由每次运行顺带完成）。"""
    cutoff = datetime.datetime.now() - datetime.timedelta(days=LOG_KEEP_DAYS)
    try:
        for path in os.scandir(LOG_DIR):
            if not (path.is_file() and path.name.startswith("sign_") and path.name.endswith(".log")):
                continue
            if datetime.datetime.fromtimestamp(path.stat().st_mtime) < cutoff:
                os.unlink(path.path)
                print(f"[清理] 删除过期日志 {path.name}")
    except OSError as exc:
        print(f"[警告] 清理日志失败（不影响签到）: {exc}", file=sys.stderr)


def notify_failure(stage: str, exc: Exception) -> None:
    """发送失败告警。告警本身失败时只打印，绝不抛出，避免掩盖原始错误。"""
    tb = traceback.format_exc()
    msg = f"{type(exc).__name__}: {exc}"
    low = msg.lower()

    # 网关 AppKey 被收回 vs token 失效，处理方式完全不同，必须分开提示，
    # 否则会被 “unauthorized” 关键词误判成 refreshToken 过期，白折腾一圈。
    key_dead = "unauthorized consumer" in low or "http 403" in low or "status 403" in low
    title = ("🚨 领克签到 · 密钥失效" + account.title_suffix()) if key_dead else FAIL_TITLE

    hints = []
    if key_dead:
        hints.append("- **不是 token 问题**：网关返回 `Unauthorized Consumer`，说明领克把 AppKey 换掉了")
        hints.append("- 修复：本机运行 `python3 auto_heal.py`（提取新 key 并写回各账号配置）")
        hints.append("- 或按 README「常见问题」换上新的 nativeAppKey / nativeAppSecret")
    elif any(k in low for k in ("refresh", "crowded", "expired", "401")):
        hints.append("- refreshToken 可能已失效，重跑 `python3 lynk_login_web.py`")
    else:
        hints.append("- 先看日志确认具体报错")

    log_name = account.log_filename(ENV_PATH)
    hints.append(f"- 账号：**{ACCOUNT_LABEL or '主账号'}**（{os.path.basename(ENV_PATH)}）")
    hints.append(f"- 日志：`tail -30 logs/{log_name}`")
    hints.append("- 密钥哨兵：`python3 watch_key.py --status`（每 3 小时自动巡检）")

    body = "\n".join(
        [
            f"### ❌ {stage}",
            "",
            f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
            f"- 错误：`{msg[:200]}`",
            "",
            "#### 处理建议",
            *hints,
            "",
            "```",
            tb.strip()[-700:],
            "```",
        ]
    )

    try:
        resp = send_bark_notification(title, body)
        print(f"[告警] 失败通知已发送: {resp}")
    except Exception as notify_exc:  # noqa: BLE001
        print(f"[警告] 失败通知也发不出去: {notify_exc}", file=sys.stderr)


def share_enabled() -> bool:
    """该账号是否执行分享任务。

    优先级：环境变量 LYNKCO_DO_SHARE > env 文件里的 share.enabled > 默认开启。
    某些账号的分享会被风控长期拦下（拿不到 shareCode 或加了不计数），
    这时把 share.enabled 设成 false 可避免每天白白触发风控。
    """
    raw = (os.environ.get("LYNKCO_DO_SHARE") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    try:
        with open(ENV_PATH, encoding="utf-8") as fh:
            cfg = json.load(fh)
        return bool((cfg.get("share") or {}).get("enabled", True))
    except (OSError, ValueError):
        return True


def main() -> int:
    started = time.time()
    do_share = share_enabled()
    print(f"=== 开始 {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===")
    print(f"[账号] {ACCOUNT_LABEL or '主账号'}  配置={os.path.basename(ENV_PATH)}"
          f"  分享={'开' if do_share else '关'}")
    cleanup_old_logs()

    try:
        token = load_token()
        result = run_daily_tasks(token, do_share=do_share)
    except Exception as exc:  # noqa: BLE001
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        notify_failure("签到执行中断", exc)
        return 1

    body = build_markdown_report(result)
    if ACCOUNT_LABEL:
        body = f"**{ACCOUNT_LABEL}**\n\n{body}"
    print("\n=== 推送内容 ===")
    print(body)

    if QUIET_IF_SIGNED and result.get("already_signed"):
        print("\n[信息] 今日已签到，静默模式跳过推送")
        print(f"=== 结束，用时 {time.time() - started:.1f}s ===")
        return 0

    try:
        notify_result = send_notifications(
            TITLE, body, icon=env_value("LYNKCO_BARK_ICON") or None
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 推送失败（不影响签到结果）: {exc}", file=sys.stderr)
        notify_result = {"error": str(exc)}

    sent = [
        name
        for name, value in (notify_result or {}).items()
        if isinstance(value, dict) and not value.get("skipped")
    ]
    print(f"\n[推送] 成功渠道: {sent or '无'}")
    print(f"=== 结束，用时 {time.time() - started:.1f}s ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
