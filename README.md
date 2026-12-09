# Perf-Benchmark Web UI

perf-benchmark 的本地网页控制台：在浏览器里配置压测参数、实时查看日志、直接分析各并发档位的性能结果。

本仓库只包含网页控制台部分，**需要配合 perf-benchmark 工具本体使用**（工具本体由深信服科技股份有限公司提供，不在此仓库内）。

## 特性

- **7 种打流方式**：并发扫描、固定长度扫描、恒定速率、时间回放、用户分组回放、循环长稳、多轮对话
- **实时日志**：标准输出经 SSE 推送至页面，错误行标红、阶段行高亮
- **结果可视化**：读取 `results/` 下的 SQLite，绘制「并发 – 延迟 / 吞吐」折线图，附明细表格
- **毫秒 / 秒切换**：延迟类指标可整体换单位查看
- **服务历史**：保存常用的服务地址 / API Key / 模型，下次直接选用
- **零额外依赖**：仅使用 Python 标准库（`http.server` + `subprocess` + `sqlite3`），无需 Flask / FastAPI
- **API Key 脱敏**：日志流中的密钥自动替换为 `***`

## 环境要求

- Python 3.10 及以上
- 可用的 perf-benchmark 工具目录（须包含 `main.py`，并已安装其 `requirements.txt` 依赖）
- 浏览器：Chrome / Edge 等现代浏览器

## 启动

```bash
python benchui.py --open
```

Windows 也可双击 `启动控制台.bat`。

默认监听 `http://127.0.0.1:8777`，仅本机可访问。可选参数：

| 参数 | 说明 |
|---|---|
| `--host` | 监听地址，默认 `127.0.0.1` |
| `--port` | 端口，默认 `8777`，被占用时会提示换端口 |
| `--open` | 启动后自动打开浏览器 |

### 指定 perf-benchmark 目录

首次打开时，页面顶部「工作目录」卡片会显示未设置。点击「选择 perf-benchmark 目录」，选中包含 `main.py` 的目录即可，设置会记入 `.benchui.json`，下次启动沿用。

以下两种情况会自动识别，无需手动选择：

- 本仓库放在工具根目录下的 `webui/` 子目录中（即 `perf-benchmark/webui/benchui.py`）
- 从工具根目录启动（当前目录含 `main.py`）

## 依赖的上游修复

网页控制台本身不修改 perf-benchmark 的源码，但以下三处上游问题会影响功能完整性，`patches/` 目录提供了对应补丁。

| 补丁 | 影响 |
|---|---|
| 0001 | llama.cpp / 部分自建后端会在流式响应中发送 `: keep-alive` 注释行，原解析逻辑直接 `json.loads` 导致预热即失败 |
| 0002 | 恒定速率、时间回放等无并发档位的模式，导出 Excel 时因目标列全为 NA 触发 pandas 异常，进程以非零码退出 |
| 0003 | 循环长稳模式把并发数按 float 传给 worker 数，抛出 `TypeError` 无法启动 |

未应用补丁时，其余模式不受影响。三个补丁互相独立，可按需只应用其中一个。

### 安装步骤

> **先看懂路径，再复制命令**
>
> 下文的 `D:\tools\perf-benchmark` 和 `C:\Users\me\perf-benchmark-webui` **都是示例，任何机器上都不存在**，必须换成本机实际路径：
>
> - `D:\tools\perf-benchmark` → perf-benchmark 工具所在目录（内含 `main.py`）
> - `C:\Users\me\perf-benchmark-webui` → 本仓库所在目录（内含 `patches` 文件夹）
>
> 改法：在资源管理器里打开目标文件夹，按 `Ctrl+L` 让地址栏变成完整路径，复制后替换示例值。原样粘贴示例路径会报 `No such file or directory`。

**前置条件**

- 已安装 Git，终端执行 `git --version` 有版本号输出
- 已拿到 perf-benchmark 工具目录（目录内可见 `main.py` 与 `benchmark/` 文件夹）
- 工具目录**不需要**是 Git 仓库，普通目录即可

