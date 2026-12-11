# 领克 App 自动签到

给 Linux 小机器（NAS、树莓派、软路由）用的领克 App 签到脚本。每天定时签一次，
把积分变化和结果推到手机上。

个人自用，和领克官方没有关系。频率别调高，账号风险自己承担。

## 功能

- 每天 00:01 签到，多账号各错开 2 分钟
- 12:30 补跑一次，只补签到不补分享
- 签到前后对比 `myEnergy.point`，日志里直接写积分涨没涨
- 支持 Bark、飞书、钉钉、企业微信推送
- 每 3 小时探一次网关密钥，官方换 key 时提前报警

## 安装

需要 Linux + systemd、Python 3.9 以上，能访问 `app-api-gw-toc.lynkco.com`。

```bash
git clone https://github.com/<your-name>/lynkco-autosign.git
cd lynkco-autosign
pip3 install -r requirements.txt
```

只有 requests 一个依赖，不装也行，`start.sh` 会自己补。

## 配置

### 1. 建配置文件

```bash
cp env.example.json env.json
chmod 600 env.json
```

`env.json` 里只有 `user` 段 3 项要自己填：`token`、`refreshToken`、`deviceId`。
`secrets` 段（网关密钥）模板里已经填好了，一般不用动。

### 2. 取 token

领克服务端只保留一条会话，后登录的会把先登录的顶掉，报 `user-crowded-out`。
选哪种方式，看你介不介意手机被踢。

#### 方式一：抓手机包（推荐）

复用手机会话，抓下来的 token 就是手机上正在用的那个。日常脚本只是续期这条会话，
过期时间往后顺延，token 本身不变，手机和脚本可以同时用。

```bash
pip3 install mitmproxy
mitmdump -s capture_token.py --listen-host 0.0.0.0 --listen-port 8080
```

1. 手机连的 WiFi 里把代理设成「电脑 IP : 8080」
2. 手机浏览器打开 `http://mitm.it`，装对应系统的证书，iOS 还要去
   设置 → 通用 → 关于本机 → 证书信任设置里打开信任
3. 打开领克 App，杀进程再重开一次（冷启动会走续期接口）。抓包脚本只保存
   带 `refreshToken` 的响应，车况、数字钥匙那些不落盘
4. 回来执行，凭据自动写进 `env.json`：

```bash
python3 apply_capture.py
```

抓到的原始文件在 `lynk_capture/`，含 token，用完记得删。抓完把手机代理和证书撤掉。

#### 方式二：网页登录（会把你手机踢下线）

```bash
python3 lynk_login_web.py
```

页面上填手机号、拖滑块、收短信，登录成功后 token 自动写入 `env.json`。
问题在于这是全新登录，手机上的 App 会被挤掉，你得在手机上重新登一次。
实在抓不了包再用这个。

`refreshToken` 有效期大约 30 天，连续一个月没跑过就得重新取一次。

### 3. 网关密钥（已填好，坏了才需要看）

`nativeAppKey` / `nativeAppSecret` 是 App 客户端内置的通用网关密钥，所有人一样，
不是你的个人凭据。`env.example.json` 里填的是 2026-12-12 实测可用的值：

```
nativeAppKey     203760416
nativeAppSecret  e1msl9aqd101gfcjpo873hrs5jg752og
```

`cp env.example.json env.json` 之后就能直接用，不用改。

官方每次发版都可能换这对值，旧 key 的接口授权会被收回，表现为签到返回
`403 Unauthorized Consumer`（不是 token 问题）。真要换了，按这个顺序找新的：

1. `python3 watch_key.py --status` 先确认状态：
   `400 Invalid Signature` 是 secret 变了，`403` 是 key 被撤权，`401` 是 key 根本不存在
