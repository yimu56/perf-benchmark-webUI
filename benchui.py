#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Perf-Benchmark Web UI

Local web console for the LLM inference benchmark tool.
Zero third-party dependencies: stdlib http.server + subprocess + sqlite3.

Usage:
    python webui/benchui.py [--port 8777] [--host 127.0.0.1] [--open]
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

WEBUI_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(WEBUI_DIR, ".benchui.json")
SERVERS_PATH = os.path.join(WEBUI_DIR, ".servers.json")


def _load_root():
    """定位 perf-benchmark 根目录（含 main.py）。

    优先使用已保存的设置；否则依次尝试 webui 的上一级、当前目录。
    都不符合时返回空串，由使用者在界面上选择。
    """
    candidates = [os.path.dirname(WEBUI_DIR), os.getcwd()]
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = (json.load(f) or {}).get("root")
        if saved:
            candidates.insert(0, saved)
    except (OSError, ValueError):
        pass
    for c in candidates:
        if c and os.path.exists(os.path.join(c, "main.py")):
            return os.path.abspath(c)
    return ""


ROOT = _load_root()
RESULT_DB = os.path.join(ROOT, "results", "model_performance_dynamic.db") if ROOT else ""


def has_tool():
    return bool(ROOT) and os.path.exists(os.path.join(ROOT, "main.py"))


def result_dbs():
    """dynamic 与 multi-turn 的结果分别写在两个库，读取时都要看。"""
    if not has_tool():
        return []
    return [
        os.path.join(ROOT, "results", "model_performance_dynamic.db"),
        os.path.join(ROOT, "results", "model_performance_multi_turn.db"),
    ]


def set_root(path):
    """Switch the perf-benchmark working directory (must contain main.py)."""
    global ROOT, RESULT_DB
    path = os.path.abspath(os.path.expanduser(str(path).strip().strip('"')))
    if not os.path.isdir(path):
        raise ValueError("目录不存在: " + path)
    if not os.path.exists(os.path.join(path, "main.py")):
        raise ValueError("该目录下没有 main.py，请选择 perf-benchmark 的根目录")
    ROOT = path
    RESULT_DB = os.path.join(ROOT, "results", "model_performance_dynamic.db")
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"root": ROOT}, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return ROOT


