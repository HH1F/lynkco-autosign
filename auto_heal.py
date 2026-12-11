#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自动换密钥：检测到 AppKey 失效后，不需要人工介入地把新 key/secret 拿回来并写进配置。

为什么必须走 GitHub Actions：
    网关签名用的是阿里云安全保镖的**白盒签名**，appSecret 不落地、不能静态提取
    （11/15 已用 dex 反汇编验证过）。唯一可行的自动路径就是让上游那套
    extract-appsecret 工作流在 GitHub 的 Linux runner 上跑模拟器 + jdb 断点，
    从内存里把 key/secret 读出来，再用「阅后即焚」链接交付。

本脚本做的事：
    1. 用 .gh_token 调 GitHub API 触发 extract-appsecret.yml
    2. 轮询 run 状态，成功后读 job 日志，正则抠出一次性取件链接
    3. 立刻取件（链接只能打开 1 次、10 分钟失效）→ 拿到 nativeAppKey / nativeAppSecret
    4. **先用新 key/secret 打一次探针验证**，确认能穿过网关鉴权，才允许落盘
       （验证失败就丢弃，绝不动配置里还能用的旧值）
    5. 写入 env.json / env.2.json（600）
    6. 可选：立刻补跑两台设备的签到任务，当天不断签

退出码（给 watch_key.py 判断用）：
     0  成功：新密钥已验证、已写入
    10  提取失败（workflow 失败 / 日志里没有取件链接）
    11  取到的密钥验证不通过（丢弃，未写入）
    12  没有 token 或无权限
    13  等待超时
    14  写入后复验失败

用法：
    python3 auto_heal.py            # 完整流程（含补签）
    python3 auto_heal.py --quiet    # 少打印（被 watch_key 调用时用）
    python3 auto_heal.py --dry-run  # 只提取 + 验证，不写配置、不补签
    python3 auto_heal.py --check    # 只检查 token / 仓库 / workflow 是否可用
    python3 auto_heal.py --no-resign
