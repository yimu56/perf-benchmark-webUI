#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""perf-benchmark 上游修复一键应用

针对 perf-benchmark 工具本体的三处已知问题做原地修复，
使 Web 控制台的恒定速率、循环长稳、llama.cpp 后端等功能正常工作。

用法：
    python apply_patches.py                          # 弹出目录选择框
    python apply_patches.py --tool-dir D:\\tools\\perf-benchmark
    python apply_patches.py --tool-dir ... --yes     # 不询问，直接修

特性：
    - 自动识别已修复的文件，可重复运行
    - 修改前自动备份为 *.bak.<时间戳>
    - 目标文件版本不符时不做任何改动，仅报告
"""

import argparse
import os
import shutil
import sys
import time

FIXES = [
    {
        "name": "流式响应兼容 keep-alive 注释行",
        "file": os.path.join("benchmark", "request_func", "openai_chat.py"),
        "marker": "startswith(b':')",
        "old": "b': ping - ' in chunk_bytes:",
        "new": "b': ping - ' in chunk_bytes or chunk_bytes.strip().startswith(b':'):",
        "note": "llama.cpp 等后端会在流式响应中插入 ': keep-alive'，缺少此修复会导致预热即失败",
    },
    {
        "name": "无并发档位模式的 Excel 导出保护",
        "file": os.path.join("benchmark", "utils", "saver.py"),
        "marker": "filtered_df[target].isna().all()",
        "old": "        filtered_df = df[filter_mask]\n"
               "        max_indices = filtered_df.groupby(group_by)[target].idxmax()",
        "new": "        filtered_df = df[filter_mask]\n"
               "        # 恒定速率 / 时间回放等模式没有“并发档位”，目标列可能全为 NA，\n"
               "        # 此时 idxmax 会抛 \"all NA values in a group\"，直接标记为空结果\n"
               "        if filtered_df.empty or filtered_df[target].isna().all():\n"
               "            df[tmp_col] = 0\n"
               "            return df\n"
               "        max_indices = filtered_df.groupby(group_by)[target].idxmax()",
        "note": "恒定速率、时间回放等模式没有并发档位，导出 Excel 时会因全空值报错并以非零码退出",
    },
    {
        "name": "循环长稳模式的并发数类型修正",
        "file": os.path.join("benchmark", "runner", "dynamic.py"),
        "marker": "int(cycle_max_concurrency)",
        "old": "        if cycle_max_concurrency == float('inf'):\n"
               "            cycle_max_concurrency = None\n"
               "        duration = self.conf.dynamic_test.cycle_duration",
        "new": "        if cycle_max_concurrency == float('inf'):\n"
               "            cycle_max_concurrency = None\n"
               "        elif cycle_max_concurrency is not None:\n"
               "            # max-concurrency 解析为 float 列表，worker 数必须是整数\n"
               "            cycle_max_concurrency = max(1, int(cycle_max_concurrency))\n"
               "        duration = self.conf.dynamic_test.cycle_duration",
        "note": "并发数按 float 传入 worker 数量，触发 TypeError 无法启动",
    },
]


def choose_dir():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="选择 perf-benchmark 工具目录（含 main.py）")
        root.destroy()
        return path
    except Exception:
        try:
            return input("请输入 perf-benchmark 工具目录的完整路径: ").strip().strip('"')
        except EOFError:
            return ""


def read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8")
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), crlf


def write_text(path, text, crlf):
    if crlf:
        text = text.replace("\n", "\r\n")
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def backup(path):
    stamp = time.strftime("%Y%m%d%H%M%S")
    dst = path + ".bak." + stamp
    shutil.copy2(path, dst)
    return dst


def apply_one(root, fix):
    path = os.path.join(root, fix["file"])
    if not os.path.exists(path):
        return "missing_file", "文件不存在，工具版本可能不同"

    text, crlf = read_text(path)
    if fix["marker"] in text:
        return "done", "已修复，跳过"

    if fix["old"] not in text:
        return "no_match", "未找到目标代码，工具版本可能不同"

    new_text = text.replace(fix["old"], fix["new"], 1)
    bak = backup(path)
    write_text(path, new_text, crlf)
    return "fixed", "已修复（备份：%s）" % os.path.basename(bak)


def main():
    ap = argparse.ArgumentParser(description="perf-benchmark 上游修复一键应用")
    ap.add_argument("--tool-dir", help="perf-benchmark 工具目录（含 main.py）")
    ap.add_argument("--yes", action="store_true", help="不询问，直接修复")
    opts = ap.parse_args()

    root = (opts.tool_dir or "").strip().strip('"')
    if not root:
        print("请选择 perf-benchmark 工具目录（内含 main.py）")
        root = choose_dir()
    if not root:
        print("\n[中止] 未选择目录")
        return 2

    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(root):
        print("\n[中止] 目录不存在: %s" % root)
        return 2
    if not os.path.exists(os.path.join(root, "main.py")):
        print("\n[中止] 该目录下没有 main.py，请选择 perf-benchmark 根目录")
        print("       当前选择: %s" % root)
        return 2

    print("\n工具目录: %s" % root)
    print("准备修复 3 处上游问题：")
    for i, fix in enumerate(FIXES, 1):
        print("  %d. %s" % (i, fix["name"]))
    if not opts.yes:
        try:
            answer = input("\n继续？修改前会自动备份 [Y/n]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("", "y", "yes"):
            print("[中止] 未做任何修改")
            return 1

    print("\n开始处理 ...\n")
    results = []
    for fix in FIXES:
        status, detail = apply_one(root, fix)
        results.append((fix, status, detail))
        label = {
            "fixed": "[已修复]",
            "done": "[无需改动]",
            "no_match": "[未匹配]",
            "missing_file": "[缺文件]",
        }[status]
        print("%s %s" % (label, fix["file"]))
        print("         %s" % detail)

    fixed = sum(1 for _, s, _ in results if s == "fixed")
    skipped = sum(1 for _, s, _ in results if s == "done")
    failed = [r for r in results if r[1] in ("no_match", "missing_file")]

    print("\n结果：本次修复 %d 处，已是最新 %d 处，未处理 %d 处" % (fixed, skipped, len(failed)))
    if failed:
        print("\n以下项目未能自动修复，需手工处理：")
        for fix, _, detail in failed:
            print("  - %s" % fix["name"])
            print("    文件: %s" % fix["file"])
            print("    原因: %s" % detail)
            print("    影响: %s" % fix["note"])
        return 3

    if fixed:
        print("\n修复完成。若 Web 控制台正在运行，请重启后再使用。")
    else:
        print("\n全部为最新状态，无需操作。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