def load_servers():
    try:
        with open(SERVERS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [s for s in data if isinstance(s, dict) and s.get("base_url")]
    except (OSError, ValueError):
        pass
    return []


def save_servers(items):
    try:
        with open(SERVERS_PATH, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def upsert_server(entry):
    """Remember a service endpoint for later reuse (keyed by base_url)."""
    base = (entry.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise ValueError("缺少服务地址")
    items = load_servers()
    record = None
    for s in items:
        if s.get("base_url", "").rstrip("/") == base:
            record = s
            break
    if record is None:
        record = {"base_url": base}
        items.insert(0, record)
    record["base_url"] = base
    if entry.get("api_key") is not None:
        record["api_key"] = entry.get("api_key") or ""
    if entry.get("model"):
        record["model"] = entry["model"]
    record["last_used"] = time.strftime("%Y-%m-%d %H:%M:%S")
    items.sort(key=lambda s: s.get("last_used", ""), reverse=True)
    save_servers(items[:50])
    return items[:50]


def delete_server(base_url):
    base = (base_url or "").strip().rstrip("/")
    items = [s for s in load_servers() if s.get("base_url", "").rstrip("/") != base]
    save_servers(items)
    return items


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def list_dir(path, mode="file"):
    """In-page file browser backend: list drives/quick links or one directory."""
    home = os.path.expanduser("~")
    if not path:
        drives = []
        if os.name == "nt":
            for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                d = f"{c}:\\"
                if os.path.exists(d):
                    drives.append(d)
        quick = [{"name": "主目录", "path": home}]
        for name in ("Desktop", "Downloads", "Documents"):
            q = os.path.join(home, name)
            if os.path.isdir(q):
                quick.append({"name": name, "path": q})
        quick.append({"name": "当前工具目录", "path": ROOT})
        return {"path": "", "parent": "", "home": home,
                "drives": drives, "quick": quick, "dirs": [], "files": []}

    p = os.path.abspath(os.path.expanduser(str(path).strip().strip('"')))
    if not os.path.isdir(p):
        raise ValueError("目录不存在: " + p)
    parent = os.path.dirname(p)
    if parent == p:
        parent = ""
    dirs, files = [], []
    try:
        with os.scandir(p) as it:
            for entry in it:
                try:
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir():
                        dirs.append({"name": entry.name,
                                     "path": os.path.join(p, entry.name)})
                    elif mode == "file" and entry.is_file():
                        files.append({"name": entry.name,
                                      "path": os.path.join(p, entry.name),
                                      "size": human_size(entry.stat().st_size)})
                except OSError:
                    continue
    except PermissionError:
        raise ValueError("没有权限访问: " + p)
    dirs.sort(key=lambda d: d["name"].lower())
    files.sort(key=lambda f: f["name"].lower())
    return {"path": p, "parent": parent, "home": home,
            "drives": [], "quick": [],
            "dirs": dirs[:400], "files": files[:600]}

RUNS = {}
RUNS_LOCK = threading.Lock()
CASE_ID_RE = re.compile(r"case id:\s*([0-9a-fA-F\-]{8,})")
SWEEP_RE = re.compile(r"\[sweep\]\s*concurrency=([0-9.]+)")

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Perf-Benchmark 控制台</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{
  --bg:#101214; --panel:#17191d; --panel2:#1d2025; --border:#2a2e35;
  --text:#e6e8eb; --dim:#8b939e; --accent:#4a9eff; --green:#3fbf7f;
  --red:#e5636b; --amber:#e0a84f;
  --mono:'Cascadia Mono','JetBrains Mono',Consolas,'Courier New',monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.6 -apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif}
header{padding:18px 28px;border-bottom:1px solid var(--border);
  display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
header h1{font-size:17px;font-weight:600;margin:0;letter-spacing:.3px}
header .sub{color:var(--dim);font-size:12.5px}
header .host{margin-left:auto;color:var(--dim);font-size:12px;font-family:var(--mono)}
.app{display:grid;grid-template-columns:390px minmax(0,1fr);gap:20px;
  padding:20px 28px 40px;align-items:start}
@media (max-width:1100px){.app{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--border);
  border-radius:12px;padding:18px 20px;margin-bottom:20px}
.panel h2{font-size:13px;font-weight:600;margin:0 0 4px;color:var(--text)}
.panel .hint{font-size:12px;color:var(--dim);margin:0 0 14px}
.path-box{background:var(--panel2);border:1px solid var(--border);border-radius:8px;
  padding:9px 11px;font-family:var(--mono);font-size:11.5px;color:var(--text);
  word-break:break-all;line-height:1.5}
.path-box.missing{color:var(--amber);border-color:rgba(224,168,79,.45)}
.field-hint{font-size:11.5px;color:var(--dim);line-height:1.55;margin:6px 0 0}
.field-hint b{color:var(--text);font-weight:500}
.combo{display:block}
.combo-row{display:flex;gap:8px}
.model-list{margin-top:8px;z-index:40;
  background:var(--panel2);border:1px solid var(--border);border-radius:8px;
  max-height:230px;overflow:auto;display:none}
.model-list.on{display:block}
.model-item{padding:9px 12px;font-size:12.5px;cursor:pointer;
  font-family:var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.model-item:hover{background:rgba(74,158,255,.13);color:var(--text)}
.model-item .tip{color:var(--dim);font-family:inherit;font-size:11.5px}
label{display:block;font-size:12px;color:var(--dim);margin:12px 0 6px}
input,select{width:100%;background:var(--panel2);border:1px solid var(--border);
  border-radius:8px;color:var(--text);padding:9px 11px;font:inherit;outline:none}
input:focus,select:focus{border-color:var(--accent)}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
button{cursor:pointer;border-radius:8px;border:1px solid var(--border);
  background:var(--panel2);color:var(--text);padding:8px 12px;font:inherit;
  transition:border-color .15s, background .15s}
button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);border-color:transparent;color:#0a1420;
  font-weight:600;width:100%;padding:12px;margin-top:20px;font-size:14px}
button.primary:disabled{opacity:.45;cursor:not-allowed}
button.danger{color:var(--red);border-color:rgba(229,99,107,.45);width:100%;
  margin-top:10px;padding:10px}
button.ghost{font-size:12px;padding:6px 10px;color:var(--dim)}
fieldset{border:1px dashed var(--border);border-radius:10px;margin:18px 0 0;padding:4px 14px 12px}
legend{font-size:12px;color:var(--dim);padding:0 6px}
.ladder-row{display:grid;grid-template-columns:1fr 1fr 30px;gap:8px;margin:9px 0;align-items:center}
.ladder-row button{padding:6px 0;color:var(--dim);line-height:1}
.ladder-head{display:grid;grid-template-columns:1fr 1fr 30px;gap:8px;
  font-size:11.5px;color:var(--dim);margin-top:10px}
.preset-row{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
.preset-row button{font-size:12px;padding:6px 10px;color:var(--dim)}
details{margin-top:16px;border-top:1px solid var(--border);padding-top:12px}
summary{cursor:pointer;font-size:12.5px;color:var(--dim)}
details[open] summary{color:var(--text);margin-bottom:4px}
.status-bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.badge{font-size:12px;padding:4px 12px;border-radius:999px;
  border:1px solid var(--border);color:var(--dim)}
.badge.run{color:var(--amber);border-color:rgba(224,168,79,.5);
  background:rgba(224,168,79,.08)}
.badge.ok{color:var(--green);border-color:rgba(63,191,127,.5);
  background:rgba(63,191,127,.08)}
.badge.fail{color:var(--red);border-color:rgba(229,99,107,.5);
  background:rgba(229,99,107,.08)}
.status-meta{font-size:12px;color:var(--dim);font-family:var(--mono)}
.log{background:#0b0d0f;border:1px solid var(--border);border-radius:8px;
  height:360px;overflow:auto;padding:12px 14px;font-family:var(--mono);
  font-size:12px;line-height:1.55;white-space:pre-wrap;word-break:break-word}
.log .ln{display:block;color:#b7bec7}
.log .ln.err{color:var(--red)}
.log .ln.ok{color:var(--green)}
.log .ln.head{color:var(--accent)}
.empty{color:var(--dim);font-size:13px;padding:24px 0;text-align:center}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0 4px}
.chip{padding:5px 11px;border:1px solid var(--border);border-radius:999px;
  font-size:12px;cursor:pointer;color:var(--dim);user-select:none}
.chip.on{background:rgba(74,158,255,.14);border-color:var(--accent);color:var(--text)}
svg.chart{width:100%;height:auto;display:block;margin-top:6px}
table{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:14px}
th,td{padding:8px 10px;border-bottom:1px solid var(--border);text-align:right;
  white-space:nowrap}
th:first-child,td:first-child{text-align:left}
th{color:var(--dim);font-weight:500}
tr.warn td{color:var(--red)}
.case-meta{display:flex;gap:20px;flex-wrap:wrap;font-size:12px;color:var(--dim);
  font-family:var(--mono);margin-bottom:6px}
.history-item{display:flex;justify-content:space-between;align-items:center;gap:14px;
  padding:11px 14px;border:1px solid var(--border);border-radius:8px;
  margin-bottom:9px;cursor:pointer}
.history-item:hover{border-color:var(--accent)}
.history-item.on{border-color:var(--accent);background:rgba(74,158,255,.07)}
.history-item .t{font-size:12.5px}
.history-item .m{font-size:11.5px;color:var(--dim);font-family:var(--mono);
  text-align:right;white-space:nowrap}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;
  justify-content:space-between}
.toolbar select{width:auto;min-width:280px;max-width:100%}
.toolbar-right{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.unit-switch{display:inline-flex;border:1px solid var(--border);border-radius:8px;
  overflow:hidden;background:var(--panel2)}
.unit-switch button{border:none;border-radius:0;background:transparent;color:var(--dim);
  padding:7px 13px;font-size:12px}
.unit-switch button.on{background:rgba(74,158,255,.18);color:var(--text)}
.banner{position:fixed;top:18px;left:50%;transform:translate(-50%,-14px);
  z-index:120;padding:11px 22px;border-radius:10px;font-size:13px;
  max-width:min(760px,92vw);opacity:0;pointer-events:none;
  transition:opacity .22s, transform .22s;border:1px solid transparent;
  box-shadow:0 10px 30px rgba(0,0,0,.4);text-align:center;line-height:1.55}
.banner.on{opacity:1;transform:translate(-50%,0)}
.banner.ok{background:rgba(63,191,127,.16);border-color:rgba(63,191,127,.6);color:#86e6b3}
.banner.err{background:rgba(229,99,107,.16);border-color:rgba(229,99,107,.6);color:#ff9fa6}
.banner.info{background:var(--panel2);border-color:var(--border);color:var(--text)}
.input-row{display:flex;gap:8px;align-items:stretch}
.clear-btn{flex:0 0 auto;width:36px;display:flex;align-items:center;justify-content:center;
  font-size:16px;line-height:1;color:var(--dim);padding:0}
.clear-btn:hover{color:var(--red);border-color:rgba(229,99,107,.5)}
.info-wrap{position:relative;display:inline-flex;align-items:center;margin-left:6px;
  cursor:help;vertical-align:middle}
.info-icon{width:15px;height:15px;border-radius:50%;border:1px solid var(--dim);
  color:var(--dim);font-size:10.5px;line-height:13px;text-align:center;font-style:normal;
  font-family:Georgia,serif}
.info-tip{position:absolute;left:-8px;top:24px;z-index:70;width:340px;display:none;
  background:var(--panel2);border:1px solid var(--border);border-radius:10px;
  padding:13px 15px;font-size:12px;line-height:1.7;color:var(--text);font-weight:400;
  box-shadow:0 14px 36px rgba(0,0,0,.55);white-space:normal}
.info-wrap:hover .info-tip{display:block}
.info-tip b{color:var(--accent);font-weight:500;font-family:var(--mono);font-size:11.5px}
.info-tip p{margin:0 0 8px}
.info-tip p:last-child{margin:0}
.modal-mask{position:fixed;inset:0;background:rgba(0,0,0,.58);z-index:100;display:none;
  align-items:center;justify-content:center;padding:24px}
.modal-mask.on{display:flex}
.modal{background:var(--panel);border:1px solid var(--border);border-radius:14px;
  width:min(800px,100%);max-height:min(660px,90vh);display:flex;flex-direction:column}
.modal-head{display:flex;justify-content:space-between;align-items:center;gap:12px;
  padding:16px 20px;border-bottom:1px solid var(--border);font-size:14px;font-weight:600}
.modal-head button{border:none;background:none;color:var(--dim);font-size:18px;
  padding:2px 8px;line-height:1}
.modal-head button:hover{color:var(--text)}
.crumbs{padding:12px 20px 2px;font-family:var(--mono);font-size:11.5px;
  color:var(--dim);word-break:break-all;min-height:20px}
.pick-list{flex:1;overflow:auto;padding:10px 12px;min-height:300px}
.pick-item{display:flex;justify-content:space-between;gap:12px;padding:9px 11px;
  border-radius:7px;cursor:pointer;font-size:12.5px}
.pick-item:hover{background:rgba(74,158,255,.1)}
.pick-item.sel{background:rgba(74,158,255,.2)}
.pick-item .n{font-family:var(--mono);overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.pick-item .s{color:var(--dim);font-size:11.5px;white-space:nowrap}
.modal-foot{display:flex;gap:10px;align-items:center;padding:14px 20px;
  border-top:1px solid var(--border)}
.modal-foot .spacer{flex:1}
.primary-sm{background:var(--accent);border-color:transparent;color:#0a1420;
  font-weight:600;padding:9px 16px}
.primary-sm:disabled{opacity:.4;cursor:not-allowed}
</style>
</head>
<body>
<header>
  <h1>Perf-Benchmark 控制台</h1>
  <span class="sub">LLM 推理服务性能压测 · 本地版</span>
  <span class="host" id="hostInfo"></span>
</header>

<div class="app">
  <aside>
    <section class="panel">
      <h2>工作目录</h2>
      <p class="hint">perf-benchmark 工具所在根目录（含 main.py）；放在工具目录内或从工具目录启动时自动识别，否则需手动选择</p>
      <div class="path-box" id="rootPath">读取中…</div>
      <button class="ghost" style="margin-top:10px" onclick="changeRoot()">选择 perf-benchmark 目录</button>
    </section>

    <section class="panel">
      <h2>服务与模型</h2>
      <p class="hint">只填到端口，工具会自动拼接 /v1/chat/completions</p>
      <label>历史服务（选择后自动回填地址 / Key / 模型）</label>
      <div class="input-row">
        <select id="serverSel" onchange="applyServer(this.value)" style="flex:1;min-width:0">
          <option value="">— 暂无记录 —</option>
        </select>
        <button class="clear-btn" title="删除当前选中的历史记录" onclick="deleteServer()">⊗</button>
      </div>
      <label>服务地址</label>
      <input id="f_base_url" placeholder="http://127.0.0.1:8000" value="http://127.0.0.1:8000">
      <label>API Key</label>
      <input id="f_api_key" type="password" placeholder="可留空">
      <label>模型名（点击输入框自动拉取服务端模型列表）</label>
      <div class="combo">
        <div class="combo-row">
          <input id="f_model" placeholder="点击选择模型，也可手动输入" style="flex:1"
                 onfocus="onModelFocus()" onclick="onModelFocus()">
          <button class="ghost" onclick="probe()" style="white-space:nowrap">测试连接</button>
        </div>
        <div class="model-list" id="modelList"></div>
      </div>
      <p class="field-hint" id="modelHint"></p>

      <label>数据集类型<span class="info-wrap"><span class="info-icon">i</span>
        <span class="info-tip">
          <p><b>synthetic</b> 随机合成 token，验证服务是否可用，不需要任何数据文件</p>
          <p><b>openqa</b> 开放问答数据集（jsonl，含 question / human_answers 字段）</p>
          <p><b>openai-messages</b> 标准 OpenAI 消息格式，支持单轮 / 多轮 / 流量回放</p>
          <p><b>gsm8k</b> 小学数学应用题，首次使用自动从 HuggingFace 下载</p>
          <p><b>humaneval</b> 代码补全评测集，自动下载</p>
          <p><b>math500</b> 竞赛数学题，自动下载</p>
          <p><b>mbpp</b> Python 编程题，自动下载</p>
          <p><b>mt-bench</b> 多轮对话评测集，配合 multi-turn 模式使用</p>
        </span>
      </span></label>
      <select id="f_dataset_type" onchange="syncDatasetUI()">
        <option value="synthetic">synthetic（合成，无需文件）</option>
        <option value="openqa">openqa（开放问答 jsonl）</option>
        <option value="openai-messages">openai-messages（标准格式）</option>
        <option value="gsm8k">gsm8k（自动下载）</option>
        <option value="humaneval">humaneval（自动下载）</option>
        <option value="math500">math500（自动下载）</option>
        <option value="mbpp">mbpp（自动下载）</option>
        <option value="mt-bench">mt-bench（多轮）</option>
        <option value="multiturn-synthetic">multiturn-synthetic（合成多轮）</option>
        <option value="multiturn-loogle">multiturn-loogle（Loogle 多轮）</option>
      </select>
      <label id="lbl_dataset_path">数据集路径（可留空，也可点“浏览”选择）</label>
      <div class="input-row">
        <input id="f_dataset_path" placeholder="粘贴路径，或点右侧浏览选择文件" style="flex:1">
        <button class="clear-btn" title="清空" onclick="$('f_dataset_path').value=''">⊗</button>
        <button class="ghost" onclick="openPicker('f_dataset_path','file','选择数据集文件')"
                style="white-space:nowrap">浏览</button>
      </div>

      <div class="row2" id="syn_row">
        <div>
          <label>输入长度（token）</label>
          <input id="f_input_len" value="1024">
        </div>
        <div>
          <label>输出长度（token）</label>
          <input id="f_output_len" value="128">
        </div>
      </div>
      <p class="field-hint" id="lenHint">
        这两项只对 synthetic 合成数据生效：<b>输入长度</b>是每条假请求的提问约多长（喂给模型的 prompt token 数），
        <b>输出长度</b>是要求模型生成多少 token。默认 1024/128 代表“长提问、短回答”的典型业务形态，
        用来模拟真实用户报文。换真实数据集时以数据集自身内容为准，这两项不生效。
      </p>

      <fieldset>
        <legend>打流方式</legend>
        <select id="f_mode" onchange="syncModeUI()">
          <option value="sweep">① 并发扫描（Concurrency Sweep）</option>
          <option value="static">② 固定长度并发扫描（Static-style）</option>
          <option value="openloop">③ 恒定速率打流（Open-loop）</option>
          <option value="timereplay">④ 时间回放（Time Replay）</option>
          <option value="peruser">⑤ 用户分组回放（Per-user Replay）</option>
          <option value="cycle">⑥ 循环长稳压测（Cycle Mode）</option>
          <option value="multiturn">⑦ 多轮对话（multi-turn）</option>
        </select>
        <p class="field-hint" id="modeHint"></p>

        <div id="p_ladder" style="margin-top:12px">
          <div class="ladder-head"><span>并发数</span><span>每档请求数</span><span></span></div>
          <div id="ladder"></div>
          <div class="preset-row">
            <button onclick="preset('smoke')">冒烟 2×10</button>
            <button onclick="preset('std')">标准 1→16</button>
            <button onclick="preset('high')">高压 4→64</button>
          </div>
        </div>

        <div id="p_static" style="display:none;margin-top:12px">
          <div class="row2">
            <div><label>固定输入长度（token）</label><input id="s_input_len" value="512"></div>
            <div><label>固定输出长度（token）</label><input id="s_output_len" value="128"></div>
          </div>
          <p class="field-hint">每个并发档位都用同一组输入/输出长度打满，适合测特定业务报文形态下的最大承载并发。</p>
        </div>

        <div id="p_openloop" style="display:none;margin-top:12px">
          <div class="row2">
            <div><label>请求速率（req/s）</label><input id="o_rate" value="5"></div>
            <div><label>突发因子 burstiness</label><input id="o_burst" value="1.0"></div>
          </div>
          <div class="row2">
            <div><label>总请求数</label><input id="o_num" value="200"></div>
            <div><label>最长时长（秒，可空）</label><input id="o_duration" placeholder="不限"></div>
          </div>
          <p class="field-hint">按泊松分布以固定速率发请求，不设并发上限（除非另有指定），模拟真实用户流量节奏。</p>
        </div>

        <div id="p_replay" style="display:none;margin-top:12px">
          <p class="field-hint">按原始时间间隔重放生产流量。数据集必须是 openai-messages 格式且每条含 <b>created</b> 字段（Unix 秒）。</p>
          <label>最长重放时长（秒，可空）</label>
          <input id="r_duration" placeholder="不限">
        </div>

        <div id="p_peruser" style="display:none;margin-top:12px">
          <p class="field-hint">按 <b>token_name</b> 把请求分组：同一用户的请求串行、不同用户并发。数据需含 token_name 字段。</p>
          <div class="row2">
            <div><label>同时活跃用户数</label><input id="u_conc" value="8"></div>
            <div><label>总请求数（可空）</label><input id="u_num" placeholder="取数据集全部"></div>
          </div>
        </div>

        <div id="p_cycle" style="display:none;margin-top:12px">
          <div class="row2">
            <div><label>循环总时长（秒）</label><input id="c_dur" value="3600"></div>
            <div><label>每轮请求数</label><input id="c_num" value="64"></div>
          </div>
          <div class="row2">
            <div><label>并发上限（可空）</label><input id="c_conc" placeholder="不限"></div>
            <div><label>硬超时（秒，可空）</label><input id="c_max" placeholder="不限"></div>
          </div>
          <p class="field-hint">数据集循环往复发送，适合长时间稳定性与内存泄漏验证。示例：循环 1 小时 = 3600。</p>
        </div>

        <div id="p_multiturn" style="display:none;margin-top:12px">
          <div class="row2">
            <div><label>并发客户端数</label><input id="m_clients" value="4"></div>
            <div><label>最大活跃对话数</label><input id="m_active" value="12"></div>
          </div>
          <div class="row2">
            <div><label>每个对话最大轮数</label><input id="m_turns" placeholder="不限"></div>
            <div><label>合成对话数量（可选）</label><input id="m_convs" placeholder="不填用数据集"></div>
          </div>
          <label>采样策略</label>
          <select id="m_sampling">
            <option value="round_robin">round_robin（顺序轮转）</option>
            <option value="random">random（随机）</option>
          </select>
          <p class="field-hint">多客户端并发进行多轮对话，测带历史上下文的推理性能。数据集建议选 mt-bench / multiturn-synthetic / multiturn-loogle。</p>
        </div>
      </fieldset>

      <details open>
        <summary>元数据（必填，随结果存档）</summary>
        <div class="row2">
          <div>
            <label>arch</label>
            <input id="m_arch" value="x86">
            <p class="field-hint">CPU 架构，填 x86 / arm</p>
          </div>
          <div>
            <label>backend</label>
            <input id="m_backend" value="vllm">
            <p class="field-hint">推理后端及版本，如 vllm0.18.0、llamacpp</p>
          </div>
        </div>
        <div class="row2">
          <div>
            <label>gpu</label>
            <input id="m_gpu" value="NVIDIA 4090D">
            <p class="field-hint">GPU 型号，如 "NVIDIA 4090D"、"Ascend 910B"</p>
          </div>
          <div>
            <label>gpu_num</label>
            <input id="m_gpu_num" value="4">
            <p class="field-hint">这套服务实际使用的 GPU 卡数（整数）</p>
          </div>
        </div>
        <div class="row2">
          <div>
            <label>replicas</label>
            <input id="m_replicas" value="1">
            <p class="field-hint">模型服务副本数，单实例填 1</p>
          </div>
          <div>
            <label>other_params</label>
            <input id="m_other_params" value="{}">
            <p class="field-hint">额外参数 JSON，如 {"tp":8}；没有就留 {}</p>
          </div>
        </div>
      </details>

      <details>
        <summary>高级选项</summary>
        <label>Endpoint（默认 /v1/chat/completions）</label>
        <input id="a_endpoint" placeholder="/v1/chat/completions">
        <label>Tokenizer 路径（可留空）</label>
        <input id="a_tokenizer" placeholder="repository/tokenizer_files/qwen">
        <label>停止策略</label>
        <select id="a_stop">
          <option value="all">all —— 跑完全部档位</option>
          <option value="slo">slo —— 达到 SLO 阈值即停</option>
          <option value="acc">acc —— 在 SLO 边界插值搜索</option>
        </select>
        <div id="slo_box" style="display:none">
          <label>SLO 条件（空格分隔，格式 指标:操作符 阈值）</label>
          <input id="a_slo" value="mean_TTFT:<=5000 mean_decode_throughput:>=10">
        </div>
        <label style="display:flex;align-items:center;gap:8px;margin-top:14px">
          <input type="checkbox" id="a_no_mysql" checked style="width:auto">
          跳过 MySQL 推送（推荐，避免内网超时等待）
        </label>
        <label style="display:flex;align-items:center;gap:8px">
          <input type="checkbox" id="a_no_think" style="width:auto">
          关闭模型思考（--disable-thinking）
        </label>
      </details>

      <button class="primary" id="btnStart" onclick="startRun()">开始测试</button>
      <button class="danger" id="btnStop" onclick="stopRun()" disabled>停止</button>
    </section>
  </aside>

  <main>
    <section class="panel">
      <h2>运行状态</h2>
      <div class="status-bar">
        <span class="badge" id="badge">空闲</span>
        <span class="status-meta" id="runMeta"></span>
      </div>
      <div class="log" id="log"><div class="empty">尚未开始测试。左侧填好配置后点「开始测试」。</div></div>
    </section>

    <section class="panel">
      <div class="toolbar">
        <div>
          <h2>结果分析<span class="info-wrap"><span class="info-icon">i</span>
            <span class="info-tip" style="width:390px;left:-40px">
              <p><b>并发</b> 同一时刻有多少个请求在排队等 GPU 处理，越大代表同时用的人越多。</p>
              <p><b>请求数</b> 这一档一共发出了多少条请求。</p>
              <p><b>成功</b> 多少条请求正常拿到了完整回答。低于 100% 说明服务已经被压出错了。</p>
              <p><b>TTFT</b> 从发出请求到看见第一个字的等待时间，也就是“多久开始出字”。越低越好。</p>
              <p><b>TPOT</b> 出第一个字之后，每多蹦出一个字要多久，决定“打字顺不顺”。越低越流畅。</p>
              <p><b>E2EL</b> 从发请求到整段回答全部出完的总耗时。</p>
              <p><b>输出吞吐</b> 这台服务每秒总共能吐多少 token，衡量 GPU 干活效率。越高越好。</p>
              <p><b>请求吞吐</b> 每秒能处理完多少个请求（req/s）。</p>
              <p><b>P99</b> 把请求按耗时排序，取第 99% 位的那个值——代表运气最差的那批用户的体验，比平均值更值得关注。</p>
              <p><b>Goodput</b> 既没超时、速度也达标的那部分请求占比，代表“有效产能”。</p>
            </span>
          </span></h2>
          <p class="hint" id="caseHint">选择一次用例查看该轮各并发档位的表现</p>
        </div>
        <div class="toolbar-right">
          <select id="caseSel" onchange="loadCase(this.value)"></select>
          <div class="unit-switch" id="unitSwitch">
            <button data-u="ms" class="on" onclick="setUnit('ms')">毫秒</button>
            <button data-u="s" onclick="setUnit('s')">秒</button>
          </div>
        </div>
      </div>
      <div class="case-meta" id="caseMeta"></div>
      <div class="chips" id="metricChips"></div>
      <div id="chartWrap"><div class="empty">暂无数据</div></div>
      <div id="tableWrap"></div>
    </section>

    <section class="panel">
      <h2>历史用例</h2>
      <p class="hint">读取 results/model_performance_dynamic.db，最多显示最近 50 次</p>
      <div id="history"><div class="empty">暂无历史记录</div></div>
    </section>
  </main>
</div>

<div class="banner" id="banner"></div>

<div class="modal-mask" id="pickMask">
  <div class="modal">
    <div class="modal-head">
      <span id="pickTitle">选择</span>
      <button onclick="closePicker()">×</button>
    </div>
    <div class="crumbs" id="pickCrumbs"></div>
    <div class="pick-list" id="pickList"></div>
    <div class="modal-foot">
      <button class="ghost" onclick="pickUp()">上一级</button>
      <button class="ghost" onclick="pickHome()">主目录</button>
      <span class="spacer"></span>
      <button class="primary-sm" id="pickOk" onclick="pickConfirm()" disabled>选择此目录</button>
    </div>
  </div>
</div>

<script>
const PRESETS = {
  smoke: [[2,10]],
  std:   [[1,10],[2,20],[4,40],[8,80],[16,160]],
  high:  [[4,20],[8,40],[16,80],[32,160],[64,320]]
};
const METRICS = [
  {id:'mean_TTFT',       label:'TTFT 均值',   unit:'ms',    axis:'L'},
  {id:'P99_TTFT',        label:'TTFT P99',    unit:'ms',    axis:'L'},
  {id:'mean_TPOT',       label:'TPOT 均值',   unit:'ms',    axis:'L'},
  {id:'mean_E2EL',       label:'E2EL 均值',   unit:'ms',    axis:'L'},
  {id:'output_throughput',    label:'输出吞吐', unit:'tok/s', axis:'R'},
  {id:'request_throughput',   label:'请求吞吐', unit:'req/s', axis:'R'}
];
const PALETTE = ['#5b9cf5','#4fd1c5','#f6ad55','#f4879b','#a78bfa','#3fbf7f'];
let selected = ['P99_TTFT','output_throughput'];
let currentRows = [];
let currentCase = null;
let runId = null;
let timer = null;
let startedAt = 0;
let es = null;

function $(id){ return document.getElementById(id); }
function esc(s){ return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function fmt(v,d=0){ if(v===null||v===undefined||isNaN(v)) return '—';
  if(Math.abs(v)>=1000) return v.toFixed(0);
  return Number(v).toFixed(d); }

function toast(msg, ms, kind){
  const b=$('banner');
  b.className='banner '+(kind||'info')+' on';
  b.textContent=msg;
  clearTimeout(b._h);
  b._h=setTimeout(()=>b.classList.remove('on'), ms||3200);
}

/* ---------- 阶梯编辑 ---------- */
function ladderRows(){ return [...$('ladder').querySelectorAll('.ladder-row')]; }
function addRow(c,n){
  const d=document.createElement('div'); d.className='ladder-row';
  d.innerHTML='<input type="number" min="1" value="'+(c||1)+'">'+
              '<input type="number" min="1" value="'+(n||10)+'">'+
              '<button class="ghost" title="删除">×</button>';
  d.lastChild.onclick=()=>{ if(ladderRows().length>1) d.remove(); };
  $('ladder').appendChild(d);
}
function setLadder(pairs){
  $('ladder').innerHTML='';
  pairs.forEach(p=>addRow(p[0],p[1]));
}
function preset(name){ setLadder(PRESETS[name]); }

function syncDatasetUI(){
  const t=$('f_dataset_type').value;
  const mode=$('f_mode').value;
  const syn=(t==='synthetic' && mode!=='multiturn');
  $('syn_row').style.display = syn?'grid':'none';
  $('lenHint').style.display = syn?'block':'none';
  $('lbl_dataset_path').textContent = syn ? '数据集路径（合成数据可留空）'
    : '数据集路径（自动下载类可留空）';
}

/* ---------- 运行 ---------- */
const MODE_HINTS = {
  sweep: '逐档加大并发、每档跑固定数量请求，得出“并发–延迟/吞吐”曲线，用来找最佳并发点。',
  static: '固定输入/输出长度不变，逐档加并发直到压不上去，适合测某类业务报文形态下的承载上限。',
  openloop: '按固定 RPS 以泊松分布发请求，模拟真实用户流量的节奏与突发，验证服务在实际负载下的表现。',
  timereplay: '把生产环境抓到的真实请求按原始时间间隔重放，最贴近线上真实压力分布。',
  peruser: '按用户分组回放：同一用户的请求串行、不同用户之间并发，模拟多人同时对话。',
  cycle: '数据集循环往复发送，长时间稳压，用来验证稳定性、内存泄漏与性能衰减。',
  multiturn: '多客户端并发进行多轮对话，测量上下文不断变长时的推理性能衰减。'
};

function syncModeUI(){
  const m=$('f_mode').value;
  const on=(id,show)=>{ $(id).style.display = show ? 'block' : 'none'; };
  on('p_ladder', m==='sweep' || m==='static');
  on('p_static', m==='static');
  on('p_openloop', m==='openloop');
  on('p_replay', m==='timereplay');
  on('p_peruser', m==='peruser');
  on('p_cycle', m==='cycle');
  on('p_multiturn', m==='multiturn');
  $('modeHint').textContent = MODE_HINTS[m] || '';

  // 多轮模式默认用多轮数据集
  if(m==='multiturn'){
    const ok=['mt-bench','multiturn-synthetic','multiturn-loogle','openai-messages'];
    if(!ok.includes($('f_dataset_type').value)){
      $('f_dataset_type').value='mt-bench';
    }
  }
  // 回放类必须有 created / token_name，统一走 openai-messages
  if(m==='timereplay' || m==='peruser'){
    $('f_dataset_type').value='openai-messages';
  }
  syncDatasetUI();
}

function collectParams(){
  const mode=$('f_mode').value;
  const base=$('f_base_url').value.trim();
  if(!base) throw '请填写服务地址';
  const p={
    mode: mode,
    base_url: base.replace(/\/+$/,''),
    api_key: $('f_api_key').value.trim(),
    model: $('f_model').value.trim(),
    dataset_type: $('f_dataset_type').value,
    dataset_path: $('f_dataset_path').value.trim(),
    input_len: parseInt($('f_input_len').value,10)||null,
    output_len: parseInt($('f_output_len').value,10)||null,
    metadata: {
      arch: $('m_arch').value.trim(), gpu: $('m_gpu').value.trim(),
      gpu_num: $('m_gpu_num').value.trim(), replicas: $('m_replicas').value.trim(),
      other_params: $('m_other_params').value.trim()||'{}',
      backend: $('m_backend').value.trim()
    },
    endpoint: $('a_endpoint').value.trim(),
    tokenizer_path: $('a_tokenizer').value.trim(),
    stop_strategy: $('a_stop').value,
    stop_slo: $('a_slo').value.trim(),
    disable_mysql: $('a_no_mysql').checked,
    disable_thinking: $('a_no_think').checked
  };

  if(mode==='sweep' || mode==='static'){
    const rows=ladderRows().map(r=>[...r.querySelectorAll('input')].map(i=>parseInt(i.value,10)));
    const conc=rows.map(r=>r[0]), nums=rows.map(r=>r[1]);
    if(!conc.length) throw '并发阶梯不能为空';
    if(conc.some(v=>!v||v<1)||nums.some(v=>!v||v<1)) throw '并发数与请求数必须是正整数';
    p.max_concurrency=conc;
    p.num_prompts=nums;
    if(mode==='static'){
      p.static_input_len=parseInt($('s_input_len').value,10)||null;
      p.static_output_len=parseInt($('s_output_len').value,10)||null;
    }
  }else if(mode==='openloop'){
    p.request_rate=$('o_rate').value.trim();
    p.burstiness=$('o_burst').value.trim()||'1.0';
    p.num_prompts_single=$('o_num').value.trim();
    p.max_duration=$('o_duration').value.trim();
  }else if(mode==='timereplay'){
    p.max_duration=$('r_duration').value.trim();
  }else if(mode==='peruser'){
    p.active_users=$('u_conc').value.trim();
    p.num_prompts_single=$('u_num').value.trim();
  }else if(mode==='cycle'){
    p.cycle_duration=$('c_dur').value.trim();
    p.num_prompts_single=$('c_num').value.trim();
    p.max_concurrency_single=$('c_conc').value.trim();
    p.max_duration=$('c_max').value.trim();
  }else if(mode==='multiturn'){
    p.num_clients=$('m_clients').value.trim();
    p.max_active=$('m_active').value.trim();
    p.max_turns=$('m_turns').value.trim();
    p.num_conversations=$('m_convs').value.trim();
    p.conversation_sampling=$('m_sampling').value;
  }
  return p;
}

async function startRun(){
  let p; try{ p=collectParams(); }catch(e){ toast(e); return; }
  try{
    const r=await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(p)});
    const j=await r.json();
    if(!r.ok){ toast(j.error||'启动失败'); return; }
    runId=j.run_id; startedAt=Date.now();
    setStatus('running','运行中');
    rememberServer();
    $('btnStart').disabled=true; $('btnStop').disabled=false;
    $('log').innerHTML='';
    if(timer) clearInterval(timer);
    timer=setInterval(()=>{
      $('runMeta').textContent='已运行 '+((Date.now()-startedAt)/1000).toFixed(0)+' s';
    },1000);
    streamLogs(runId);
  }catch(e){ toast('网络错误：'+e); }
}

function streamLogs(id){
  if(es) es.close();
  es=new EventSource('/api/logs?run='+encodeURIComponent(id)+'&since=0');
  es.onmessage=(ev)=>{
    const line=JSON.parse(ev.data);
    appendLog(line);
  };
  es.addEventListener('done',(ev)=>{
    es.close(); es=null;
    const info=JSON.parse(ev.data);
    finishRun(info);
  });
  es.onerror=()=>{ /* 服务端关闭流时浏览器可能报错，结束时以 done 事件为准 */ };
}

function appendLog(line){
  const box=$('log');
  if(box.querySelector('.empty')) box.innerHTML='';
  const el=document.createElement('span'); el.className='ln'; el.textContent=line;
  if(/error|traceback|失败/i.test(line)) el.classList.add('err');
  else if(/completed|test completed/i.test(line)) el.classList.add('ok');
  else if(/sweep|Result|Overview/.test(line)) el.classList.add('head');
  box.appendChild(el);
  const near=box.scrollTop+box.clientHeight>=box.scrollHeight-60;
  if(near) box.scrollTop=box.scrollHeight;
  if(box.childNodes.length>4000) box.removeChild(box.firstChild);
}

function finishRun(info){
  const ok=info.exit_code===0;
  setStatus(ok?'ok':'fail', ok?'完成':'失败('+info.exit_code+')');
  $('btnStart').disabled=false; $('btnStop').disabled=true;
  if(timer){ clearInterval(timer); timer=null; }
  $('runMeta').textContent= ok ? '耗时 '+((Date.now()-startedAt)/1000).toFixed(0)+' s'
    : '退出码 '+info.exit_code;
  refreshCases(info.case_id);
}

async function stopRun(){
  if(!runId) return;
  await fetch('/api/stop',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({run_id:runId})});
  toast('已发送停止请求');
}

function setStatus(cls,text){
  const b=$('badge'); b.className='badge '+(cls==='running'?'run':cls==='ok'?'ok':cls==='fail'?'fail':'');
  b.textContent=text;
}

async function probe(){
  const base=$('f_base_url').value.trim().replace(/\/+$/,'');
  if(!base){ toast('先填写服务地址',3000,'err'); return; }
  toast('正在测试连接…',3000,'info');
  try{
    const r=await fetch('/api/probe',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({base_url:base,api_key:$('f_api_key').value.trim()})});
    const j=await r.json();
    if(j.ok){
      renderModels(j.models||[]);
      $('modelList').classList.add('on');
      if(!$('f_model').value && j.models.length) $('f_model').value=j.models[0];
      $('modelHint').textContent='连接成功 · 服务端返回 '+(j.models||[]).length+' 个模型';
      toast('连接成功：'+(j.models.join(', ')||'服务端未返回模型列表'),7000,'ok');
      rememberServer();
    }else{
      $('modelHint').textContent='';
      toast('连接失败：'+(j.error||'未知错误'),8000,'err');
    }
  }catch(e){ toast('连接失败：'+e,8000,'err'); }
}

/* ---------- 历史服务 ---------- */
let servers=[];

async function loadServers(){
  try{
    const r=await fetch('/api/servers');
    const j=await r.json();
    servers=j.servers||[];
    const sel=$('serverSel');
    if(!servers.length){
      sel.innerHTML='<option value="">— 暂无记录 —</option>';
      return;
    }
    sel.innerHTML='<option value="">— 选择历史服务 —</option>'+servers.map(s=>
      '<option value="'+esc(s.base_url)+'">'+esc(s.base_url)+
      (s.model?' · '+esc(s.model):'')+'</option>').join('');
    const cur=$('f_base_url').value.trim().replace(/\/+$/,'');
    const hit=servers.find(s=>s.base_url.replace(/\/+$/,'')===cur);
    if(hit) sel.value=hit.base_url;
  }catch(e){ /* 忽略 */ }
}

function applyServer(base){
  const s=servers.find(x=>x.base_url===base);
  if(!s) return;
  $('f_base_url').value=s.base_url;
  $('f_api_key').value=s.api_key||'';
  if(s.model) $('f_model').value=s.model;
  modelsFetchedFor='';
  modelCache=[];
  $('modelHint').textContent='';
  $('modelList').classList.remove('on');
  toast('已载入历史服务：'+s.base_url,3000,'info');
}

async function rememberServer(){
  const base=$('f_base_url').value.trim().replace(/\/+$/,'');
  if(!/^https?:\/\//i.test(base)) return;
  try{
    const r=await fetch('/api/servers',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'save',entry:{
        base_url:base,
        api_key:$('f_api_key').value.trim(),
        model:$('f_model').value.trim()}})});
    const j=await r.json();
    if(r.ok){ servers=j.servers||[]; await loadServers(); }
  }catch(e){ /* 忽略 */ }
}

async function deleteServer(){
  const base=$('serverSel').value;
  if(!base){ toast('先在下拉列表里选中要删除的记录',3500,'err'); return; }
  try{
    const r=await fetch('/api/servers',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'delete',base_url:base})});
    const j=await r.json();
    servers=j.servers||[];
    await loadServers();
    toast('已删除记录：'+base,3500,'ok');
  }catch(e){ toast('删除失败：'+e,5000,'err'); }
}

