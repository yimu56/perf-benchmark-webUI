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

## 上游修复（一键完成）

网页控制台不修改 perf-benchmark 的源码，但工具本体有三处问题会影响功能完整性。首次使用前运行一次修复程序即可：

```bash
python apply_patches.py
```

Windows 也可双击 `一键修复.bat`。

运行后会弹出目录选择框，选中 perf-benchmark 工具目录（内含 `main.py`）即可。程序会逐项检测、原地修复、并在修改前自动备份为 `*.bak.<时间戳>`。

也可跳过选择框直接指定目录：

```bash
python apply_patches.py --tool-dir "D:\tools\perf-benchmark"
```

| 修复项 | 影响 |
|---|---|
| 流式响应兼容 `: keep-alive` 注释行 | llama.cpp 及部分自建后端会在流中插入该注释，原解析逻辑直接 `json.loads`，导致预热即失败 |
| 无并发档位模式的 Excel 导出保护 | 恒定速率、时间回放等模式导出 Excel 时因目标列全空触发 pandas 异常，进程以非零码退出 |
| 循环长稳模式的并发数类型修正 | 并发数按 float 传给 worker 数量，抛出 `TypeError` 无法启动 |

**行为说明**

- 可重复运行：已修复的项显示「无需改动」，不会重复改动；
- 三个修复互相独立，某项不适用时其余项仍会正常处理；
- 不需要 Git，也不需要联网；
- 修复后若控制台正在运行，重启即可生效。

提示「未匹配」说明工具版本与预期不同，程序不会做任何改动。此时可参考 `patches/` 目录中的补丁文件手工修改，或联系维护者补充适配。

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
├── apply_patches.py    # 上游修复一键脚本
├── 启动控制台.bat        # Windows 启动脚本
├── 一键修复.bat          # 上游修复入口（双击运行）
├── patches/            # 修补逻辑对应的 diff 文件，供审阅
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
