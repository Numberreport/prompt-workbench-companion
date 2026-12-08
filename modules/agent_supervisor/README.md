# 本机代理守护

负责在用户电脑后台稳定运行 `prompt-workbench` 本机媒体代理（默认 `127.0.0.1:18793`）并注入内置 `ffmpeg`/`ffprobe`。

## 职责

探测端口状态、拉起内置或指定路径的 `local-artifact-sync.py --serve-only`、注入 `ffmpeg`/`ffprobe` 运行环境、持续轮询 `/local/health`、在子进程异常退出时按退避策略重启，并在伴侣退出时干净关闭子进程。

## 输入

```interfaces
[
  {
    "name": "control_command",
    "description": "启动、重启、停止或切换产物目录后的重载指令"
  }
]
```

## 输出

```interfaces
[
  {
    "name": "agent_status",
    "description": "代理在线状态、监听端口、ffmpeg/ffprobe 就绪标志与最近错误摘要"
  },
  {
    "name": "local_agent_endpoint",
    "description": "本机回环地址上持续可用的媒体代理 HTTP 服务（127.0.0.1:18793）"
  }
]
```

## 处理流程

1. 读取本机代理配置（与 `local-artifact-sync.py` 共用路径，macOS 为 `~/Library/Application Support/prompt-workbench-local-sync/config.json`，支持产物目录与端口设置）。
2. 先探测目标端口的 `/local/health`：若已有兼容的本机代理在线，复用并标记为外部运行，不强行抢占。
3. 定位代理可执行程序（打包 sidecar 或主仓 `local-artifact-sync.py`）与内置 `ffmpeg`/`ffprobe` 目录，拼入 `PATH` 后以 `--serve-only --port <port> --dir <artifact_dir>` 拉起子进程。
4. 轮询健康检查，记录滚动日志到应用支持目录；若子进程非正常退出，按指数退避重启（上限内重试，超限后上报异常）。
5. 收到停止指令或伴侣退出时，发送终止信号并在超时后强杀自建子进程。

## 没完成时

代理源码/二进制缺失、端口被非本机代理进程占用、或连续重启仍无法通过 `/local/health` 时，停止重试并向托盘上报明确错误和日志路径。