/* ---------- 模型下拉 ---------- */
let modelsFetchedFor='';
let modelCache=[];

function renderModels(list){
  modelCache=list;
  const box=$('modelList');
  if(!list.length){
    box.innerHTML='<div class="model-item"><span class="tip">服务端没有返回模型</span></div>';
    return;
  }
  box.innerHTML=list.map(m=>'<div class="model-item" data-v="'+esc(m)+'">'+esc(m)+'</div>').join('');
  [...box.querySelectorAll('.model-item')].forEach(el=>{
    el.onclick=(e)=>{ e.stopPropagation(); $('f_model').value=el.dataset.v;
      box.classList.remove('on'); };
  });
}

async function fetchModels(force){
  const base=$('f_base_url').value.trim().replace(/\/+$/,'');
  if(!base){ $('modelHint').textContent='先填写服务地址'; return; }
  const sig=base+'|'+$('f_api_key').value.trim();
  if(!force && sig===modelsFetchedFor && modelCache.length){
    $('modelList').classList.add('on'); return;
  }
  $('modelHint').textContent='正在拉取模型列表…';
  try{
    const r=await fetch('/api/probe',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({base_url:base,api_key:$('f_api_key').value.trim()})});
    const j=await r.json();
    if(j.ok){
      modelsFetchedFor=sig;
      renderModels(j.models||[]);
      $('modelHint').textContent='已拉取 '+j.models.length+' 个模型，点击输入框可再次选择';
      $('modelList').classList.add('on');
      if(!$('f_model').value && j.models.length) $('f_model').value=j.models[0];
    }else{
      $('modelHint').textContent='';
      $('modelList').classList.remove('on');
    }
  }catch(e){ $('modelHint').textContent=''; }
}