"""
import json
import os
import re
import subprocess
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

# 你 fork 的上游仓库（必须配置，否则自愈无法触发提取工作流）
#   export LYNKCO_GH_REPO=your-name/LynkCoHelper
REPO = os.environ.get("LYNKCO_GH_REPO", "").strip()
if not REPO:
    print("[错误] 未配置 LYNKCO_GH_REPO（形如 your-name/LynkCoHelper）", file=sys.stderr)
    print("       自愈依赖你 fork 的上游仓库里的 extract-appsecret 工作流，", file=sys.stderr)
    print("       详见 README「自动换密钥」一节。", file=sys.stderr)
    raise SystemExit(12)
WORKFLOW = os.environ.get("LYNKCO_GH_WORKFLOW", "extract-appsecret.yml")
API = "https://api.github.com"
TOKEN_FILE = os.path.join(HERE, ".gh_token")
UA = "lynkco-nas-autoheal"

RUN_TIMEOUT = int(os.environ.get("LYNKCO_HEAL_TIMEOUT", "900"))   # 等 workflow 的上限
POLL_INTERVAL = 10
QUIET = "--quiet" in sys.argv

# 取件内容是形如 "nativeAppKey: <数字>" 的文本，兼容中英文冒号/等号
RE_KEY = re.compile(r"nativeAppKey\s*[:：=]\s*(\d{5,15})")
RE_SECRET = re.compile(r"nativeAppSecret\s*[:：=]\s*([A-Za-z0-9]{16,64})")
RE_BURN = re.compile(r"https?://[^\s<>\"')]+/burn/[A-Za-z0-9]+")


def log(text: str) -> None:
    keep = ("[错误]", "[警告]", "[完成]", "[失败]", "[补签]")
    if not QUIET or text.startswith(keep):
        print(text, flush=True)


def token() -> str:
    value = (os.environ.get("LYNKCO_GH_TOKEN") or "").strip()
    if value:
        return value
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def api(method: str, path: str, payload: dict = None, allow_redirects: bool = True):
    """调 GitHub REST API，返回 (status, parsed_or_text)。"""
    tok = token()
    if not tok:
        raise RuntimeError("没有 GitHub token（.gh_token 为空）")
    session = requests.Session()
    session.trust_env = False  # NAS 上不需要代理
    headers = {
        "Authorization": "Bearer " + tok,
        "Accept": "application/vnd.github+json",
        "User-Agent": UA,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    resp = session.request(
        method, API + path, headers=headers, json=payload,
        timeout=60, allow_redirects=allow_redirects,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"GitHub API {method} {path} -> {resp.status_code} {resp.text[:200]}")
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text


# --------------------------------------------------------------------------- #
def check() -> int:
    """自检：token、仓库、workflow、默认分支。"""
    try:
        _, me = api("GET", "/user")
        log(f"[检查] token 属于 {me.get('login')}")
        _, repo = api("GET", f"/repos/{REPO}")
        log(f"[检查] 仓库 {repo.get('full_name')} private={repo.get('private')} "
            f"default_branch={repo.get('default_branch')}")
        _, wfs = api("GET", f"/repos/{REPO}/actions/workflows")
        names = [f"{w.get('name')} ({w.get('path')})" for w in (wfs.get("workflows") or [])]
        log(f"[检查] workflows: {names}")
        found = [w for w in (wfs.get("workflows") or []) if (w.get("path") or "").endswith(WORKFLOW)]
        if not found:
            log(f"[警告] 没找到 {WORKFLOW}，可能需要同步上游 fork")
            return 1
        log(f"[检查] 目标 workflow 状态: {found[0].get('state')}")
        return 0
    except Exception as exc:  # noqa: BLE001
        log(f"[错误] 自检失败: {exc}")
        return 12


def dispatch() -> float:
    """触发 workflow，返回触发时刻（用于筛选 run）。"""
    _, repo = api("GET", f"/repos/{REPO}")
    ref = repo.get("default_branch") or "main"
    started = time.time()
    api("POST", f"/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches", {"ref": ref})
    log(f"[触发] {WORKFLOW} @ {ref}")
    return started


def wait_run(started: float) -> dict:
    """等这次触发的 run 结束，返回 run 对象。"""
    deadline = time.time() + RUN_TIMEOUT
    run = None
    while time.time() < deadline:
        _, data = api("GET", f"/repos/{REPO}/actions/runs?event=workflow_dispatch&per_page=10")
        runs = data.get("workflow_runs") or []
        # 只认「本次触发之后创建」的 run，避免误用历史记录
        candidates = [r for r in runs if _epoch(r.get("created_at")) >= started - 120]
        candidates.sort(key=lambda r: _epoch(r.get("created_at")), reverse=True)
        if candidates:
            run = candidates[0]
            log(f"[等待] run={run['id']} status={run.get('status')} conclusion={run.get('conclusion')}")
            if run.get("status") == "completed":
                return run
        else:
            log("[等待] 还没出现新的 run…")
        time.sleep(POLL_INTERVAL)
    raise TimeoutError(f"{RUN_TIMEOUT}s 内 workflow 没有结束")


def _epoch(iso: str) -> float:
    if not iso:
        return 0
    import datetime
    try:
        return datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        return 0


def job_logs(run_id: int) -> str:
    """取该 run 的日志文本（优先用 job logs 接口，能拿到纯文本）。"""
    _, data = api("GET", f"/repos/{REPO}/actions/runs/{run_id}/jobs")
    jobs = data.get("jobs") or []
    if not jobs:
        raise RuntimeError("run 里没有 job")
    job = jobs[0]
    log(f"[日志] job={job['id']} {job.get('name')} conclusion={job.get('conclusion')}")
    _, text = api("GET", f"/repos/{REPO}/actions/jobs/{job['id']}/logs")
    if not isinstance(text, str):
        raise RuntimeError("job 日志不是文本")
    return text


def fetch_secrets(run: dict) -> tuple[str, str]:
    """从日志里找一次性链接并立刻取件，解析出 key/secret。"""
    text = job_logs(run["id"])
    urls = RE_BURN.findall(text)
    if not urls:
        tail = "\n".join(text.strip().splitlines()[-15:])
        raise RuntimeError("日志里没有取件链接，末尾日志：\n" + tail)
    url = urls[-1]
    log(f"[取件] {url}")
    session = requests.Session()
    session.trust_env = False
    resp = session.get(url, timeout=60)
    resp.raise_for_status()
    try:
        content = (resp.json() or {}).get("content", "")
    except ValueError:
        content = resp.text
    key = (RE_KEY.search(content) or [None, ""])[1]
    secret = (RE_SECRET.search(content) or [None, ""])[1]
    if not key or not secret:
        raise RuntimeError(f"取件内容格式不认识: {content[:200]}")
    return key, secret


def probe_with(key: str, secret: str) -> dict:
    """用候选密钥打一次探针，确认它真的能穿过网关。"""
    os.environ["LYNKCO_NATIVE_APP_KEY"] = key
    os.environ["LYNKCO_NATIVE_APP_SECRET"] = secret
    import watch_key  # 延迟导入：它读 env 覆盖

    return watch_key.probe_once()


def apply_to_env(key: str, secret: str) -> list:
    written = []
    for name in ("env.json", "env.2.json"):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
        secrets = cfg.setdefault("secrets", {})
        secrets["nativeAppKey"] = key
        secrets["nativeAppSecret"] = secret
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)
        written.append(name)
        log(f"[写入] {name} → key={key[:3]}***{key[-2:]}")
    return written


def _tail(path: str, n: int = 10) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "\n".join(fh.readlines()[-n:]).strip()
    except OSError:
        return ""


def resign() -> None:
    """换好 key 后立刻补跑两台设备的签到。

    只补签到、不补分享（LYNKCO_DO_SHARE=0）：分享本来就加不上分，还会额外
    触发风控；这里唯一目的是别断签。12:30 的兜底任务照常会再试一次分享。

    注意 run_sign.sh 把输出重定向到 logs/sign_YYYYMMDD.log，所以结果要从日志尾部读。
    """
    env = {**os.environ, "LYNKCO_DO_SHARE": "0"}
    today = time.strftime("%Y%m%d")
    plans = (([], "", "主账号"), (["--account", "2"], "_2", "账号2"))
    for args, suffix, label in plans:
        log(f"[补签] {label} …")
        logfile = os.path.join(HERE, "logs", f"sign_{today}{suffix}.log")
        try:
            subprocess.run(["./run_sign.sh", *args], cwd=HERE,
                           capture_output=True, text=True, timeout=900, env=env)
        except Exception as exc:  # noqa: BLE001
            log(f"[警告] {label} 补签异常: {exc}")
            continue
        tail = _tail(logfile)
        # 报告正文有几十行（积分/任务/连续天数），关键字要整段找，不能只看末尾
        full = _tail(logfile, 150)
        ok = any(k in full for k in ("签到成功", "今日已签到", "已签到", "rewardEnergyNumber"))
        short = "\n".join(tail.splitlines()[-8:])
        log(f"[补签] {label} {'成功' if ok else '结果待确认'}，日志尾部：\n{short}")


# --------------------------------------------------------------------------- #
def main() -> int:
    dry = "--dry-run" in sys.argv
    if "--check" in sys.argv:
        return check()

    log(f"=== 自动换密钥 {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    if not token():
        log("[错误] 缺少 .gh_token")
        return 12

    try:
        started = dispatch()
        run = wait_run(started)
        if run.get("conclusion") != "success":
            log(f"[错误] workflow 结论 {run.get('conclusion')}，看日志: "
                f"https://github.com/{REPO}/actions/runs/{run['id']}")
            return 10
        key, secret = fetch_secrets(run)
        log(f"[取件] nativeAppKey={key[:3]}***{key[-2:]} secret={secret[:5]}***{secret[-3:]}")
    except TimeoutError as exc:
        log(f"[错误] {exc}")
        return 13
    except Exception as exc:  # noqa: BLE001
        log(f"[错误] 提取失败: {exc}")
        return 10

    probe = probe_with(key, secret)
    log(f"[验证] 候选密钥探针 → {probe['state']} HTTP {probe['status']} {probe['body'][:100]}")
    if probe["state"] != "alive":
        log("[失败] 候选密钥验证不通过，丢弃（配置未改动）")
        return 11

    if dry:
        log("[完成] --dry-run：验证通过，未写入")
        return 0

    written = apply_to_env(key, secret)
    if not written:
        log("[错误] 没找到 env.json")
        return 14

    after = probe_with(key, secret)
    if after["state"] != "alive":
        log(f"[错误] 写入后复验失败: {after['state']}")
        return 14

    if "--no-resign" not in sys.argv:
        resign()

    log("[完成] 新密钥已写入并验证通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