2. 看 [shovelshit/LynkCoHelper](https://github.com/shovelshit/LynkCoHelper) 的 README，
   那边通常更快更新
3. 自己从 APK 提：`appSecret` 外面套了阿里云安全保镖的白盒签名，静态搜不到，
   得在模拟器里运行时读内存，上游仓库的 `.github/workflows/extract-appsecret.yml`
   就是干这个的，可以直接复用它跑一次
4. 把 `python3 watch_key.py` 挂上定时，它能提前发现换 key（原理见下方「密钥哨兵」）

这对值公开不会丢账号，但被大量滥用会加快官方轮换的频率，自己用就好。

## 启动

```bash
./start.sh
```

依次做四件事：查依赖、检查 `env.json` 五项是否填全、真跑一次签到、装定时任务并启用。
哪一步不过就停下来告诉你原因，不会带着坏配置往下装。

```
./start.sh --check      只检查配置
./start.sh --once       检查 + 跑一次，不装定时任务
./start.sh --install    只装定时任务（不加 sudo 会提示你加）
```

装完确认下次执行时间：

```bash
systemctl list-timers 'lynkco-*'
```

## 其他配置

必填之外的部分按需改：

| 段 | 字段 | 说明 |
|---|---|---|
| `device` | `model` / `osVersion` / `appVersion` | 填真机机型更稳，不填用内置默认值 |
| `notify` | `barkKey` / `feiShuWebhook` / `dingTalkWebhook` / `weComWebhook` | 填一个就够，都不填则静默 |
| `share` | `enabled` | 是否每日分享，默认 `false` |
| `ai` | `provider` / `model` / `apiKey` | 分享文案用的，不分享不用管 |

分享默认关着。分享接口返回成功不代表加分，要看 `myEnergy.point` 有没有变；
长期不加分就一直关着，每天白撞容易招风控。

多账号：复制成 `env.2.json`、`env.3.json`，各填自己的一套 token 和真机 `deviceId`，
然后重跑 `sudo ./start.sh --install`。脚本按 `env*.json` 生成对应定时器。

## 定时任务

| 时间 | 内容 | unit |
|---|---|---|
| 00:01 + 2i | 签到（含分享，若开启） | `lynkco-sign[-N].timer` |
| 12:30 + 2i | 补跑签到 | `lynkco-sign-noon[-N].timer` |
| 20:00 + 2i | 自检今天跑没跑 | `lynkco-health[-N].timer` |
| 01/04/07/10/13/16/19/22:20 | 密钥哨兵 | `lynkco-keywatch.timer` |

`i` 是账号序号，主账号为 0。都是 `Persistent=true`，关机错过会在开机后补跑。

系统升级后 unit 丢了，重跑 `sudo ./start.sh --install`，可以重复执行。

## 常用命令

```bash
./run_sign.sh                              # 手动跑主账号，会推送
./run_sign.sh --account 2                  # 第 2 个账号
python3 check_session.py                   # token 还剩多少天
python3 check_health.py                    # 今天跑没跑，正常时不输出
python3 watch_key.py --status              # 网关密钥还能不能用
tail -n 50 logs/sign_$(date +%Y%m%d).log   # 今天的日志
systemctl list-timers 'lynkco-*'           # 下次什么时候跑
journalctl -u lynkco-sign -n 30 --no-pager # 调度日志
```

## 常见问题

**签到 403 `Unauthorized Consumer`**
官方换网关 AppKey 了。`python3 watch_key.py --status` 确认一下，然后换新的
`nativeAppKey` / `nativeAppSecret`。

**401 `Invalid Key`**
`nativeAppKey` 写错，或者这把 key 已经从网关删了。对一下配置文件。

**日志提示 `user-crowded-out`**
会话被别的登录顶了。手机重新登录过、换过设备、卸载重装都会这样，重新取一次 token。

**token 失效**
`refreshToken` 过期或会话换了，重新走上面「取 token」的流程。
注意用网页登录会再踢一次手机。

**接口成功但积分没涨**
分享被风控，或者这个账号本来就不加分。把 `share.enabled` 设成 `false`。

**分享报 `share.need.validate.check`**
要求人机验证。在手机 App 里手动分享一次、过掉滑块，服务端会按账号放行，
之后脚本就能拿到 `shareCode`。别在一分钟内反复试，容易被风控。

## 密钥哨兵

往一个不存在的接口发空 POST。网关先鉴权再路由，所以返回码能区分四种情况：

| 返回 | 含义 |
|---|---|
| `404` | key 和 secret 都对，正常 |
| `400 Invalid Signature` | key 在网关注册，secret 对不上（多半官方换了 secret） |
| `401 Invalid Key` | 网关不认识这把 key |
| `403 Unauthorized Consumer` | key 和 secret 都对，但接口授权被收回（官方换 key 了） |

只在状态变化时推送，判定失效前隔 15 秒再测一次。另外会查官方
`app/newest/info` 的版本号，发版不等于换 key，但通常是最早能看到的信号。

想让它自动换 key，需要 fork 上游仓库跑 GitHub Actions 提取运行时密钥
（`appSecret` 有白盒签名，静态提不出来）。不配也能用，哨兵只负责报警：

```bash
export LYNKCO_GH_REPO=your-name/LynkCoHelper
echo '<classic PAT，要 repo 和 workflow 权限>' > .gh_token && chmod 600 .gh_token
python3 auto_heal.py --check
```

## 安全

`env.json` 和 `.gh_token` 都在 `.gitignore` 里，别提交。提交前跑一下：

```bash
git status --porcelain | grep -E 'env\.[0-9]*\.json|\.gh_token' && echo "有凭据" || echo ok
```

`lynk_capture/` 里是抓包原文，也含 token，别一起传上去。

想确认脚本只连了该连的域名，`python3 verify_network.py` 会跑一遍任务，
把每个出站域名列出来。只打印，不拦截。

`env.json` 等于账号完整会话，泄露了对方能查车辆信息。真丢了就去
App 的登录设备管理里把不认识的设备踢掉。

## 来源

接口签名、登录、签到、分享这些核心逻辑来自
[shovelshit/LynkCoHelper](https://github.com/shovelshit/LynkCoHelper)，MIT 协议。
这边加了多账号、systemd 调度、密钥哨兵、积分核对和自检。

MIT 协议发布，见 [LICENSE](LICENSE)。「领克 / Lynk & Co」是吉利集团商标，本项目非官方。
