# -*- coding: utf-8 -*-
"""
从抓包结果里提取凭据，生成 / 更新账号配置文件。

用法：
    python apply_capture.py                          # 更新主账号 env.json
    python apply_capture.py --account 2              # 生成 env.2.json
    python apply_capture.py --account 2 --bark KEY   # 同时写入该账号的 Bark Key

说明：
- 以 env.json 为模板复制 secrets 等公共配置，只替换 user 段和 notify.barkKey，
  所以新增账号时不用手抄签名密钥。
- deviceId 来自抓包记录的 `# deviceId=` 行（refresh 接口把它放在 URL 查询参数里）。
"""
import argparse
import glob
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
CAP_DIR = os.path.join(BASE, "lynk_capture")
# env.json 默认和本脚本同目录；若放在 lynk-auto-sign/ 子目录里也能找到
ENV_DIR = BASE
if not os.path.exists(os.path.join(ENV_DIR, "env.json")) and \
        os.path.isdir(os.path.join(BASE, "lynk-auto-sign")):
    ENV_DIR = os.path.join(BASE, "lynk-auto-sign")
TEMPLATE = os.path.join(ENV_DIR, "env.json")


def latest_capture():
    files = sorted(glob.glob(os.path.join(CAP_DIR, "capture_*.txt")), key=os.path.getmtime)
    return files[-1] if files else None


def split_sections(text):
    m = re.search(r"---- RESPONSE ----\s*(.*)", text, re.S)
    resp = m.group(1) if m else ""
    m2 = re.search(r"---- REQUEST ----\s*(.*?)---- RESPONSE ----", text, re.S)
    req = m2.group(1) if m2 else ""
    return req.strip(), resp.strip()


def find_json(blob):
    blob = (blob or "").strip()
    if not blob:
        return None
    try:
        return json.loads(blob)
    except Exception:
        pass
    start = blob.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(blob)):
            c = blob[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(blob[start:i + 1])
                    except Exception:
                        break
        start = blob.find("{", start + 1)
    return None


def dig_token(obj):
    if not isinstance(obj, dict):
        return None
    data = obj.get("data") or {}
    if isinstance(data, dict):
        dto = data.get("centerTokenDto") or {}
        if dto.get("token"):
            return dto
    return None


def target_path(account):
    name = (account or "").strip()
    if not name or name == "1":
        return TEMPLATE
    return os.path.join(ENV_DIR, f"env.{name}.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="", help="账号编号，留空为主账号")
    ap.add_argument("--bark", default="", help="该账号的 Bark Key（可只填 key 部分）")
    ap.add_argument("--file", default="", help="指定抓包文件，默认取最新一个")
    args = ap.parse_args()

    path = args.file or latest_capture()
    if not path or not os.path.exists(path):
        print("[!] lynk_capture/ 里还没有抓到东西")
        return 1

    print(f"读取: {os.path.basename(path)}")
    text = open(path, encoding="utf-8", errors="replace").read()
    req_raw, resp_raw = split_sections(text)

    # deviceId 优先取脚本记录的注释行，其次退回请求体
    device_id = ""
    m = re.search(r"^#\s*deviceId=(\S+)", text, re.M)
    if m and m.group(1) not in ("", "?"):
        device_id = m.group(1)
    if not device_id:
        req = find_json(req_raw)
        if isinstance(req, dict):
            device_id = str(req.get("deviceId") or "")
    if not device_id:
        m = re.search(r'"deviceId"\s*:\s*"([0-9a-zA-Z_-]+)"', text)
        device_id = m.group(1) if m else ""

    dto = dig_token(find_json(resp_raw))
    if not dto:
        print("[!] 响应里没找到 centerTokenDto.token，内容如下：")
        print(resp_raw[:600])
        return 1

    token = dto.get("token")
    refresh = dto.get("refreshToken")
    expire = dto.get("expireAt")
    refresh_expire = dto.get("refreshExpireAt")

    out_path = target_path(args.account)
    if os.path.exists(out_path):
        cfg = json.load(open(out_path, encoding="utf-8"))
        origin = "沿用现有文件"
    else:
        if not os.path.exists(TEMPLATE):
            print(f"[!] 模板 {os.path.basename(TEMPLATE)} 不存在，无法生成新账号配置")
            return 1
        cfg = json.load(open(TEMPLATE, encoding="utf-8"))
        cfg["user"] = {k: "" for k in (cfg.get("user") or {})}
        origin = f"以 {os.path.basename(TEMPLATE)} 为模板新建"

    user = cfg.setdefault("user", {})
    user["deviceId"] = device_id or user.get("deviceId", "")
    user["token"] = token
    user["refreshToken"] = refresh
    user["tokenExpireAt"] = expire
    user["refreshExpireAt"] = refresh_expire

    bark = (args.bark or "").strip()
    if bark:
        if "api.day.app/" in bark:
            bark = bark.rstrip("/").rsplit("/", 1)[-1]
        cfg.setdefault("notify", {})["barkKey"] = bark

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass

    print("\n=== 提取结果 ===")
    print(f"目标文件        {os.path.basename(out_path)}（{origin}）")
    print(f"deviceId        {device_id or '(没抓到，沿用原值)'}")
    print(f"token           {token[:8]}…（{len(token)} 字符）")
    print(f"refreshToken    {str(refresh)[:8]}…（{len(str(refresh))} 字符）")
    print(f"token 过期      {expire}")
    print(f"refresh 过期    {refresh_expire}")
    print(f"barkKey         {cfg.get('notify', {}).get('barkKey') or '(未配置)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