function onModelFocus(){ fetchModels(false); }

document.addEventListener('click',(e)=>{
  const box=$('modelList');
  if(box && !e.target.closest('.combo')) box.classList.remove('on');
});

/* ---------- 路径选择与工作目录 ---------- */
/* ---------- 页内文件/目录选择器 ---------- */
let picker={mode:'file',target:null,after:null,cur:'',sel:null,parent:'',home:''};

function openPicker(targetId, mode, title, after){
  picker={mode:mode,target:targetId,after:after||null,cur:'',sel:null,parent:'',home:''};
  $('pickTitle').textContent=title||'选择';
  $('pickOk').disabled=true;
  $('pickList').innerHTML='<div class="empty">读取中…</div>';
  $('pickMask').classList.add('on');
  lsGo('');
}

async function lsGo(path){
  try{
    const r=await fetch('/api/ls?path='+encodeURIComponent(path||'')+'&mode='+picker.mode);
    const j=await r.json();
    if(!r.ok){ toast(j.error||'无法打开该目录',5000,'err'); return; }
    picker.cur=j.path||'';
    picker.parent=j.parent||'';
    picker.home=j.home||picker.home;
    picker.sel=null;
    $('pickCrumbs').textContent=picker.cur||'磁盘 / 快捷位置';
    renderPick(j);
  }catch(e){ toast('读取目录失败：'+e,5000,'err'); }
}

