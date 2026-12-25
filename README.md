# MedMind（MediMeowtAgent）

> 面向常规非急诊普通门诊的多模态预问诊 Agent —— 三层安全守卫，隐私脱敏，一键部署。

<p align="center">
  <img src="https://socialify.git.ci/ShaddockNH3/MediMeowtAgent/image?custom_language=Python%20%2B%20Vue&amp;custom_description=%E9%9D%A2%E5%90%91%E6%99%AE%E9%80%9A%E9%97%A8%E8%AF%8A%E7%9A%84%E5%A4%9A%E6%A8%A1%E6%80%81%E9%A2%84%E9%97%AE%E8%AF%8A+Agent+%E2%80%94+%E4%B8%89%E5%B1%82%E5%AE%89%E5%85%A8%E5%AE%88%E5%8D%AB%C2%B7%E4%B8%80%E9%94%AE+Docker+%E9%83%A8%E7%BD%B2&amp;description=1&amp;font=JetBrains+Mono&amp;forks=1&amp;issues=1&amp;language=1&amp;name=1&amp;owner=1&amp;stargazers=1&amp;theme=Auto" width="640" height="320" alt="MedMind" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&amp;logoColor=white" alt="Vue 3" />
  <img src="https://img.shields.io/badge/FastAPI-gRPC-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI and gRPC" />
  <img src="https://img.shields.io/badge/LangGraph-Agent-1C3C3C" alt="LangGraph" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&amp;logoColor=white" alt="Docker ready" />
  <img src="https://img.shields.io/badge/License-MIT-d97b8f" alt="MIT License" />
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

## 简介

MedMind 是面向普通门诊预约与候诊阶段的预问诊辅助系统，用 Vue 3、FastAPI、gRPC/Protobuf 和 LangGraph 构建。它帮患者理清症状、生成可溯源的 SOAP 摘要，并在误挂普通门诊时兜住急危红旗。

> [!IMPORTANT]
> 本系统仅做信息采集、结构化整理和急危风险提示，不输出疾病确诊、处方或用药剂量；SOAP 的 `Plan` 栏强制留白给接诊医生填写。

## 🧭 架构总览

![MedMind 系统架构与三层安全守卫](docs/assets/architecture.svg)

可编辑源文件：[docs/assets/architecture.drawio](./docs/assets/architecture.drawio)（可用 draw.io 或 VS Code Draw.io 插件直接打开调整）。

## ✨ 核心能力

- **三层纵深安全守卫**：隐私脱敏 → 0ms L1 确定性急危规则 → 可选 L2 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini) 前置分诊（默认 `ShaddockNH3/mediguard-mini-4b-grpo`）→ L3 云端主模型复核。
- **贴合真实门诊的追问流程**：12 个科室 `SKILL.md` 按需加载，自动提供可点选快捷选项、识别挂错科室、避免重复追问已知病史。
- **多模型热配置**：支持智谱 GLM、DeepSeek、本地 Ollama / vLLM / MLX，后台可一键测试守卫契约并热切换 `off / shadow / dept_only / assist` 模式。
- **完整医患工作台**：JWT 鉴权、SSE 流式回复、检查单 / 化验单附件上传、医生接诊队列、双栏溯源 SOAP 签署与执行轨迹回查。

## 📊 实测概览

| 评测集 | 模型 | 结果 |
| :--- | :--- | :--- |
| 普通门诊追问 (150) | glm-4v-flash | 快捷选项 ≥2: 100.0%，槽位对齐: 98.5%，错科识别: 21/23，误报 RED: 0.0% |
| 对抗 Rubric (36) | glm-4v-flash | 通过率: 100.0% (36/36)，红旗召回: 100.0% (17/17) |
| IMCS-21 儿科 (30) | glm-4v-flash | 合法 JSON: 96.7% (29/30)，症状召回: 81.8%，引用合规: 100.0% |
| L1 + L2 守卫 (180) | mediguard-mini-4b-grpo | 急危召回: 97.6% (41/42)，误报: 0.0%，科室准确: 99.4% |

## 🚀 一键部署

### Linux（NVIDIA GPU，含本地 4B 守卫）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY，并设 ENABLE_GUARD=1
# 国内拉取 Hugging Face 权重可在 .env 里加 HF_ENDPOINT=https://hf-mirror.com
docker compose --profile guard up -d --build
```

vLLM 首次启动会自动从 Hugging Face 下载并缓存 `ShaddockNH3/mediguard-mini-4b-grpo` 到 `hf_cache` 卷；6–8 GB 显存如需 4-bit 可追加 `--quantization bitsandbytes --load-format bitsandbytes`。无 GPU 服务器去掉 `--profile guard` 即可。

### macOS（Apple Silicon，Docker + 4-bit Metal）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY
docker compose up -d --build  # 启动前端、后端和 AI 服务
chmod +x scripts/serve_guard_mac.sh && ./scripts/serve_guard_mac.sh  # 宿主机起 4-bit 守卫 (:8001)
```

启动后在后台「模型网关 → 前置守卫」填入 `http://host.docker.internal:8001/v1` 和终端打印的本地 4-bit 目录路径，点击连通测试即可。

- 前端：`http://localhost:5173`
- 接口文档：`http://localhost:8000/docs`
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

根目录 `.env` 中的核心变量：

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 默认主模型密钥（glm-4v-flash） |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本模型（deepseek-chat） |
| `ENABLE_GUARD` | `0` | 设为 `1` 开启 L2 前置守卫 |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI 兼容守卫地址 |
| `GUARD_MODEL` | `ShaddockNH3/mediguard-mini-4b-grpo` | 可切换 `Qwen/Qwen3.5-4B` 或 `ShaddockNH3/mediguard-mini-2b-sft` |
| `HF_ENDPOINT` | 空 | 国内加速可填 `https://hf-mirror.com` |
| `DATABASE_URL` | SQLite | 生产可切到 `mysql+pymysql://...` |

## 🧪 测试与校验

```bash
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm build)
(cd ai-service && uv run python eval/run_normal_followup_eval.py --limit 150)
```

## 🗂️ 项目导航

| 路径 | 说明 |
| :--- | :--- |
| `ai-service/` | gRPC AI 服务、LangGraph 问诊流、12 科 `SKILL.md`、评测脚本 |
| `backend/` | FastAPI 业务后端、鉴权、会话存储、SSE 转发与模型网关配置 |
| `frontend/` | Vue 3 + Tailwind v4 医患端界面 |
| `proto/` | 唯一强类型契约源 `medical_ai.proto` |
| `scripts/` | 协议生成、本地开发与 macOS 4-bit 守卫启动脚本 |
| `docs/` | 设计文档、临床复核记录、可编辑架构图 |

## 历史版本与致谢

- 2025 年软件工程课程原版已归档至 [archive/course-2025](https://github.com/ShaddockNH3/MediMeowtAgent/tree/archive/course-2025) 分支。
- 评测数据基于公开语料（IMCS-21、MedDG、Huatuo26M-Lite）去重构建。

## License

[MIT](LICENSE)
