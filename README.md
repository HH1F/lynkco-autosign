# 领克 App 自动签到

在 Linux（NAS / 树莓派 / 小主机）上每天自动完成领克 App 的**签到**，
带积分对比和推送通知，并能在官方更换网关密钥时**提前告警**。

> 个人自用工具，与领克官方无关联。请勿提高频率或用于批量账号。

## 它做什么

- **每天 00:01 自动签到**，多账号各错开 2 分钟
- **12:30 兜底重试**，只补签到、不重复分享
- **积分对比**：报「+5 到账」还是「没变」，看 `myEnergy.point` 而不是接口返回值
- **推送**：Bark / 飞书 / 钉钉 / 企业微信，成功失败都推
- **密钥哨兵**：每 3 小时探一次网关是否还认你的 AppKey，失效前就报警
- **分享任务（可选）**：默认关闭，见[配置项](#配置项)

## 三步启动

### 1. 下载并装依赖

```bash
git clone https://github.com/<your-name>/lynkco-autosign.git
cd lynkco-autosign
pip3 install -r requirements.txt     # 也可以跳过，start.sh 会自动装
```

要求：Linux + systemd、Python 3.9+、能访问 `app-api-gw-toc.lynkco.com`。

### 2. 配置 token → 只有一个文件：`env.json`

```bash
cp env.example.json env.json
chmod 600 env.json
```

用编辑器打开 `env.json`，填这 **5 个空**：

| 位置 | 填什么 |
|---|---|
| `user.token` | 登录 token |
| `user.refreshToken` | 续期 token |
| `user.deviceId` | 设备 ID |
| `secrets.nativeAppKey` | 网关 AppKey |
| `secrets.nativeAppSecret` | 网关 AppSecret |

**前三项不用抓包**，跑一个本地网页登录就能自动写进 `env.json`：

```bash
python3 lynk_login_web.py     # 手机号 → 拖滑块 → 收短信 → 自动写入
```

后两项是 App 客户端的**通用**网关密钥（不是你的个人凭据），从
[shovelshit/LynkCoHelper](https://github.com/shovelshit/LynkCoHelper) 的 README 里取当前值，
或按那里的说明从 APK 运行时提取。key 会随 App 发版轮换，轮换后表现为签到返回
`403 Unauthorized Consumer`。

### 3. 一键启动

```bash
./start.sh
```

它会依次：检查依赖 → 校验 `env.json` 五项是否齐全 → **真跑一次签到** → 装定时任务并启用。
任何一步不过就停下来说清楚原因，不会带着坏配置装上去。

```
./start.sh --check      # 只校验配置
./start.sh --once       # 校验 + 试跑一次，不装定时任务
./start.sh --install    # 只装定时任务（sudo ./start.sh --install 也行）
```

装完看下次执行时间：

```bash
systemctl list-timers 'lynkco-*'
```

## 配置项

`env.json` 里必填之外的部分，按需改：

| 段 | 字段 | 说明 |
|---|---|---|
| `device` | `model` / `osVersion` / `appVersion` | 建议填真机机型，缺省用内置默认值 |
| `notify` | `barkKey` / `feiShuWebhook` / `dingTalkWebhook` / `weComWebhook` | 填任一即可，全空则静默 |
| `share` | `enabled` | 是否做每日分享，**默认 `false`** |
| `ai` | `provider` / `model` / `apiKey` | 分享文案用，不分享就不用填 |

**关于分享**：接口「上报成功」≠ 加分，唯一判据是 `myEnergy.point` 有没有变。
加不上分就保持 `false`，每天白撞只会招风控。要开就先看[常见问题](#常见问题)里的风控那条。

多账号：复制成 `env.2.json`、`env.3.json`……各填自己的 token 与**真机** `deviceId`，
重跑 `sudo ./start.sh --install` 即可，脚本按 `env*.json` 自动生成对应定时器。

## 每天的执行时间

| 时间 | 内容 | unit |
|---|---|---|
| 00:01 + 2i | 签到（+ 分享，若开启） | `lynkco-sign[-N].timer` |
| 12:30 + 2i | 兜底重试（不分享） | `lynkco-sign-noon[-N].timer` |
| 20:00 + 2i | 自检：今天跑没跑 | `lynkco-health[-N].timer` |
| 01/04/07/…/22:20 | 密钥哨兵 | `lynkco-keywatch.timer` |

`i` 为账号序号（主账号 0）。全部 `Persistent=true`，关机错过的开机补跑。

## 常用命令

```bash
./run_sign.sh                      # 手动跑主账号（会推送）
./run_sign.sh --account 2          # 第 2 个账号
python3 check_session.py           # token 还能撑多久
python3 check_session.py --account 2
python3 check_health.py            # 今天到底跑没跑（正常时静默）
python3 watch_key.py --status      # 网关密钥现在还能不能用
tail -n 50 logs/sign_$(date +%Y%m%d).log    # 今天的业务日志
sudo systemctl start lynkco-sign.service    # 走 systemd 跑一次
journalctl -u lynkco-sign -n 30 --no-pager  # 调度日志
systemctl list-timers 'lynkco-*'            # 下次什么时候跑
```

NAS 系统更新后 unit 丢了：重跑 `sudo ./start.sh --install`（幂等）。

## 常见问题

**签到返回 403 `Unauthorized Consumer`**
官方换了网关 AppKey。`python3 watch_key.py --status` 确认后，换上新的
`nativeAppKey` / `nativeAppSecret`。哨兵正常运行时会在签到失败前就推送提醒。

**401 `Invalid Key`**
`nativeAppKey` 写错或已经从网关删除，对一下 `env.json` 里的值。

**接口都成功，积分没涨**
分享被风控或本就加不上分，把 `share.enabled` 设为 `false`。

**分享提示 `share.need.validate.check`**
被要求人机验证。在手机 App 里手动分享一次、过掉滑块，服务端会按账号放行，
之后脚本就能正常拿到 `shareCode`。别在同一分钟内反复试。

**token 失效 / `refreshToken` 过期**
重跑 `python3 lynk_login_web.py`。注意**领克只允许一条会话**，网页登录会让手机 App 下线，
反之亦然；脚本每天续期时不会踢掉手机。

## 密钥哨兵原理

向一个不存在的接口发空 POST，网关先鉴权再路由，所以同一个请求的返回能区分四种状态：

| 返回 | 含义 |
|---|---|
| `404` | key + secret 都对，正常 |
| `400 Invalid Signature` | key 在网关注册，但 secret 不匹配（多半官方换了 secret） |
| `401 Invalid Key` | 网关完全不认识这把 key |
| `403 Unauthorized Consumer` | key/secret 都对，但接口授权被收回（官方换 key 了） |

只在状态**翻转**时推送，判死前隔 15 秒二次确认。同时对比官方
`app/newest/info` 的版本号——发版不等于换 key，但通常是最早的信号。

自动换密钥需要 fork 上游仓库跑 GitHub Actions 提取运行时密钥（`appSecret` 有白盒签名，
无法静态提取），属于可选进阶功能，未配置时哨兵只告警、签到不受影响：

```bash
export LYNKCO_GH_REPO=your-name/LynkCoHelper   # fork 后启用 Actions
echo '<classic PAT, repo+workflow>' > .gh_token && chmod 600 .gh_token
python3 auto_heal.py --check
```

## 安全

`env.json`（含登录态）与 `.gh_token` 都在 `.gitignore` 里，**永远不要提交**。提交前自检：

```bash
git status --porcelain | grep -E 'env\.[0-9]*\.json|\.gh_token' && echo "!! 有凭据" || echo ok
```

不放心脚本往外发东西？`python3 verify_network.py` 会跑一遍任务并把每个出站域名列出来
（只打印，不拦截不上传），应只有领克 / 吉利官方域名和你自己配的推送渠道。

## 来源与许可

核心接口逻辑（签名 / 登录 / 签到 / 分享）来自
[shovelshit/LynkCoHelper](https://github.com/shovelshit/LynkCoHelper)（MIT），
本项目在其上做了工程化改造：多账号、systemd 调度、密钥哨兵与自愈、积分核对、健康自检。
以 MIT 协议发布，详见 [LICENSE](LICENSE)。「领克 / Lynk & Co」为吉利集团商标，本项目非官方。
