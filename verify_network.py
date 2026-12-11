# -*- coding: utf-8 -*-
"""
网络自证工具：跑一次完整的每日任务，把每一个出站请求的域名打印出来。

用法：
    python verify_network.py

它会 hook 住 requests 的底层发送方法，任何 HTTP 请求都逃不掉。
跑完你会看到一份请求清单 —— 除了领克/吉利官方域名和你自己配置的推送渠道，
不应该出现任何其他地址。

注意：本工具只打印，不修改、不拦截、不上传任何东西。
"""
import sys

import requests

_real_request = requests.Session.request

LOG = []


def _patched(self, method, url, *args, **kwargs):
    try:
        host = url.split("://", 1)[-1].split("/", 1)[0]
        LOG.append((method.upper(), host, str(url)[:140]))
        print(f"  → {method.upper():4s} {host}")
    except Exception:
        pass
    return _real_request(self, method, url, *args, **kwargs)


requests.Session.request = _patched

# 已知的合法域名（领克官方 + 常见推送服务）
ALLOW = {
    "app-api-gw-toc.lynkco.com",
    "app-services.lynkco.com.cn",
    "h5.lynkco.com",
    "h5.lynkco.cn",
    "captcha4.geely.com",
    "api.day.app",
    "qyapi.weixin.qq.com",
    "oapi.dingtalk.com",
    "open.feishu.cn",
    "api.telegram.org",
    "sctapi.ftqq.com",
    "www.pushplus.plus",
}

if __name__ == "__main__":
    print("=" * 62)
    print("领克签到 · 出站请求监控")
    print("=" * 62)
    print("\n开始执行每日任务，实时打印所有网络请求：\n")

    try:
        from lynkco_daily_tasks import run_and_notify
        run_and_notify()
    except SystemExit:
        pass
    except Exception as e:
        print(f"\n[任务异常] {type(e).__name__}: {e}")

    print("\n" + "=" * 62)
    print("请求汇总")
    print("=" * 62)

    if not LOG:
        print("没有发出任何请求（可能缺 token，先跑 1-登录.bat）")
        sys.exit(0)

    hosts = {}
    for method, host, url in LOG:
        hosts.setdefault(host, 0)
        hosts[host] += 1

    print(f"\n共 {len(LOG)} 个请求，涉及 {len(hosts)} 个域名：\n")
    unknown = []
    for host, n in sorted(hosts.items(), key=lambda x: -x[1]):
        mark = "✓" if host in ALLOW or host.endswith(".lynkco.com") \
            or host.endswith(".lynkco.com.cn") or host.endswith(".geely.com") else "⚠ 未知"
        if mark != "✓":
            unknown.append(host)
        print(f"  {mark}  {host:38s} {n} 次")

    print("\n" + "-" * 62)
    if unknown:
        print("⚠ 发现非官方域名，请勿继续使用：")
        for h in unknown:
            print(f"   - {h}")
    else:
        print("结论：全部请求均发往领克/吉利官方域名或你自己配置的推送渠道。")
    print("-" * 62)
