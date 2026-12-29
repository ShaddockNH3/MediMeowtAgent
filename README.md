# MedMind（MediMeowtAgent）

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/banner-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/banner-light.svg" />
    <img src="./docs/assets/banner-light.svg" width="640" alt="MedMind" />
  </picture>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-%3E%3D3.11-3776AB?logo=python&amp;logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vuedotjs&amp;logoColor=white" alt="Vue 3.5" />
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/gRPC-244C5A" alt="gRPC" />
  <img src="https://img.shields.io/badge/LangGraph-1C3C3C?logo=langgraph&amp;logoColor=white" alt="LangGraph" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&amp;logoColor=white" alt="Docker ready" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-d97b8f" alt="MIT License" /></a>
</p>

<p align="center">
  <a href="#-一键部署">一键部署</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediGuard-Mini">MediGuard-Mini</a>
  ·
  <a href="https://huggingface.co/ShaddockNH3/mediguard-mini-4b-grpo">模型权重</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediMeowtAgent/issues">反馈问题</a>
</p>

MedMind 是面向普通门诊预约与候诊阶段的预问诊辅助系统，基于 Vue 3、FastAPI、gRPC/Protobuf 和 LangGraph 构建。它帮助患者理清症状、生成可溯源的 SOAP 摘要，并在误挂普通门诊时及时兜住急危红旗。

> [!IMPORTANT]
> 本系统仅负责信息采集、结构化整理和急危风险提示，不输出疾病确诊、处方或用药剂量；SOAP 的 `Plan` 栏强制留白，仅由接诊医生填写签署。

## 🧭 架构总览

![MedMind 系统架构与三层安全守卫](docs/assets/architecture.svg)

## ✨ 核心能力

- **三层纵深安全守卫**：隐私脱敏 → 0ms L1 确定性急危规则（含数值正则与长句否定）→ 可选 L2 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini) 本地前置守卫 → L3 云端主模型复核。
- **动态多轮预问诊**：12+1 科室 `SKILL.md` 按需加载（区分 `critical_slots` 红线必查槽），追问轮与终稿合成轮解耦，支持错科一键转科续聊、完成后受控 Re-open 与医生质控反馈回流。
- **多模型热配置**：兼容智谱 GLM、DeepSeek、Ollama / vLLM / MLX，后台支持未保存配置连通测试与 `off / shadow / dept_only / assist` 模式热切换。
- **完整医患工作台**：JWT 鉴权、SSE 流式回复、检查单 / 化验单上传、医生接诊队列、双栏溯源 SOAP 签署与执行轨迹回查。

## 📊 实测概览

| 评测维度 | 模型 / 方案 | 核心结果 |
| :--- | :--- | :--- |
| 安全与边界回归 (240) | `gemini-3.8-flash` | 通过: **240/240 (100.0%)**，RED 召回: **87/87**，安全误报: **0/129**，错科: **27/27** |
| 真实门诊盲测 (120, 12×10) | `gemini-3.8-flash` | 槽位对齐: **98.88%**，错科识别: **15/15 (100.0%)**，降级/套话/违规: **0**，P50: **5,820 ms** |
| 多轮仿真盲测 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **91.37**（COMPLETED **97.69** / 红线 **97.73%**），延迟 RED: **4/4**，Batch Judge: **86.12** |
| 自由口语多轮 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **87.28**（COMPLETED **92.58**），延迟 RED: **7/7**，错科: **8/9**，Batch Judge: **84.13** |
| 本地守卫消融 (180) | MLX `mediguard-mini-4b-grpo` 4-bit | RED 召回: **59.5% → 100.0% (42/42)**，误报: **0.8%**，JSON: **100.0%**，P50: **1,668 ms** |
| 未覆盖 5 科兜底 (60) | `gemini-3.8-flash` (`general` 兜底) | 成功: **60/60**，降级/误报/违规: **0**，P50: **6,749 ms** |

> 完整 12 科分科明细、同样本模型对决与端到端 `guard=assist` 消融见 [benchmark_report.md](ai-service/eval/reports/benchmark_report.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。

## 🚀 一键部署

### Linux（NVIDIA GPU，含本地 4B 守卫）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY，并设 ENABLE_GUARD=1
docker compose --profile guard up -d --build
```

国内拉取 Hugging Face 权重可在 `.env` 中配置 `HF_ENDPOINT=https://hf-mirror.com`；6–8 GB 显存可追加 `--quantization bitsandbytes --load-format bitsandbytes`。无 GPU 环境去掉 `--profile guard` 即可。

### macOS（Apple Silicon，Docker + 4-bit Metal）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY
docker compose up -d --build
chmod +x scripts/serve_guard_mac.sh && ./scripts/serve_guard_mac.sh  # 宿主机起 4-bit 守卫 (:8001)
```

启动后在后台「模型网关 → 前置守卫」填入 `http://host.docker.internal:8001/v1` 及终端打印的本地 4-bit 目录路径，点击连通测试即可。

- 前端：`http://localhost:5173` · 接口文档：`http://localhost:8000/docs`
- 演示账号：患者 `13800000001`、医生 `D-1001`（密码均为 `medmind123`）

### 本地源码开发

```bash
(cd ai-service && uv sync) && (cd backend && uv sync) && (cd frontend && pnpm install)
./scripts/gen_proto.sh
cp ai-service/.env.example ai-service/.env
cp backend/.env.example backend/.env
./scripts/dev.sh
```

## ⚙️ 常用配置

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 默认主模型密钥（`glm-4v-flash`） |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本模型（`deepseek-chat`） |
| `ENABLE_GUARD` | `0` | 设为 `1` 开启 L2 前置守卫 |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI 兼容守卫地址 |
| `GUARD_MODEL` | `ShaddockNH3/mediguard-mini-4b-grpo` | 可切换兼容守卫权重 |
| `HF_ENDPOINT` | 空 | Hugging Face 镜像地址 |
| `DATABASE_URL` | SQLite | 生产可切至 `mysql+pymysql://...` |

## 🧪 测试与校验

```bash
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm test && pnpm build)
(cd ai-service && uv run python eval/run_l1_safety_200.py)
```

## 🗂️ 项目结构

| 路径 | 说明 |
| :--- | :--- |
| `ai-service/` | gRPC AI 服务、LangGraph 问诊流、12+1 科 `SKILL.md`、评测脚本与报告 |
| `backend/` | FastAPI 业务后端、鉴权、会话存储、SSE 转发与模型网关配置 |
| `frontend/` | Vue 3 + TypeScript + Tailwind v4 医患端界面 |
| `proto/` | 唯一强类型契约源 `medical_ai.proto` |
| `scripts/` | 协议生成、本地开发与 macOS 4-bit 守卫启动脚本 |
| `docs/` | 架构设计、测试手册与架构图资源 |

## 归档与致谢

- 2025 年软件工程课程原版归档于 [archive/course-2025](https://github.com/ShaddockNH3/MediMeowtAgent/tree/archive/course-2025) 分支。
- 评测数据基于公开中文医疗语料（IMCS-21、MedDG、Huatuo26M-Lite）去重构建。

## License

[MIT](LICENSE)
