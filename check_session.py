#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
会话体检：查看当前 token / refreshToken 还能撑多久。

用法：
    python3 check_session.py              # 主账号
    python3 check_session.py --account 2  # 第 2 个账号

会做一次续期（等同于脚本每天运行时的动作），因此也会顺带把有效期
往后顺延 30 天——这本身无害，不会影响手机上正在使用的会话。
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import account  # noqa: E402  必须最先调用：它决定读哪个 env 文件

ENV_PATH, ACCOUNT_LABEL, _ = account.parse()

import lynkco_login as L  # noqa: E402


def fmt(ms):
    if not ms:
        return "未知"
    ts = int(ms) / 1000 if int(ms) > 1e11 else int(ms)
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def days_left(ms):
    if not ms:
        return None
    ts = int(ms) / 1000 if int(ms) > 1e11 else int(ms)
    return (datetime.datetime.fromtimestamp(ts) - datetime.datetime.now()).total_seconds() / 86400


def main():
    path = ENV_PATH
    cfg = json.load(open(path, encoding="utf-8"))
    user = cfg["user"]

    if not user.get("refreshToken"):
        print(f"[错误] {os.path.basename(path)} 里没有 refreshToken，需要先登录或抓包")
        return 1

    print("=" * 52)
    print("  领克会话体检")
    print(f"  账号              {ACCOUNT_LABEL or '主账号'}（{os.path.basename(path)}）")
    print("=" * 52)
    print(f"  设备 ID           {user.get('deviceId')}")
    print(f"  现在              {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")

    # token 剩余时间（本地记录）
    remain = None
    if user.get("tokenExpireAt"):
        remain = days_left(user["tokenExpireAt"]) * 86400
        print(f"  本地 token 到期   {fmt(user['tokenExpireAt'])}"
              f"（{remain / 60:.0f} 分钟后，脚本运行时会自动续）")

    # 续期，拿到服务端给的真实有效期
    try:
        new = L.refresh_token(user["refreshToken"], user["deviceId"])
    except Exception as exc:
        print()
        print(f"  [失败] 续期被拒绝：{exc}")
        print("         说明 refreshToken 已失效，需要重新登录/抓包。")
        return 2

    ra = new.get("refreshExpireAt")
    d = days_left(ra)

    print()
    print(f"  续期结果          ✅ 成功")
    print(f"  token 新到期      {fmt(new.get('expireAt'))}")
    print(f"  refreshToken 到期 {fmt(ra)}")

    if d is not None:
        print(f"  会话还能撑        {d:.1f} 天")
        print()
        if d < 7:
            print("  ⚠ 剩余不足 7 天，请尽快确认每日任务在正常运行")
        else:
            print("  ✅ 每日任务正常运行时，这个 30 天窗口会不断往后顺延，永不过期")

    # 回写额外字段，方便下次直接读（上游代码不读这个字段，仅作记录）
    changed = False
    if new.get("refreshToken") and new["refreshToken"] != user.get("refreshToken"):
        user["refreshToken"] = new["refreshToken"]
        changed = True
    if new.get("expireAt"):
        user["tokenExpireAt"] = new["expireAt"]
        changed = True
    if ra:
        user["refreshExpireAt"] = ra
        changed = True
    if changed:
        json.dump(cfg, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)
        print()
        print(f"  已回写 {os.path.basename(path)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