function renderPick(j){
  const box=$('pickList'); let h='';
  (j.drives||[]).forEach(d=>{
    h+='<div class="pick-item" data-dir="'+esc(d)+'"><span class="n">'+esc(d)+
       '</span><span class="s">磁盘</span></div>';
  });
  (j.quick||[]).forEach(q=>{
    h+='<div class="pick-item" data-dir="'+esc(q.path)+'"><span class="n">'+esc(q.name)+
       '</span><span class="s">快捷</span></div>';
  });
  if(j.parent){
    h+='<div class="pick-item" data-dir="'+esc(j.parent)+'"><span class="n">..</span>'+
       '<span class="s">上一层</span></div>';
  }
  (j.dirs||[]).forEach(d=>{
    h+='<div class="pick-item" data-dir="'+esc(d.path)+'"><span class="n">'+esc(d.name)+
       '</span><span class="s">文件夹</span></div>';
  });
  if(picker.mode==='file'){
    (j.files||[]).forEach(f=>{
      h+='<div class="pick-item" data-file="'+esc(f.path)+'"><span class="n">'+esc(f.name)+
         '</span><span class="s">'+esc(f.size)+'</span></div>';
    });
  }
  if(!h) h='<div class="empty">此目录为空</div>';
  box.innerHTML=h;
  [...box.querySelectorAll('.pick-item')].forEach(el=>{
    if(el.dataset.dir){
      el.onclick=()=>lsGo(el.dataset.dir);
    }else if(el.dataset.file){
      el.onclick=()=>{
        box.querySelectorAll('.pick-item').forEach(x=>x.classList.remove('sel'));
        el.classList.add('sel');
        picker.sel=el.dataset.file;
        $('pickOk').disabled=false;
      };
      el.ondblclick=()=>{ picker.sel=el.dataset.file; pickConfirm(); };
    }
  });
  $('pickOk').disabled = (picker.mode==='file') ? !picker.sel : false;
  $('pickOk').textContent = picker.mode==='file' ? '选定此文件' : '选择此目录';
}

