#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
领克 App 签名密钥哨兵：密钥被官方轮换时**尽早**报警，而不是等 00:01 签到
报 403 才发现（那时只能被动救火）。

两道互相独立的检测：

1) 存活探针 —— 判「现在到底还能不能用」，零副作用
   POST /up/api/v1/__no_such_api__   （一个不存在的路径）

   阿里云网关的鉴权发生在转发之前，所以：
     · key 有效   -> 请求被转发到后端 -> Spring 兜底返回 404 Not Found
     · key 被收回 -> 网关直接 403 Unauthorized Consumer，请求到不了后端

   因此：
     404/2xx              = 活着（请求已穿过网关鉴权）
     403/401              = AppKey 被收回（Unauthorized Consumer）
     400 Invalid Signature = key 还在但 appSecret 变了
     5xx / 超时           = 未知，不下结论、不报警（避免误报）
   这个探测不需要 token、不碰任何业务接口、不产生任何业务副作用，
   所以可以每 3 小时跑一次。

2) 版本哨兵 —— 判「是不是快要换了」，提前数天
   GET https://app-api-gw-toc.lynkco.com/app/newest/info（147 字节）
   领克发新版 App 往往伴随密钥轮换（历史上有过发版后旧 key 被静默收回的情况），
   版本一变就提醒，等于把「发现时间」从签到失败提前到发版当天。

报警策略：只在状态**翻转**时推送（失效只报一次、恢复报一次、版本变化各报一次），
不会每 3 小时重复轰炸。

**自愈**：一旦确认失效，会自动调用 `auto_heal.py` —— 走 GitHub Actions 把新的
appKey/appSecret 提取回来、用探针验证通过后再写进两个 env 文件，并立刻补签。
自愈失败才推「需要人工」的告警（带 auto_heal 的退出码和日志尾巴）。

用法：
    python3 watch_key.py            # 正常巡检（systemd 定时调用）
    python3 watch_key.py --no-notify  # 只打印，不推送
    python3 watch_key.py --no-heal    # 只报警，不自动换密钥
    python3 watch_key.py --force      # 忽略状态，强制重新判定并推送
    python3 watch_key.py --status     # 只看当前状态，不写状态文件、不推送
