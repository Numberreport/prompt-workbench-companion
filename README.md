# 提示词工作台本机伴侣

面向 `prompt-workbench` 远程网页模式的轻量托盘客户端，让用户无需装 Python、装 ffmpeg 或敲命令行，打开网页即连本机媒体代理，并可一键配置智能体 MCP 与 Skill。

## 职责

驻留系统托盘并自动守护内置本机媒体代理（`127.0.0.1:18793`）与静态 `ffmpeg`/`ffprobe`，提供开机自启、产物目录设置、智能体一键配置与跨平台打包交付能力。

## 输入

```interfaces
[
  {
    "name": "user_action",
    "description": "用户托盘点击、开机自启、产物目录选择或一键配置智能体指令"
  },
  {
    "name": "build_request",
    "description": "开发者或 CI 发起的同步代理源码、收集静态 ffmpeg 与构建安装包指令"
  }
]
```

## 输出

```interfaces
[
  {
    "name": "local_agent_endpoint",
    "description": "持续在线的本机媒体代理服务（127.0.0.1:18793，含 ffmpeg/ffprobe 能力）与运行状态反馈"
  },
  {
    "name": "agent_setup_result",
    "description": "目标智能体客户端的 MCP 配置写入结果或可导入配置片段与 Skill 目录"
  },
  {
    "name": "release_artifact",
    "description": "macOS 与 Windows 平台的轻量伴侣安装包与版本清单"
  }
]
```

## 处理流程

项目规则与对话触发见 [AGENTS.md](AGENTS.md)。业务模块平铺在 `modules/` 下：

- [本机代理守护](modules/agent_supervisor/README.md)：启动内置 `local-artifact-sync` 与 `ffmpeg`，探测端口与健康状态，异常自动重启并记录日志。
- [托盘应用](modules/tray_app/README.md)：提供托盘菜单、单实例锁、开机自启、产物目录切换与退出清理。
- [智能体一键配置](modules/mcp_setup/README.md)：校验租户令牌、拉取 `/prompt-workbench-web.zip`，自动写入 Antigravity/Cursor/Codex，并为豆包工作、DeepSeek Harness 导出可导入配置。
- [打包与发布](modules/release_packager/README.md)：从 `prompt-workbench` 主仓拉取唯一源代理脚本并组装各平台静态 `ffmpeg` 与安装包。

内置辅助模块：[项目自检](modules/project_check/README.md)、[流程引导](modules/workflow_guidance/README.md)、[框架反馈](modules/framework_feedback/README.md)。

## 没完成时

端口被未知进程占用、代理脚本源缺失、目标客户端配置文件格式损坏或打包工具缺位时，立即停下并给出明确报错与排查提示，不覆盖用户原有配置，也不交付未验证的安装包。
