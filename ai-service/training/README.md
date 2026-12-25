# MediGuard-Mini 训练与评测管线已拆分

为保持主应用 `MediMeowtAgent` 与微调实验解耦，原训练脚手架、Colab 笔记本、打包脚本及离线评测工具已迁移至独立仓库：

- 独立仓库：[ShaddockNH3/MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini)
- 默认模型别名：`mediguard-mini-2b`（Qwen3.5-2B SFT + GRPO，须搭配 L1 硬规则与 L3 云端复核使用）
- 独立部署：在主项目根目录使用 `docker compose --profile guard up -d` 启动可选 Sidecar（默认端口 `8001`），或在管理后台「模型服务商配置 → 前置安全守卫」中按需热切换 `关闭 / 影子观测 / 仅错科提示 / 协同防御`。

离线基准评测（`ai-service/eval/`）与本地契约测试（`ai-service/tests/`）仍保留在本仓库，用于回归验证主链路回接。