**第 1 步：在同一个命令行窗口里设好两个变量**

补丁里的文件路径是相对的（`a/benchmark/...`），所以必须先 `cd` 到工具根目录，补丁文件则用绝对路径引用。先设变量，后续命令就不必反复粘贴长路径。

命令提示符（cmd）：

```bat
set TOOL=D:\tools\perf-benchmark
set PATCHES=C:\Users\me\perf-benchmark-webui\patches
cd /d "%TOOL%"
```

Git Bash：

```bash
TOOL=/d/tools/perf-benchmark
PATCHES=/c/Users/me/perf-benchmark-webui/patches
cd "$TOOL"
```

Windows 路径在 Git Bash 中写作 `/d/tools/...`（盘符变成 `/d`，反斜杠换成 `/`）。

> 变量只在当前窗口有效，关闭窗口需重新设置。PowerShell 用户可写成 `$TOOL="D:\tools\perf-benchmark"`，引用时用 `$TOOL`。

**第 2 步：确认已站在工具根目录**

```bat
dir main.py
dir benchmark\request_func\openai_chat.py
```

Git Bash 用 `ls main.py`。两个文件都能列出，说明位置正确。

**第 3 步：先干跑检查，不改动任何文件**

```bat
git apply --check "%PATCHES%\0001-openai-chat-skip-sse-comments.patch"
```

| 输出 | 含义 | 下一步 |
|---|---|---|
| 无输出 | 可以正常应用 | 进入第 4 步 |
| `patch does not apply` | 代码已打过补丁，或工具版本不同 | 见「排错」 |
| `No such file or directory` | `%PATCHES%` 路径不对 | 重新核对变量值 |

Git Bash 写法：`git apply --check "$PATCHES/0001-openai-chat-skip-sse-comments.patch"`（斜杠方向不同）。

**第 4 步：应用补丁**

逐个执行：

```bat
git apply "%PATCHES%\0001-openai-chat-skip-sse-comments.patch"
git apply "%PATCHES%\0002-saver-guard-empty-slo-group.patch"
git apply "%PATCHES%\0003-cycle-mode-int-concurrency.patch"
```

或一次应用全部：

```bat
for %f in ("%PATCHES%\*.patch") do git apply "%f"
```

Git Bash：

```bash
for f in "$PATCHES"/*.patch; do git apply "$f"; done
```

> `for %f` 是命令行写法；若写进 `.bat` 文件需改成 `%%f`。

成功时 `git apply` **不输出任何内容**（静默），没有报错即为成功。

**第 5 步：验证是否生效**

```bat
findstr /C:"startswith(b':')" benchmark\request_func\openai_chat.py
findstr /C:"isna().all()" benchmark\utils\saver.py
findstr /C:"int(cycle_max_concurrency)" benchmark\runner\dynamic.py
```

Git Bash 用 `grep -n`。三条各输出一行命中结果，说明三个补丁都已生效。

**第 6 步（可选）：撤销某个补丁**

```bat
git apply -R "%PATCHES%\0001-openai-chat-skip-sse-comments.patch"
```

加 `-R` 反向应用，文件恢复到打补丁之前的状态。

### 排错

**出现 `patch does not apply`**

先判断是「已经打过」还是「版本不一致」：

```bat
git apply -R --check "%PATCHES%\0001-openai-chat-skip-sse-comments.patch"
```

- 无输出 → 补丁**已经应用过**，无需重复操作
- 仍报 `does not apply` → 工具版本与补丁不匹配，改用手工修改（见下）

**出现 `No such file or directory`**

打印变量值确认路径：

```bat
echo %PATCHES%
dir "%PATCHES%"
```

路径需指向含三个 `.patch` 文件的 `patches` 目录，而非仓库根目录。

### 手工修改对照

不使用 Git 时，按下面三处直接改代码，效果与补丁一致。改动前建议备份原文件。

