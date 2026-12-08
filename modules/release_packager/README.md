# 打包与发布

将 `prompt-workbench` 主仓唯一源代理脚本、各平台静态 `ffmpeg`/`ffprobe` 与托盘应用组装为可分发安装包。

## 职责

从 `prompt-workbench` 主仓同步 `local-artifact-sync.py` 与 `local_channels.py`（不反向修改主仓），检查或收集静态 `ffmpeg`/`ffprobe`，编译托盘应用并打包为 macOS `.app`/`.dmg`（及后续 Windows 安装包），生成版本与校验和清单。

## 输入

```interfaces
[
  {
    "name": "build_request",
    "description": "目标平台、版本号、主仓代理脚本路径及可选静态 ffmpeg 目录"
  }
]
```

## 输出

```interfaces
[
  {
    "name": "release_artifact",
    "description": "构建好的安装包路径、内置组件版本清单与 SHA-256 校验信息"
  }
]
```

## 处理流程

1. 校验主仓 `local-artifact-sync.py` 存在且可编译（`py_compile`），复制到构建工作区，不提交到本仓库源码树。
2. 定位并校验本机或指定目录的 `ffmpeg`/`ffprobe` 二进制，打入应用包资源目录。
3. 调用平台构建脚本（macOS 编译 `CompanionApp.swift` 并组装 `.app` Bundle 含 `Info.plist`）。
4. 生成构建清单（版本号、代理版本、ffmpeg 版本与校验和）输出到 `dist/`（不入库）。

## 没完成时

主仓代理脚本缺失、编译器不可用或资源组装失败时，中止打包并清理半成品，不输出损坏的安装包。
