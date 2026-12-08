# 智能体一键配置

面向远程工作台 MCP 与 Skill 的一键配置模块，免去用户手动下载解压与拼接 JSON 的步骤。

## 职责

校验远程工作台地址与租户令牌，下载并解压通用 Skill 包（`/prompt-workbench-web.zip`），按目标客户端分级完成配置：对 Antigravity、Cursor、Codex 自动备份并合并写入 MCP 与 Skill；对豆包工作、DeepSeek Harness 导出可直接粘贴的 MCP 片段并打开已解压的 Skill 目录。

## 输入

```interfaces
[
  {
    "name": "setup_request",
    "description": "服务器地址、租户令牌、目标客户端列表及可选自定义路径"
  }
]
```

## 输出

```interfaces
[
  {
    "name": "setup_result",
    "description": "各客户端的配置写入状态、原文件备份路径、已安装 Skill 路径或导出配置片段"
  }
]
```

## 处理流程

1. 校验服务器地址格式与令牌非空，按需探测远端 `/health` 确认服务可达。
2. 下载 `/prompt-workbench-web.zip` 到临时目录并安全解压（防范路径穿越）。
3. 对支持自动写入的客户端（Antigravity、Cursor、Codex）：定位配置文件，存在时先生成带时间戳的备份，再解析合并目标 MCP 条目（绝不覆盖其他无关配置），并同步复制 Skill 目录。
4. 对暂未确认本地配置落盘格式的客户端（豆包工作、DeepSeek Harness）：在导出目录生成对应 MCP JSON 片段与已解压 Skill 目录，供用户一键复制/导入。

## 没完成时

目标配置文件无法解析为合法 JSON/TOML、网络下载失败或 ZIP 包含非法路径时，立即中止该客户端写入，保留原文件不变并给出具体报错。