| 补丁 | 文件 | 定位方法 | 修改内容 |
|---|---|---|---|
| 0001 | `benchmark/request_func/openai_chat.py` | 搜索 `b': ping - ' in chunk_bytes` | 行尾冒号前追加 ` or chunk_bytes.strip().startswith(b':')` |
| 0002 | `benchmark/utils/saver.py` | 搜索 `max_indices = filtered_df.groupby(group_by)[target].idxmax()` | 在该行前插入三行空值保护 |
| 0003 | `benchmark/runner/dynamic.py` | 搜索 `cycle_max_concurrency = None` | 在该行后追加两行整数转换 |

0002 插入内容（注意缩进为 8 个空格）：

```python
        if filtered_df.empty or filtered_df[target].isna().all():
            df[tmp_col] = 0
            return df
```

0003 追加内容（与上一行 `if` 同级，构成 `if / elif`）：

```python
        elif cycle_max_concurrency is not None:
            cycle_max_concurrency = max(1, int(cycle_max_concurrency))
```

## 使用流程

1. 填写服务地址（只到端口，工具自动拼接 `/v1/chat/completions`）、API Key，点击输入框拉取模型列表；
2. 选择数据集类型；合成数据需设置输入 / 输出长度，真实数据集则指定路径；
3. 选择打流方式并填写对应参数；
4. 补齐元数据（`arch` / `gpu` / `gpu_num` / `replicas` / `other_params` / `backend`），用于结果归档与横向对比；
5. 点击「开始测试」，右侧查看实时日志；
6. 结束后在「结果分析」中选择用例，查看曲线与明细表。

## 打流方式对照

| 界面选项 | 命令行等价参数 | 适用场景 |
|---|---|---|
| 并发扫描 | `dynamic --max-concurrency … --num-prompts …` | 绘制并发曲线，定位最佳并发点 |
| 固定长度扫描 | `dynamic --input-len …/--output-len …` | 固定报文形态下的容量上限 |
| 恒定速率 | `dynamic --request-rate …` | 模拟真实流量节奏 |
| 时间回放 | `dynamic --use-time-replay` | 按生产请求原始时间间隔重放 |
| 用户分组回放 | `dynamic --per-user-replay` | 多用户并发、单用户串行的会话回放 |
| 循环长稳 | `dynamic --cycle` | 长时间稳定性与内存泄漏验证 |
| 多轮对话 | `multi-turn --num-clients …` | 上下文持续增长时的性能衰减 |

时间回放与用户分组回放要求数据集为 `openai-messages` 格式，分别依赖 `created`、`token_name` 字段。

## 结果读取

控制台读取工具目录下的两个结果库：

- `results/model_performance_dynamic.db`：dynamic 各模式
- `results/model_performance_multi_turn.db`：multi-turn 模式

循环长稳模式只统计请求数，不产出指标表，因此不会出现在用例列表中，具体数字见终端日志。

## 配置与状态文件

```
perf-benchmark-webui/
├── benchui.py          # 服务端 + 内嵌前端（单文件）
├── 启动控制台.bat        # Windows 启动脚本
├── patches/            # 上游修复补丁
├── LICENSE
└── README.md
```

运行时生成、已被 `.gitignore` 排除：

- `.benchui.json`：perf-benchmark 工作目录
- `.servers.json`：历史服务地址、API Key 与模型

## 注意事项

- `.servers.json` 中的 API Key 为明文，仅存放于本机，请勿随包分发或提交。
- 压测子进程的工作目录为所选的 perf-benchmark 根目录，结果写入该目录的 `results/`。
- 关闭控制台窗口即停止服务，压测子进程会一并终止。

## 已知限制

- 只能读取本地 SQLite 结果，不包含 `export` 子命令的多用例对比报告功能（该功能可继续用命令行 `python main.py export …`）。
- 结果列表最多展示最近 50 次用例。

## 许可证

本仓库代码采用 MIT 许可证，版权归 yimu56，详见 [LICENSE](LICENSE)。

perf-benchmark 工具本体（`benchmark/`、`scripts/`、`repository/` 等）由深信服科技股份有限公司开发并持有版权，遵循其原始分发条款；上述 MIT 许可证不覆盖这些内容。
