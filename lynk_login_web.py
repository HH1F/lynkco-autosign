# -*- coding: utf-8 -*-
"""
领克 App 一体化登录（全网页版）

流程全在浏览器里完成：
    1. 打开页面 -> 填手机号 -> 拖极验滑块
    2. 页面自动发送短信 -> 输入短信验证码
    3. 登录成功，refreshToken / deviceId 自动写入 env.json

⚠️ 这是一次全新登录。领克服务端是单会话策略，登录成功会把手机上的 App 顶下线
   （错误码 user-crowded-out），之后还得在手机上重新登录一次。
   如果不想影响手机，用抓包的方式取凭据（见 README「取 token 的两种方式」）：
       mitmdump -s capture_token.py  ->  python3 apply_capture.py

用法：
    python lynk_login_web.py 13800138000
    # 或者不带参数启动，在页面里填手机号
"""
import http.server
import json
import socket
import sys
import threading
import time
import uuid
import webbrowser

from lynkco_login import (
    get_security_config,
    login_with_geetest_and_sms,
    send_login_sms,
    validate_geetest,
    _parse_geetest_result_json,
)

PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>领克 App 登录</title>
<style>
  * { box-sizing: border-box; }
  body { background:#0f172a; color:#e2e8f0; margin:0; padding:40px 20px;
         font-family: system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
         display:flex; flex-direction:column; align-items:center; }
  .card { width:100%; max-width:520px; background:#1e293b; border:1px solid #334155;
          border-radius:14px; padding:28px; }
  h2 { margin:0 0 6px; font-size:20px; }
  .sub { color:#94a3b8; font-size:13px; margin-bottom:22px; }
  .step { display:none; }
  .step.active { display:block; }
  label { display:block; font-size:13px; color:#94a3b8; margin-bottom:8px; }
  input { width:100%; padding:12px 14px; font-size:15px; border-radius:8px;
          border:1px solid #475569; background:#0f172a; color:#e2e8f0; }
  input:focus { outline:none; border-color:#3b82f6; }
  button { width:100%; margin-top:14px; padding:12px; border:none; border-radius:8px;
           background:#3b82f6; color:#fff; font-size:15px; cursor:pointer; }
  button:hover { background:#2563eb; }
  button:disabled { background:#334155; cursor:not-allowed; }
  #captcha-box { margin:6px 0; min-height:50px; }
  .status { margin-top:16px; font-size:14px; color:#94a3b8; line-height:1.6; }
  .status.ok { color:#4ade80; }
  .status.err { color:#f87171; }
  .row { display:flex; gap:8px; }
  .row input { flex:1; }
  .row button { width:auto; margin-top:0; padding:0 18px; white-space:nowrap; }
  pre { background:#0f172a; border:1px solid #334155; border-radius:8px; padding:14px;
        font-size:12px; overflow:auto; color:#4ade80; }
</style>
</head>
<body>
<div class="card">
  <h2>领克 App 登录</h2>
  <div class="sub">一次登录，之后脚本自动续期，约 30 天无需重来</div>

  <div class="step active" id="step-phone">
    <label>账号手机号</label>
    <input id="phone" type="tel" maxlength="11" placeholder="11 位手机号" value="{phone}" />
    <button onclick="startCaptcha()">下一步</button>
    <div class="status" id="phone-status"></div>
  </div>

  <div class="step" id="step-captcha">
    <label>人机验证</label>
    <div id="captcha-box"></div>
    <div class="status" id="captcha-status">正在加载滑块…</div>
  </div>

  <div class="step" id="step-code">
    <label>短信验证码</label>
    <div class="row">
      <input id="code" type="tel" maxlength="8" placeholder="输入收到的验证码" />
      <button id="verify-btn" onclick="submitCode()">登录</button>
    </div>
    <div class="status" id="code-status"></div>
  </div>

  <div class="step" id="step-done">
    <div class="status ok">登录成功 ✓</div>
    <pre id="done-info"></pre>
    <div class="status">可以关闭本页面了，之后双击 <b>2-签到.bat</b> 即可。</div>
  </div>
</div>

<script>
var captchaId = "{captcha_id}";
var apiHost = "{api_host}";
var scene = "mobileLoginSendsms";
var phone = "{phone}";

function show(id) {
  var all = document.querySelectorAll(".step");
  for (var i = 0; i < all.length; i++) { all[i].classList.remove("active"); }
  document.getElementById(id).classList.add("active");
}
function setStatus(id, text, cls) {
  var el = document.getElementById(id);
  el.textContent = text;
  el.className = "status" + (cls ? " " + cls : "");
}

function startCaptcha() {
  var p = document.getElementById("phone").value.trim();
  if (!/^[0-9]{11}$/.test(p)) {
    setStatus("phone-status", "请输入 11 位手机号", "err");
    return;
  }
  phone = p;
  show("step-captcha");
  loadGeetest();
}

function loadGeetest() {
  var s = document.createElement("script");
  s.src = "https://" + apiHost + "/www/gt4.js";
  s.onload = function () {
    if (typeof initGeetest !== "function") {
      setStatus("captcha-status", "极验 SDK 异常，请刷新页面", "err");
      return;
    }
    initGeetest({ captchaId: captchaId, apiServers: [apiHost], protocol: "https://" },
      function (captchaObj) {
        captchaObj.onSuccess(function () {
          var r = captchaObj.getValidate();
          postJSON("/submit", {
            lotNumber: r.lot_number,
            captchaOutput: r.captcha_output,
            passToken: r.pass_token,
            genTime: r.gen_time,
            scene: scene,
            phone: phone,
          }).then(function () {
            setStatus("captcha-status", "验证通过，正在发送短信…", "ok");
          });
        });
        captchaObj.onError(function () {
          setStatus("captcha-status", "滑块加载失败，请刷新页面重试", "err");
        });
        captchaObj.appendTo("#captcha-box");
        captchaObj.showBox();
      });
  };
  s.onerror = function () {
    setStatus("captcha-status", "无法加载极验脚本，请检查网络", "err");
  };
  document.head.appendChild(s);
}

function postJSON(url, data) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  }).then(function (r) { return r.json(); });
}

function submitCode() {
  var c = document.getElementById("code").value.trim();
  if (!c) { setStatus("code-status", "请输入验证码", "err"); return; }
  var btn = document.getElementById("verify-btn");
  btn.disabled = true;
  setStatus("code-status", "登录中…");
  postJSON("/verify", { code: c }).then(function (res) {
    if (res.ok) {
      show("step-done");
      document.getElementById("done-info").textContent =
        "deviceId: " + res.deviceId + "\\nrefreshToken: " + res.refreshToken;
    } else {
      btn.disabled = false;
      setStatus("code-status", res.error || "登录失败", "err");
    }
  });
}

setInterval(function () {
  fetch("/status").then(function (r) { return r.json(); }).then(function (st) {
    if (st.phase === "need_code") {
      show("step-code");
      setStatus("code-status", "短信已发送至 " + st.mobile, "ok");
    } else if (st.phase === "error") {
      setStatus("captcha-status", st.error || "出错了", "err");
    }
  }).catch(function () {});
}, 1200);
</script>
</body>
</html>
"""


class State:
    def __init__(self):
        self.phase = "captcha"      # captcha | need_code | done | error
        self.error = None
        self.mobile = ""
        self.device_id = uuid.uuid4().hex[:16]
        self.certify_id = None
        self.page = ""


def _do_validate_and_sms(state, gt):
    try:
        v = validate_geetest(state.device_id, gt["lotNumber"], gt["captchaOutput"],
                             gt["passToken"], gt["genTime"], gt["scene"])
        cid = (v.get("data") or {}).get("certifyId")
        if not cid:
            state.phase, state.error = "error", f"极验校验未返回 certifyId: {v}"
            return
        state.certify_id = cid
        r = send_login_sms(state.device_id, state.mobile, cid)
        if r.get("code") != "success":
            state.phase, state.error = "error", f"短信发送失败: {r.get('message') or r}"
            return
        state.phase = "need_code"
    except Exception as e:
        state.phase, state.error = "error", f"校验/发送短信失败: {e}"


def _build_server(port, state, host="127.0.0.1"):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n).decode("utf-8") or "{}")

        def do_GET(self):
            if self.path == "/status":
                m = state.mobile
                masked = (m[:3] + "****" + m[-4:]) if len(m) == 11 else m
                self._json({"phase": state.phase, "error": state.error, "mobile": masked})
                return
            body = state.page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path == "/submit":
                try:
                    data = self._read()
                    state.mobile = str(data.get("phone") or "").strip()
                    if not (state.mobile.isdigit() and len(state.mobile) == 11):
                        state.phase, state.error = "error", "手机号无效"
                        self._json({"ok": False, "error": "手机号无效"})
                        return
                    gt = _parse_geetest_result_json(json.dumps(data, ensure_ascii=False))
                    threading.Thread(target=_do_validate_and_sms,
                                     args=(state, gt), daemon=True).start()
                    self._json({"ok": True})
                except Exception as e:
                    state.phase, state.error = "error", f"滑块结果解析失败: {e}"
                    self._json({"ok": False, "error": str(e)}, 400)
                return
            if self.path == "/verify":
                try:
                    data = self._read()
                    code = str(data.get("code") or "").strip()
                    if not code:
                        self._json({"ok": False, "error": "验证码为空"})
                        return
                    result = login_with_geetest_and_sms(
                        state.mobile, code, device_id=state.device_id)
                    state.phase = "done"
                    rt = str(result.get("refreshToken") or "")
                    self._json({"ok": True, "deviceId": result.get("deviceId"),
                                "refreshToken": (rt[:20] + "…") if rt else ""})
                except Exception as e:
                    self._json({"ok": False, "error": str(e)}, 200)
                return
            self._json({"ok": False, "error": "unknown"}, 404)

    return http.server.ThreadingHTTPServer((host, port), Handler)


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main():
    import argparse
    ap = argparse.ArgumentParser(description="领克 App 网页版登录")
    ap.add_argument("phone", nargs="?", default="", help="手机号，可不填（页面里填）")
    ap.add_argument("--lan", action="store_true", help="监听 0.0.0.0，供局域网内其他设备访问")
    ap.add_argument("--port", type=int, default=0, help="固定端口，默认随机")
    ns = ap.parse_args()

    phone = ns.phone.strip()
    if phone and not (phone.isdigit() and len(phone) == 11):
        print(f"[错误] 手机号格式不对: {phone}")
        sys.exit(1)

    print("=" * 62)
    print("注意：这是一次全新登录。领克服务端只保留一条会话，")
    print("      登录成功后你手机上的 App 会被挤下线，需要重新登录。")
    print("      不想踢手机，就别用这个脚本，改成从手机抓包拿 token：")
    print("        mitmdump -s capture_token.py   →   python3 apply_capture.py")
    print("=" * 62)
    print()

    host = "0.0.0.0" if ns.lan else "127.0.0.1"
    port_arg = ns.port

    state = State()
    state.mobile = phone

    print("[1/3] 获取极验配置 …")
    cfg = get_security_config(state.device_id)
    data = cfg.get("data") or {}
    captcha_id = data.get("captchaId")
    if not captcha_id:
        print(f"[错误] 没拿到 captchaId: {cfg}")
        sys.exit(1)
    api_server = data.get("apiServer") or "https://captcha4.geely.com"

    state.page = (PAGE
                  .replace("{captcha_id}", captcha_id)
                  .replace("{api_host}", api_server.split("://", 1)[-1].rstrip("/"))
                  .replace("{phone}", phone))

    port = port_arg or _free_port()
    httpd = _build_server(port, state, host)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if host == "0.0.0.0":
        url = f"http://{_lan_ip()}:{port}/"
        print("[2/3] 请在浏览器打开下面的地址（局域网内任意设备都可以）")
        print(f"      {url}")
    else:
        url = f"http://127.0.0.1:{port}/"
        print("[2/3] 浏览器已打开，请在页面上完成滑块 + 短信验证码")
        print(f"      若没自动打开，手动访问: {url}")
        try:
            webbrowser.open(url)
        except Exception:
            pass

    print("[3/3] 等待登录完成（最多 30 分钟）…")
    deadline = time.time() + 1800
    while time.time() < deadline:
        if state.phase == "done":
            print("\n=== 登录成功，凭据已写入 env.json ===")
            print("下一步: 双击 2-签到.bat 或运行 python lynkco_daily_tasks.py")
            time.sleep(3)
            return
        if state.phase == "error":
            print(f"\n[错误] {state.error}")
            print("请重新运行本脚本")
            time.sleep(2)
            sys.exit(1)
        time.sleep(1)
    print("\n[错误] 等待超时，请重新运行")
    sys.exit(1)


if __name__ == "__main__":
    main()
