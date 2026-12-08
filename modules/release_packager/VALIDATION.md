# 检查标准

- 能从主仓定位并组装最新 `local-artifact-sync.py`（含同级 `local_channels.py`），不复制滞留在仓库源码中。
- macOS 构建产物为标准 `.app` Bundle，包含完整 `Info.plist`、可执行二进制与内置代理脚本。
- 构建完成后自动校验关键文件存在且可执行。