"""
import datetime
import json
import os
import subprocess
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

from lynkco_common import (  # noqa: E402
    BASE_URL,
    build_ios_signature,
    build_native_app_headers,
    load_env_data,
)
from lynkco_notify import send_notifications  # noqa: E402

# 故意使用一个不存在的接口路径：后端只要有兜底处理就返回 404，
# 网关若不放行则返回 403，两者可清晰区分，且不会触发任何业务逻辑。
PROBE_PATH = "/up/api/v1/__no_such_api__"
VERSION_URL = "https://app-api-gw-toc.lynkco.com/app/newest/info"
STATE_FILE = os.path.join(HERE, "key_watch_state.json")
LOG_DIR = os.path.join(HERE, "logs")
LOG_FILE = os.path.join(LOG_DIR, "key_watch.log")
LOG_MAX_BYTES = 1024 * 1024

TIMEOUT = 20
# 首次判死不算数，隔一会儿再判一次，两次都 403 才认定失效（防抖动/防误报）
CONFIRM_DELAY = 15

TITLE_DEAD = "🚨 领克密钥已失效 · 签到必失败"
TITLE_SIG = "🚨 领克签名被拒 · appSecret 可能已换"
TITLE_VERSION = "⚠️ 领克 App 发版 · 密钥可能轮换"
TITLE_OK = "✅ 领克密钥已恢复"
TITLE_HEALED = "🔧 领克密钥已自动更换"
GROUP = "LynkCo签到"

# 自愈：检测到失效时调用 auto_heal.py（GitHub Actions 提取 → 验证 → 写入 → 补签）
HEAL_SCRIPT = os.environ.get("LYNKCO_HEAL_SCRIPT") or os.path.join(HERE, "auto_heal.py")
HEAL_TIMEOUT = 2400          # 等 workflow + 取件 + 补签的总上限
MAX_HEAL_PER_EPISODE = 2     # 同一次失效最多自动尝试几次，防止反复烧 runner 时间


# --------------------------------------------------------------------------- #
# 状态文件
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    default = {
        "aliveState": "",          # alive / dead / unknown
        "versions": {},            # {"iOS": "4.3.0", "android": "4.2.9", ...}
        "lastProbe": {},           # 最近一次探针结果
        "lastRun": "",
        "alerted": {},             # 各事件最近一次推送时间
    }
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            default.update(data)
    except (OSError, ValueError):
        pass
    return default


def save_state(state: dict) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, sort_keys=True)
    except OSError as exc:
        print(f"[警告] 状态文件写入失败: {exc}", file=sys.stderr)


def log_line(text: str) -> None:
    """追加一行到 logs/key_watch.log（超过 1MB 自动截断重建）。"""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp} {text}\n"
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
            with open(LOG_FILE, encoding="utf-8", errors="replace") as fh:
                tail = fh.readlines()[-2000:]
            with open(LOG_FILE, "w", encoding="utf-8") as fh:
                fh.writelines(tail)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# 密钥存活探针
# --------------------------------------------------------------------------- #
def current_app_key() -> str:
    """读取当前生效的 nativeAppKey（含环境变量覆盖），只用于展示和日志。"""
    try:
        import lynkco_common
        return str(lynkco_common.NATIVE_APP_KEY or "").strip()
    except Exception:  # noqa: BLE001
        return str((load_env_data().get("secrets") or {}).get("nativeAppKey") or "").strip()


def mask_key(key: str) -> str:
    """密钥脱敏：只保留前 3 后 2 位，和上游项目日志口径一致。"""
    if not key:
        return "(未配置)"
    return key if len(key) <= 6 else f"{key[:3]}***{key[-2:]}"


def probe_once() -> dict:
    """发一次探针，返回 {state, status, body}。异常一律归为 unknown。"""
    session = requests.Session()
    session.trust_env = False  # 不继承桌面/系统代理，避免走死代理
    headers = {
        **build_ios_signature(
            "POST", PROBE_PATH, token="", accept="application/json",
            content_type="application/json; charset=UTF-8", body=b"{}",
        ),
        "ca_version": "1",
        "x-requiretoken": "false",
        **build_native_app_headers(),
    }
    try:
        resp = session.post(BASE_URL + PROBE_PATH, headers=headers, data=b"{}", timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {"state": "unknown", "status": 0, "body": f"{type(exc).__name__}: {exc}"}

    body = resp.text[:300].replace("\n", " ")
    low = body.lower()
    if resp.status_code in (401, 403):
        # 网关在转发前就拒绝了：AppKey 未授权给这个 API 组（被收回）
        state = "dead"
    elif resp.status_code < 300 or resp.status_code == 404:
        # 404 是后端 Spring 的兜底响应，说明请求已经穿过网关鉴权
        state = "alive"
    elif resp.status_code == 400 and "signature" in low:
        # key 还存在但算不出正确签名：appSecret 被换了，或本地 key/secret 配错
        state = "bad_signature"
    else:
        state = "unknown"
    return {"state": state, "status": resp.status_code, "body": body}


def check_alive() -> dict:
    """探针 + 二次确认。只有两次都不是 alive 才下结论，防抖动/防误报。"""
    first = probe_once()
    print(f"[探针] 第 1 次：{first['state']} HTTP {first['status']} {first['body'][:120]}")
    if first["state"] == "alive":
        return first
    if first["state"] == "unknown":
        return first
    print(f"[探针] 疑似异常，{CONFIRM_DELAY}s 后二次确认……")
    time.sleep(CONFIRM_DELAY)
    second = probe_once()
    print(f"[探针] 第 2 次：{second['state']} HTTP {second['status']} {second['body'][:120]}")
    if second["state"] == "alive":
        second["flapping"] = True
    return second


# --------------------------------------------------------------------------- #
# 版本哨兵
# --------------------------------------------------------------------------- #
def fetch_versions() -> dict:
    """取官方最新版本号，返回 {"iOS": "4.3.0", "android": "4.2.9", "harmony": "4.3.0"}。"""
    session = requests.Session()
    session.trust_env = False
    resp = session.get(VERSION_URL, timeout=TIMEOUT,
                       headers={"User-Agent": "LynkCoHelper/1.0"})
    resp.raise_for_status()
    data = (resp.json() or {}).get("data") or {}
    result = {}
    for raw_key, label in (
        ("iOSNewestVersion", "iOS"),
        ("androidNewestVersion", "android"),
        ("harmonyNewestVersion", "harmony"),
    ):
        value = str(data.get(raw_key) or "").strip().lstrip("Vv")
        if value:
            result[label] = value
    return result


# --------------------------------------------------------------------------- #
# 推送
# --------------------------------------------------------------------------- #
def notify(title: str, body: str, level: str = "active") -> None:
    print(f"\n=== 推送：{title} ===\n{body}")
    try:
        result = send_notifications(title, body, group=GROUP)
        sent = [k for k, v in (result or {}).items()
                if isinstance(v, dict) and not v.get("skipped")]
        print(f"[推送] 成功渠道: {sent or '无'}")
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] 推送失败: {exc}", file=sys.stderr)


def dead_body(probe: dict, key: str, note: str = "", tail: str = "") -> str:
    lines = [
        "### 网关已不再放行当前的 AppKey",
        "",
        f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
        f"- 探针：`POST {PROBE_PATH}` → **HTTP {probe['status']}**",
        f"- 当前 key：`{mask_key(key)}`",
        f"- 响应：`{probe['body'][:150]}`",
        "",
        "#### 意味着什么",
        "- 与 11/15 那次 403 同源：领克把网关 AppKey 换掉了，旧 key 的 `/up/**` 授权被收回",
        "- 今晚 00:01 的签到**一定会失败**，需要换 key 才能恢复",
    ]
    if note:
        lines += ["", f"#### 自动修复未成功", f"- {note}"]
        if tail:
            lines += ["", "```", tail[-500:], "```"]
    lines += [
        "",
        "#### 手动处理",
        "1. 在本机或其他环境运行 auto_heal.py（GitHub Actions 自动提取 → 写回所有账号配置）",
        "2. 或按 README「常见问题」换上新的 nativeAppKey / nativeAppSecret",
        "3. 换好后手动跑一次 `sudo systemctl start lynkco-sign.service` 验证",
    ]
    return "\n".join(lines)


def signature_body(probe: dict, key: str, note: str = "", tail: str = "") -> str:
    lines = [
        "### 网关认得这个 AppKey，但不认我们的签名",
        "",
        f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
        f"- 探针：`POST {PROBE_PATH}` → **HTTP {probe['status']}**",
        f"- 当前 key：`{mask_key(key)}`",
        f"- 响应：`{probe['body'][:150]}`",
        "",
        "#### 两种可能",
        "1. 领克换了 `appSecret`（key 没换、secret 换了）—— 11/15 就是这样，必须配套换",
        "2. 本地 `env.json` / `env.2.json` 的 key 与 secret 不成对（改了一半）",
    ]
    if note:
        lines += ["", "#### 自动修复未成功", f"- {note}"]
        if tail:
            lines += ["", "```", tail[-500:], "```"]
    lines += [
        "",
        "#### 手动处理",
        "1. 本机运行 `python gh_extract.py --apply` 重新提取完整的一对 key/secret",
        "2. 确认两个 env 文件的 `secrets` 段完全一致",
    ]
    return "\n".join(lines)


def version_body(new: dict, old: dict) -> str:
    diffs = [f"`{k}` {old.get(k, '?')} → **{new[k]}**" for k in new if old.get(k) and old.get(k) != new[k]]
    lines = [
        "### 官方发了新版本 App",
        "",
        f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
        *[f"- {d}" for d in diffs or ["版本号较上次有变化"]],
        "",
        "#### 为什么要管这件事",
        "- 历史情况：某次发版确实换了网关 AppKey，随后旧 key 被静默收回，导致签到 403",
        "- 发版之后的一段时间里旧 key 仍可用，随后被静默收回 —— 这就是 11/15 的 403",
        "",
        "#### 建议",
        "- 别等签到失败：现在就跑一次 `python gh_extract.py` 看 key 有没有变",
        "- 哨兵每 3 小时会再探一次真实可用性，真失效会另外单独告警",
    ]
    return "\n".join(lines)


def healed_body(key: str, tail: str) -> str:
    lines = [
        "### 新密钥已自动取回并写入",
        "",
        f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
        f"- 新 key：`{mask_key(key)}`",
        "- 流程：GitHub Actions 提取 → 探针验证通过 → 写入 `env.json` / `env.2.json` → 补签",
        "",
        "#### 已做的事",
        "- 候选密钥先用探针验过才落盘（验不过就丢弃，绝不覆盖还能用的旧值）",
        "- 所有账号都补跑了一次签到（接口幂等，已签会跳过）",
    ]
    if tail:
        lines += ["", "```", tail[-600:], "```"]
    return "\n".join(lines)


def run_heal() -> tuple[int, str]:
    """调 auto_heal.py 走 GitHub Actions 自动换密钥。返回 (退出码, 输出尾巴)。"""
    if not os.environ.get("LYNKCO_GH_REPO"):
        return -2, "未配置 LYNKCO_GH_REPO，跳过自愈（见 README「自动换密钥」）"
    if not os.path.exists(HEAL_SCRIPT):
        return -1, "auto_heal.py 不存在"
    print("[自愈] 检测到失效，开始自动提取新密钥（GitHub Actions，约 3~8 分钟）……")
    try:
        proc = subprocess.run(
            [sys.executable, HEAL_SCRIPT, "--quiet"],
            cwd=HERE, capture_output=True, text=True, timeout=HEAL_TIMEOUT,
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        print(out[-2000:])
        return proc.returncode, out[-800:]
    except subprocess.TimeoutExpired:
        return 13, f"auto_heal 超过 {HEAL_TIMEOUT}s 未完成"
    except Exception as exc:  # noqa: BLE001
        return -1, f"{type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- #
def main() -> int:
    args = sys.argv[1:]
    no_notify = "--no-notify" in args
    no_heal = "--no-heal" in args
    force = "--force" in args
    status_only = "--status" in args

    print(f"=== 密钥哨兵 {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===")
    state = load_state()
    key = current_app_key()
    print(f"[配置] 当前 key：{mask_key(key)}")

    # 1) 存活探针
    probe = check_alive()
    prev_alive = state.get("aliveState") or ""

    # 2) 版本检查（失败不影响探针结论）
    try:
        versions = fetch_versions()
        print(f"[版本] {versions}")
        version_error = ""
    except Exception as exc:  # noqa: BLE001
        versions = {}
        version_error = f"{type(exc).__name__}: {exc}"
        print(f"[警告] 版本接口查询失败（不影响探针）: {version_error}")

    if status_only:
        print(f"\n[状态] 探针={probe['state']} 上次记录={prev_alive or '无'}")
        return 0

    messages = []
    bad = probe["state"] in ("dead", "bad_signature")
    first_sight = bad and (prev_alive != probe["state"] or force)

    # 先尝试自愈：只在「刚发现失效」时触发，同一轮失效最多 MAX_HEAL_PER_EPISODE 次
    healed = False
    heal_note = ""
    heal_tail = ""
    if first_sight and not no_heal:
        attempts = int(state.get("healAttempts") or 0)
        if attempts >= MAX_HEAL_PER_EPISODE:
            heal_note = f"已自动尝试 {attempts} 次仍未成功，停止重试"
            print(f"[自愈] {heal_note}")
        else:
            state["healAttempts"] = attempts + 1
            rc, heal_tail = run_heal()
            if rc == 0:
                healed = True
                key = current_app_key()  # 已写入新值
            else:
                heal_note = f"auto_heal 退出码 {rc}"

    if healed:
        messages.append((TITLE_HEALED, healed_body(key, heal_tail)))
        probe = {**probe, "state": "alive"}
        prev_alive = "alive"   # 已修好，不再发失效告警
        print("[自愈] 成功，密钥已自动更新")

    # 失效 / 验签失败 / 恢复
    if probe["state"] == "dead":
        if prev_alive != "dead" or force:
            messages.append((TITLE_DEAD, dead_body(probe, key, heal_note, heal_tail)))
            state.setdefault("alerted", {})["dead"] = datetime.datetime.now().isoformat(timespec="seconds")
        else:
            print("[信息] 密钥仍失效，已报过，不重复推送")
    elif probe["state"] == "bad_signature":
        if prev_alive != "bad_signature" or force:
            messages.append((TITLE_SIG, signature_body(probe, key, heal_note, heal_tail)))
        else:
            print("[信息] 签名仍被拒，已报过，不重复推送")
    elif probe["state"] == "alive":
        if prev_alive in ("dead", "bad_signature"):
            messages.append((TITLE_OK, "\n".join([
                "### 网关重新放行当前 AppKey",
                "",
                f"- 时间：**{datetime.datetime.now():%Y-%m-%d %H:%M:%S}**",
                f"- 探针：`POST {PROBE_PATH}` → HTTP {probe['status']}",
                f"- 当前 key：`{mask_key(key)}`",
                "",
                "签到链路应已恢复正常。",
            ])))
    else:
        print(f"[信息] 探针结果未知（HTTP {probe['status']}），本次不做结论")

    # 版本变化（第一次运行只记基线，不报警）
    old_versions = state.get("versions") or {}
    if versions and old_versions and versions != old_versions:
        messages.append((TITLE_VERSION, version_body(versions, old_versions)))

    # 落状态
    state["aliveState"] = probe["state"]
    if probe["state"] == "alive":
        state["healAttempts"] = 0   # 恢复正常 -> 下一轮失效可以重新自愈
    state["lastProbe"] = {**probe, "at": datetime.datetime.now().isoformat(timespec="seconds")}
    state["lastRun"] = datetime.datetime.now().isoformat(timespec="seconds")
    if versions:
        state["versions"] = versions
    if not status_only:
        save_state(state)
    log_line(f"probe={probe['state']} http={probe['status']} versions={versions} "
             f"key={mask_key(key)} alerts={len(messages)}")

    for title, body in messages:
        if no_notify:
            print(f"\n[跳过推送 --no-notify] {title}\n{body}")
        else:
            notify(title, body)

    if not messages:
        print("[信息] 状态无变化，不推送")
    return 0


if __name__ == "__main__":
    sys.exit(main())
