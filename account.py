#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多账号支持：解析 `--account N`，定位到对应的 env 文件。

命名约定（都在脚本所在目录）
    不传 --account   -> env.json       主账号
    --account 2      -> env.2.json     第 2 个账号
    --account 3      -> env.3.json     第 3 个账号

解析后把路径写进环境变量 LYNKCO_ENV_FILE，lynkco_common 在导入时读取它，
所以签到 / 会话体检 / 每日自检 / 抓包合并全部自动落到对应账号，
上游那六个模块一行都不用改。

重要：本模块必须在 import lynkco_common 之前调用 parse()，
否则 lynkco_common 已经按默认 env.json 定了 ENV_FILE。
"""
import datetime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_DEFAULT = os.path.join(HERE, "env.json")


def parse(argv=None):
    """解析 --account。返回 (env 路径, 账号标签, 剩余参数)。

    账号标签用于推送标题：主账号返回空串（保持原有标题不变），
    其它账号返回 "账号2" 这样的字符串。
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    name = None
    rest = []
    i = 0
    while i < len(argv):
        item = argv[i]
        if item == "--account":
            if i + 1 >= len(argv):
                raise SystemExit("[错误] --account 后面要跟账号编号，例如 --account 2")
            name = argv[i + 1]
            i += 2
            continue
        if item.startswith("--account="):
            name = item.split("=", 1)[1]
            i += 1
            continue
        rest.append(item)
        i += 1
    path, label = apply(name)
    return path, label, rest


def apply(name):
    """把账号编号落到具体文件，写入环境变量，返回 (path, label)。"""
    name = (name or "").strip()
    if not name or name == "1":
        path, label = ENV_DEFAULT, ""
    else:
        path, label = os.path.join(HERE, f"env.{name}.json"), f"账号{name}"

    if not os.path.exists(path):
        raise SystemExit(
            f"[错误] 找不到账号配置文件 {os.path.basename(path)}"
            f"（账号 {name}）。先 cp env.example.json env.{name}.json 再填写即可。"
        )
    os.environ["LYNKCO_ENV_FILE"] = path
    os.environ["LYNKCO_ACCOUNT_LABEL"] = label
    return path, label


def slug(env_path=None):
    """账号短标识：主账号 ""，env.2.json 得 "2"。用于日志文件名。"""
    path = env_path or os.environ.get("LYNKCO_ENV_FILE") or ENV_DEFAULT
    base = os.path.basename(path)
    if base == os.path.basename(ENV_DEFAULT):
        return ""
    parts = base.split(".")
    return parts[1] if len(parts) >= 3 else ""


def log_filename(env_path=None, date=None):
    """当日日志名：主账号 sign_20261115.log，账号 2 为 sign_20261115_2.log。"""
    date = date or datetime.date.today()
    s = slug(env_path)
    return f"sign_{date:%Y%m%d}{'_' + s if s else ''}.log"


def current_label():
    return os.environ.get("LYNKCO_ACCOUNT_LABEL", "")


def title_suffix():
    """推送标题后缀：主账号空串，其它 "（账号2）"。"""
    label = current_label()
    return f"（{label}）" if label else ""