function pickUp(){ if(picker.cur) lsGo(picker.parent||''); }
function pickHome(){ if(picker.home) lsGo(picker.home); }
function closePicker(){ $('pickMask').classList.remove('on'); }

function pickConfirm(){
  const v = picker.mode==='file' ? picker.sel : picker.cur;
  if(!v){ toast('请先选择一个文件',3000,'err'); return; }
  const cb=picker.after, target=picker.target;
  closePicker();
  if(cb) cb(v);
  else if(target){ $(target).value=v; toast('已选择：'+v,4000,'ok'); }
}

async function loadRoot(){
  try{
    const r=await fetch('/api/config'); const j=await r.json();
    const box=$('rootPath');
    if(j.root){ box.textContent=j.root; box.classList.remove('missing'); }
    else{
      box.textContent='未设置 —— 请点击下方按钮选择 perf-benchmark 目录';
      box.classList.add('missing');
    }
  }catch(e){ $('rootPath').textContent='读取失败'; }
}

function changeRoot(){
  openPicker(null,'dir','选择 perf-benchmark 工作目录（需含 main.py）', async (p)=>{
    try{
      const r=await fetch('/api/root',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({path:p})});
      const j=await r.json();
      if(!r.ok){ toast(j.error||'切换失败',7000,'err'); return; }
      $('rootPath').textContent=j.root;
      $('rootPath').classList.remove('missing');
      toast('工作目录已切换：'+j.root,5000,'ok');
      refreshCases();
    }catch(e){ toast('切换失败：'+e,6000,'err'); }
  });
}

/* ---------- 用例读取与渲染 ---------- */
async function refreshCases(selectId){
  const r=await fetch('/api/cases'); const list=await r.json();
  const sel=$('caseSel');
  if(!list.length){ sel.innerHTML='<option value="">暂无用例</option>';
    $('history').innerHTML='<div class="empty">暂无历史记录</div>'; return; }
  sel.innerHTML=list.map(c=>'<option value="'+esc(c.case_id)+'">'+
    esc((c.model||'未知模型')+' · '+(c.mode||'')+' · '+shortTime(c.ts))+'</option>').join('');
  $('history').innerHTML=list.map(c=>
    '<div class="history-item" data-id="'+esc(c.case_id)+'">'+
      '<div><div class="t">'+esc(c.model||'未知模型')+'</div>'+
      '<div class="m" style="text-align:left">'+esc(c.base_url||'')+'</div></div>'+
      '<div class="m">'+esc(c.mode||'')+' · '+esc(c.backend||'')+' · '+c.batches+' 档<br>'+esc(shortTime(c.ts))+'</div>'+
    '</div>').join('');
  [...$('history').querySelectorAll('.history-item')].forEach(el=>{
    el.onclick=()=>{ $('caseSel').value=el.dataset.id; loadCase(el.dataset.id); };
  });
  const id=selectId||list[0].case_id;
  sel.value=id;
  loadCase(id);
}

function shortTime(ts){
  if(!ts) return '';
  let s=String(ts).trim();
  // 数据库中以 UTC 存储（无时区标记），补 Z 后按本地时区显示
  if(/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(\.\d+)?$/.test(s)){
    const d=new Date(s.replace(' ','T')+'Z');
    if(!isNaN(d)) {
      const p=n=>String(n).padStart(2,'0');
      return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+' '+
        p(d.getHours())+':'+p(d.getMinutes());
    }
  }
  return s.replace('T',' ').slice(0,16);
}

async function loadCase(id){
  if(!id) return;
  currentCase=id;
  const r=await fetch('/api/case?case_id='+encodeURIComponent(id));
  const j=await r.json();
  if(j.error){ toast(j.error); return; }
  currentRows=(j.rows||[]).slice().sort((a,b)=>(Number(a.batch)||0)-(Number(b.batch)||0));
  [...$('history').querySelectorAll('.history-item')].forEach(el=>
    el.classList.toggle('on', el.dataset.id===id));
  renderMeta(j.meta||{});
  renderChips();
  renderChart();
  renderTable();
}

function renderMeta(m){
  $('caseMeta').innerHTML=[
    '模式 '+esc(m.mode||'—'), '模型 '+esc(m.model||'—'), '后端 '+esc(m.backend||'—'),
    'GPU '+esc((m.gpu||'')+' ×'+(m.gpu_num||'?')), '架构 '+esc(m.arch||'—'),
    '地址 '+esc(m.base_url||'—'), '时间 '+esc(shortTime(m.created_at))
  ].map(x=>'<span>'+x+'</span>').join('');
}

function renderChips(){
  $('metricChips').innerHTML=METRICS.map(m=>
    '<span class="chip'+(selected.includes(m.id)?' on':'')+'" data-id="'+m.id+'">'+
    esc(m.label)+'</span>').join('');
  [...$('metricChips').querySelectorAll('.chip')].forEach(el=>{
    el.onclick=()=>{
      const id=el.dataset.id;
      if(selected.includes(id)) selected=selected.filter(x=>x!==id);
      else selected.push(id);
      renderChips(); renderChart();
    };
  });
}

let timeUnit='ms';

function setUnit(u){
  if(u===timeUnit) return;
  timeUnit=u;
  [...$('unitSwitch').querySelectorAll('button')].forEach(b=>
    b.classList.toggle('on', b.dataset.u===u));
  renderChart();
}

function fmtAxis(v){
  const a=Math.abs(v);
  if(!isFinite(v)) return '—';
  if(a===0) return '0';
  if(a>=1000) return (v/1000).toFixed(1)+'k';
  if(a>=100) return v.toFixed(0);
  if(a>=10) return v.toFixed(1);
  if(a>=1) return v.toFixed(2);
  return v.toFixed(3);
}

function fmtShort(v){
  const a=Math.abs(v);
  if(a>=1000) return (v/1000).toFixed(1)+'k';
  if(a>=100) return v.toFixed(0);
  if(a>=10) return v.toFixed(1);
  return v.toFixed(2);
}

