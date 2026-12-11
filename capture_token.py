# -*- coding: utf-8 -*-
"""
mitmproxy 插件：只关注领克/吉利域名，把含凭据字段的响应落盘。

只保存响应体里带 refreshToken 的请求（登录 / 续期），车况、数字钥匙等一概不落盘。
每条记录包含：
- 完整请求 URL（refresh 接口的 deviceId 在查询参数里，不能截断）
- gl_dev_id 请求头（App 用作设备指纹）
- 请求头里 token 的前 24 位（用于核对会话，不落全文）

启动：mitmdump -s capture_token.py --listen-host 0.0.0.0 --listen-port 8080
"""
import json
import os
import time
from urllib.parse import parse_qs, urlparse

from mitmproxy import http

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lynk_capture")
os.makedirs(OUT, exist_ok=True)

HOSTS = ("lynkco.com", "geely.com")
# 只保存含 refreshToken 的响应（登录/续期接口），其余车况、数字钥匙等一概不落盘
SENSITIVE = ("refreshToken",)
# 值得记录但不需要落盘的请求头（用于核对设备指纹）
HEADER_KEYS = ("gl_dev_id", "gl_dev_model", "gl_os_version", "gl_app_version", "user-agent")


def _hit(flow: http.HTTPFlow) -> bool:
    host = (flow.request.pretty_host or "").lower()
    return any(h in host for h in HOSTS)


def _save(prefix: str, text: str) -> str:
    name = f"{prefix}_{time.strftime('%H%M%S')}.txt"
    path = os.path.join(OUT, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _extract_device_id(url: str, headers: dict, req_body: str) -> str:
    """deviceId 可能在查询参数、请求体或 gl_dev_id 头里，依次找。"""
    qs = parse_qs(urlparse(url).query)
    for key in ("deviceId", "device_id"):
        if qs.get(key):
            return qs[key][0]
    for key in ("gl_dev_id", "deviceId"):
        if headers.get(key):
            return headers[key]
    try:
        body = json.loads(req_body) if req_body.strip().startswith("{") else {}
        if isinstance(body, dict) and body.get("deviceId"):
            return str(body["deviceId"])
    except (ValueError, TypeError):
        pass
    return ""


_SEEN_DEV = set()


def request(flow: http.HTTPFlow) -> None:
    """只要请求带 gl_dev_id 就打印一次（去重），用于取回真实设备指纹。"""
    if not _hit(flow):
        return
    headers = {k.lower(): v for k, v in flow.request.headers.items()}
    dev = headers.get("gl_dev_id") or ""
    if not dev or dev in _SEEN_DEV:
        return
    _SEEN_DEV.add(dev)
    peer = flow.client_conn.peername
    src = peer[0] if peer else "?"
    model = headers.get("gl_dev_model", "?")
    osv = headers.get("gl_os_version", "?")
    appv = headers.get("gl_app_version", "?")
    ua = headers.get("user-agent", "")
    print(
        f"  >>> [设备指纹] 来源={src} gl_dev_id={dev} model={model} "
        f"os={osv} app={appv}",
        flush=True,
    )
    _save(
        "device",
        f"# 来源 IP = {src}\n# url = {flow.request.pretty_url}\n"
        f"gl_dev_id = {dev}\ngl_dev_model = {model}\ngl_os_version = {osv}\n"
        f"gl_app_version = {appv}\nuser-agent = {ua}\n",
    )


def response(flow: http.HTTPFlow) -> None:
    if not _hit(flow):
        return
    req, resp = flow.request, flow.response
    path_only = req.path.split("?")[0]
    tag = f"{req.method} {req.pretty_host}{path_only}"
    print(f"[{resp.status_code}] {tag}", flush=True)

    body = resp.get_text(strict=False) or ""
    req_body = req.get_text(strict=False) or ""

    if not any(k in body for k in SENSITIVE):
        return

    headers = {k.lower(): v for k, v in req.headers.items()}
    hdr_dump = "\n".join(f"{k}: {headers[k]}" for k in HEADER_KEYS if headers.get(k))
    token = headers.get("token") or headers.get("authorization") or ""
    device_id = _extract_device_id(req.pretty_url, headers, req_body)

    blob = (
        f"# {tag}\n"
        f"# status={resp.status_code}\n"
        f"# url={req.pretty_url}\n"
        f"# deviceId={device_id}\n"
        f"# token_header={token[:24]}\n"
        f"# headers:\n{hdr_dump}\n\n"
        f"---- REQUEST ----\n{req_body}\n\n"
        f"---- RESPONSE ----\n{body}\n"
    )
    saved = _save("capture", blob)
    print(f"  >>> 含凭据字段 deviceId={device_id or '?'} 已保存 {os.path.basename(saved)}", flush=True)