function renderChart(){
  const box=$('chartWrap');
  if(!currentRows.length){ box.innerHTML='<div class="empty">暂无数据</div>'; return; }
  if(!selected.length){ box.innerHTML='<div class="empty">选择至少一个指标</div>'; return; }

  const isSec = timeUnit==='s';
  const W=940,H=400,padL=86,padR=96,padT=30,padB=58;
  const n=currentRows.length;
  const xs=currentRows.map((_,i)=>padL+(W-padL-padR)*(n===1?0.5:i/(n-1)));
  const ms=selected.map(id=>METRICS.find(m=>m.id===id)).filter(m=>m.axis==='L');
  const rs=selected.map(id=>METRICS.find(m=>m.id===id)).filter(m=>m.axis==='R');

  // 延迟类指标按当前单位换算（秒/毫秒）
  const conv=(m,v)=> (m.axis==='L' && isSec) ? (Number(v)||0)/1000 : (Number(v)||0);
  const valOf=(m,r)=>conv(m, r[m.id]);
  const maxOf=(list)=>Math.max(1e-9, ...list.flatMap(m=>currentRows.map(r=>valOf(m,r))));
  const maxL=maxOf(ms), maxR=maxOf(rs);
  const plotH=H-padT-padB;
  const yL=v=>H-padB-plotH*((Number(v)||0)/maxL);
  const yR=v=>H-padB-plotH*((Number(v)||0)/maxR);

  let s='<svg class="chart" viewBox="0 0 '+W+' '+H+'" xmlns="http://www.w3.org/2000/svg">';
  for(let i=0;i<=4;i++){
    const y=padT+plotH*i/4;
    s+='<line x1="'+padL+'" y1="'+y+'" x2="'+(W-padR)+'" y2="'+y+'" stroke="#2a2e35" stroke-width="1"/>';
    if(ms.length) s+='<text x="'+(padL-12)+'" y="'+(y+4)+'" text-anchor="end" fill="#8b939e" font-size="11">'+
      fmtAxis(maxL*(1-i/4))+'</text>';
    if(rs.length) s+='<text x="'+(W-padR+12)+'" y="'+(y+4)+'" fill="#8b939e" font-size="11">'+
      fmtAxis(maxR*(1-i/4))+'</text>';
  }
  if(ms.length) s+='<text x="'+(padL-12)+'" y="'+(padT-12)+'" text-anchor="end" fill="#8b939e" font-size="11">'+
    (isSec?'秒':'毫秒')+'</text>';
  if(rs.length){
    const units=[...new Set(rs.map(m=>m.unit))].join(' / ');
    s+='<text x="'+(W-padR+12)+'" y="'+(padT-12)+'" fill="#8b939e" font-size="11">'+units+'</text>';
  }
  // 并发刻度：点太多时隔点显示，避免挤在一起
  const step=Math.max(1, Math.ceil(n/9));
  currentRows.forEach((r,i)=>{
    if(i%step!==0 && i!==n-1) return;
    s+='<text x="'+xs[i]+'" y="'+(H-padB+22)+'" text-anchor="middle" fill="#8b939e" font-size="11">'+batchLabel(r)+'</text>';
  });
  s+='<text x="'+((padL+W-padR)/2)+'" y="'+(H-16)+'" text-anchor="middle" fill="#8b939e" font-size="11.5">并发数</text>';

  const draw=(m)=>{
    const color=PALETTE[METRICS.findIndex(x=>x.id===m.id)%PALETTE.length];
    const pts=currentRows.map((r,i)=>[xs[i], m.axis==='L'?yL(valOf(m,r)):yR(valOf(m,r))]);
    s+='<polyline fill="none" stroke="'+color+'" stroke-width="2" points="'+pts.map(p=>p.join(',')).join(' ')+'"/>';
    pts.forEach((p,i)=>{
      const r=currentRows[i];
      const v=valOf(m,r);
      const unit=m.axis==='L'?(isSec?' s':' ms'):(' '+m.unit);
      s+='<circle cx="'+p[0]+'" cy="'+p[1]+'" r="3.2" fill="'+color+'"/>';
      s+='<circle cx="'+p[0]+'" cy="'+p[1]+'" r="10" fill="transparent">'+
         '<title>'+m.label+'：'+fmtShort(v)+unit+'（'+batchLabel(r)+'）</title></circle>';
    });
  };
  ms.forEach(draw); rs.forEach(draw);
  s+='</svg>';

  const legend=selected.map(id=>{
    const m=METRICS.find(x=>x.id===id);
    const color=PALETTE[METRICS.findIndex(x=>x.id===id)%PALETTE.length];
    const lastRow=currentRows[n-1];
    const v=valOf(m,lastRow);
    const unit=m.axis==='L'?(isSec?'s':'ms'):m.unit;
    return '<span class="chip on" style="border-color:'+color+';color:'+color+'">'+
      esc(m.label)+' · 末档 '+r0(lastRow.batch)+' 并发 = '+fmtShort(v)+' '+esc(unit)+'</span>';
  }).join('');
  box.innerHTML='<div class="chips">'+legend+'</div>'+s;
}

function r0(v){ return (Number(v)===Math.round(Number(v))) ? String(Math.round(Number(v))) : String(v); }

function batchLabel(row){
  const b=row.batch;
  if(b===null||b===undefined||b==='') return '—';
  return r0(b);
}

function renderTable(){
  if(!currentRows.length){ $('tableWrap').innerHTML=''; return; }
  const head=['并发','请求数','成功','TTFT均值(ms)','TTFT P99(ms)','TPOT均值(ms)','E2EL均值(ms)',
    '输出吞吐(tok/s)','请求吞吐(req/s)','Goodput'];
  let h='<table><thead><tr>'+head.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>';
  currentRows.forEach(r=>{
    const warn=(Number(r.completed)||0)<99.99;
    h+='<tr class="'+(warn?'warn':'')+'">'+
      '<td>'+batchLabel(r)+'</td><td>'+(r.num_prompts||'—')+'</td>'+
      '<td>'+fmt(r.completed,1)+'%</td>'+
      '<td>'+fmt(r.mean_TTFT)+'</td><td>'+fmt(r.P99_TTFT)+'</td>'+
      '<td>'+fmt(r.mean_TPOT,1)+'</td><td>'+fmt(r.mean_E2EL)+'</td>'+
      '<td>'+fmt(r.output_throughput,1)+'</td><td>'+fmt(r.request_throughput,2)+'</td>'+
      '<td>'+fmt(r.goodput_percentage,1)+'%</td></tr>';
  });
  h+='</tbody></table>';
  $('tableWrap').innerHTML=h;
}

/* 启动 */
document.addEventListener('DOMContentLoaded',()=>{
  setLadder(PRESETS.smoke);
  syncModeUI();
  $('a_stop').onchange=()=>{ $('slo_box').style.display = $('a_stop').value==='all'?'none':'block'; };
  $('hostInfo').textContent=location.host;
  $('pickMask').onclick=(e)=>{ if(e.target.id==='pickMask') closePicker(); };
  document.addEventListener('keydown',(e)=>{ if(e.key==='Escape') closePicker(); });
  loadRoot();
  loadServers();
  refreshCases();
});
</script>
</body>
</html>
"""


class RunState:
    def __init__(self, run_id, params):
        self.id = run_id
        self.params = params
        self.lines = []
        self.done = False
        self.exit_code = None
        self.case_id = None
        self.proc = None
        self.started = time.time()
        self.lock = threading.Lock()

    def add(self, line):
        with self.lock:
            self.lines.append(line)

    def snapshot(self, since):
        with self.lock:
            total = len(self.lines)
            lines = self.lines[since:total]
        return lines, total


def _pos_int(v, name):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        raise ValueError(name + " 必须是数字")
    if n <= 0:
        raise ValueError(name + " 必须大于 0")
    return n


def build_args(params):
    required = ["arch", "gpu", "gpu_num", "replicas", "other_params", "backend"]
    meta = params.get("metadata") or {}
    missing = [k for k in required if not str(meta.get(k, "")).strip()]
    if missing:
        raise ValueError("元数据缺少必填项: " + ", ".join(missing))

    mode = (params.get("mode") or "sweep").lower()
    subcmd = "multi-turn" if mode == "multiturn" else "dynamic"

    args = [
        sys.executable, "main.py", subcmd,
        "--base-url", params["base_url"],
        "--api-key", params.get("api_key", ""),
    ]
    if params.get("model"):
        args += ["--model", params["model"]]
    if params.get("dataset_type"):
        args += ["--dataset-type", params["dataset_type"]]
    if params.get("dataset_path"):
        args += ["--dataset-path", params["dataset_path"]]
    if params.get("dataset_type") == "synthetic" and mode != "multiturn":
        if params.get("input_len"):
            args += ["--synthetic-input-len", str(params["input_len"])]
        if params.get("output_len"):
            args += ["--synthetic-output-len", str(params["output_len"])]

    # ---------- 各打流方式的参数 ----------
    if mode in ("sweep", "static"):
        conc = [str(int(x)) for x in params.get("max_concurrency", [])]
        nums = [str(int(x)) for x in params.get("num_prompts", [])]
        if not conc or len(conc) != len(nums):
            raise ValueError("并发数与请求数必须一一对应")
        args += ["--max-concurrency"] + conc
        args += ["--num-prompts"] + nums
        if mode == "static":
            args += ["--input-len", str(_pos_int(params.get("static_input_len"), "固定输入长度"))]
            args += ["--output-len", str(_pos_int(params.get("static_output_len"), "固定输出长度"))]

    elif mode == "openloop":
        rate = params.get("request_rate")
        if rate in (None, ""):
            raise ValueError("恒定速率模式需要填写请求速率")
        try:
            rate_f = float(rate)
        except ValueError:
            raise ValueError("请求速率必须是数字")
        if rate_f <= 0:
            raise ValueError("请求速率必须大于 0")
        args += ["--request-rate", str(rate_f)]
        if params.get("burstiness"):
            args += ["--burstiness", str(float(params["burstiness"]))]
        args += ["--num-prompts", str(_pos_int(params.get("num_prompts_single"), "总请求数"))]
        if params.get("max_duration"):
            args += ["--max-duration", str(_pos_int(params["max_duration"], "最长时长"))]

    elif mode == "timereplay":
        args.append("--use-time-replay")
        if params.get("max_duration"):
            args += ["--max-duration", str(_pos_int(params["max_duration"], "最长重放时长"))]

    elif mode == "peruser":
        args.append("--per-user-replay")
        args += ["--max-concurrency", str(_pos_int(params.get("active_users"), "同时活跃用户数"))]
        if params.get("num_prompts_single"):
            args += ["--num-prompts", str(_pos_int(params["num_prompts_single"], "总请求数"))]

    elif mode == "cycle":
        args.append("--cycle")
        args += ["--cycle-duration", str(_pos_int(params.get("cycle_duration"), "循环总时长"))]
        args += ["--num-prompts", str(_pos_int(params.get("num_prompts_single"), "每轮请求数"))]
        if params.get("max_concurrency_single"):
            args += ["--max-concurrency", str(_pos_int(params["max_concurrency_single"], "并发上限"))]
        if params.get("max_duration"):
            args += ["--max-duration", str(_pos_int(params["max_duration"], "硬超时"))]

    elif mode == "multiturn":
        args += ["--num-clients", str(_pos_int(params.get("num_clients"), "并发客户端数"))]
        if params.get("max_active"):
            args += ["--max-active-conversations", str(_pos_int(params["max_active"], "最大活跃对话数"))]
        if params.get("max_turns"):
            args += ["--max-turns", str(_pos_int(params["max_turns"], "每个对话最大轮数"))]
        if params.get("num_conversations"):
            args += ["--num-conversations", str(_pos_int(params["num_conversations"], "对话数量"))]
        if params.get("conversation_sampling"):
            args += ["--conversation-sampling", params["conversation_sampling"]]
    else:
        raise ValueError("未知的打流方式: " + mode)

    meta_args = ["--metadata"]
    for k in required:
        meta_args.append(f"{k}={meta[k]}")
    args += meta_args

    if params.get("endpoint"):
        args += ["--endpoint", params["endpoint"]]
    if params.get("tokenizer_path"):
        args += ["--tokenizer-path", params["tokenizer_path"]]
    strategy = params.get("stop_strategy") or "all"
    if strategy in ("slo", "acc") and mode in ("sweep", "static"):
        args += ["--stop-strategy", strategy]
        slo = (params.get("stop_slo") or "").split()
        if slo:
            args += ["--stop-slo"] + slo
    if params.get("disable_mysql"):
        args.append("--disable-push-to-mysql")
    if params.get("disable_thinking"):
        args.append("--disable-thinking")
    return args


def start_run(params):
    if not has_tool():
        raise ValueError("尚未选择 perf-benchmark 工作目录，请在页面顶部选择包含 main.py 的目录")
    args = build_args(params)
    run_id = uuid.uuid4().hex[:12]
    state = RunState(run_id, params)
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
    )
    state.proc = proc

    key = (params.get("api_key") or "").strip()

    def reader():
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                if key:
                    line = line.replace(key, "***")
                state.add(line)
                m = CASE_ID_RE.search(line)
                if m:
                    state.case_id = m.group(1)
        finally:
            code = proc.wait()
            with state.lock:
                state.exit_code = code
                state.done = True

    threading.Thread(target=reader, daemon=True).start()
    with RUNS_LOCK:
        RUNS[run_id] = state
    return state


def read_cases():
    merged = []
    for db in result_dbs():
        if not os.path.exists(db):
            continue
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=3)
        except sqlite3.Error:
            continue
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT case_id, model, backend, base_url, dataset_type, mode,
                       COUNT(*) AS batches, MAX(created_at) AS ts
                FROM summary_data
                WHERE case_id IS NOT NULL AND case_id != ''
                GROUP BY case_id
                ORDER BY ts DESC
                LIMIT 50
                """
            ).fetchall()
            merged.extend(dict(r) for r in rows)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    merged.sort(key=lambda c: c.get("ts") or "", reverse=True)
    return merged[:50]


CASE_FIELDS = [
    "batch", "num_prompts", "completed",
    "mean_TTFT", "median_TTFT", "P90_TTFT", "P95_TTFT", "P99_TTFT",
    "mean_TPOT", "P90_TPOT", "P95_TPOT", "P99_TPOT",
    "mean_ITL", "P90_ITL", "P95_ITL", "P99_ITL",
    "mean_E2EL", "P90_E2EL", "P95_E2EL", "P99_E2EL",
    "output_throughput", "total_token_throughput", "request_throughput",
    "mean_prefill_throughput", "mean_decode_throughput",
    "goodput_percentage", "request_goodput",
    "avg_decoded_tokens_per_iter", "spec_acceptance_rate",
]


def read_case(case_id):
    for db in result_dbs():
        if not os.path.exists(db):
            continue
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=3)
        except sqlite3.Error:
            continue
        try:
            conn.row_factory = sqlite3.Row
            cur = conn.execute("SELECT * FROM summary_data WHERE case_id=? ORDER BY batch", (case_id,))
            rows = [dict(r) for r in cur.fetchall()]
            if not rows:
                continue
            meta_row = rows[0]
            meta = {
                k: meta_row.get(k) for k in
                ("model", "backend", "base_url", "arch", "gpu", "gpu_num",
                 "replicas", "dataset_type", "created_at", "mode")
            }
            slim = [{k: r.get(k) for k in CASE_FIELDS if k in r} for r in rows]
            return {"meta": meta, "rows": slim}
        finally:
            conn.close()
    return {"error": "该用例没有落库数据（循环长稳模式只统计请求数，不产出指标表）"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BenchUI/1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self):
        body = HTML_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path

        if path in ("/", "/index.html"):
            self._html()
        elif path == "/api/config":
            self._json({"root": ROOT})
        elif path == "/api/servers":
            self._json({"servers": load_servers()})
        elif path == "/api/cases":
            self._json(read_cases())
        elif path == "/api/case":
            cid = (q.get("case_id") or [""])[0]
            self._json(read_case(cid))
        elif path == "/api/ls":
            p = (q.get("path") or [""])[0]
            mode = (q.get("mode") or ["file"])[0]
            try:
                self._json(list_dir(p, mode))
            except ValueError as e:
                self._json({"error": str(e)}, 400)
            except OSError as e:
                self._json({"error": f"读取目录失败: {e}"}, 500)
        elif path == "/api/logs":
            self.stream_logs(q)
        elif path == "/api/status":
            rid = (q.get("run") or [""])[0]
            with RUNS_LOCK:
                st = RUNS.get(rid)
            if not st:
                self._json({"error": "run not found"}, 404)
                return
            lines, total = st.snapshot(int((q.get("since") or ["0"])[0] or 0))
            self._json({"state": "done" if st.done else "running",
                        "exit_code": st.exit_code, "case_id": st.case_id,
                        "lines": lines, "total": total})
        elif path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        params = self._body()
        if u.path == "/api/run":
            try:
                st = start_run(params)
            except ValueError as e:
                self._json({"error": str(e)}, 400)
                return
            except Exception as e:
                self._json({"error": f"启动失败: {e}"}, 500)
                return
            self._json({"run_id": st.id})
        elif u.path == "/api/servers":
            action = params.get("action", "save")
            try:
                if action == "delete":
                    items = delete_server(params.get("base_url", ""))
                else:
                    items = upsert_server(params.get("entry") or {})
            except ValueError as e:
                self._json({"error": str(e)}, 400)
                return
            self._json({"servers": items})
        elif u.path == "/api/root":
            try:
                root = set_root(params.get("path", ""))
            except ValueError as e:
                self._json({"error": str(e)}, 400)
                return
            self._json({"root": root})
        elif u.path == "/api/stop":
            rid = params.get("run_id", "")
            with RUNS_LOCK:
                st = RUNS.get(rid)
            if not st or not st.proc:
                self._json({"error": "run not found"}, 404)
                return
            try:
                if st.proc.poll() is None:
                    st.proc.terminate()
                    try:
                        st.proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        st.proc.kill()
                st.add("--- 已手动停止 ---")
            except Exception as e:
                self._json({"error": str(e)}, 500)
                return
            self._json({"ok": True})
        elif u.path == "/api/probe":
            base = (params.get("base_url") or "").rstrip("/")
            key = params.get("api_key") or ""
            if not base:
                self._json({"ok": False, "error": "缺少服务地址"}, 400)
                return
            req = urllib.request.Request(base + "/v1/models")
            if key:
                req.add_header("Authorization", "Bearer " + key)
            try:
                with urllib.request.urlopen(req, timeout=6) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                models = [m.get("id") for m in data.get("data", []) if m.get("id")]
                self._json({"ok": True, "models": models})
            except Exception as e:
                self._json({"ok": False, "error": str(e)})
        else:
            self._json({"error": "not found"}, 404)

    def stream_logs(self, q):
        rid = (q.get("run") or [""])[0]
        since = int((q.get("since") or ["0"])[0] or 0)
        with RUNS_LOCK:
            st = RUNS.get(rid)
        if not st:
            self._json({"error": "run not found"}, 404)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        idx = since
        try:
            while True:
                lines, total = st.snapshot(idx)
                for line in lines:
                    payload = json.dumps(line, ensure_ascii=False)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    idx += 1
                if lines:
                    self.wfile.flush()
                if st.done and idx >= total:
                    info = json.dumps({"exit_code": st.exit_code, "case_id": st.case_id})
                    self.wfile.write(f"event: done\ndata: {info}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    break
                if time.time() - st.started > 24 * 3600:
                    self.wfile.write(b"event: done\ndata: {\"exit_code\": null, \"case_id\": null}\n\n")
                    self.wfile.flush()
                    break
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    ap = argparse.ArgumentParser(description="Perf-Benchmark Web UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    opts = ap.parse_args()

    if not has_tool():
        print("[提示] 未自动找到 perf-benchmark 工具目录，启动后请在页面顶部选择工作目录。")

    url = f"http://{opts.host}:{opts.port}"
    print(f"Perf-Benchmark Web UI: {url}")
    print(f"工作目录: {ROOT or '（未设置，启动后在页面中选择）'}")
    print("Ctrl+C 停止服务")
    if opts.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv = ThreadingHTTPServer((opts.host, opts.port), Handler)
    except OSError as e:
        print(f"[ERROR] 端口 {opts.port} 无法监听（可能已被占用）：{e}")
        print("        可换端口启动：python webui/benchui.py --port 8778 --open")
        sys.exit(1)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
