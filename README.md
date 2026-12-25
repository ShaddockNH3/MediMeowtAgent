# MedMind（MediMeowtAgent）

面向常规非急诊普通门诊的多模态预问诊辅助系统，使用 Vue 3、FastAPI、gRPC/Protobuf 和 LangGraph 构建。

> 仅用于预问诊信息采集、结构化整理和急危风险提示，不输出疾病确诊、处方或用药剂量；SOAP 的 `Plan` 栏强制留白给接诊医生填写。

```text
前端 (5173) -> FastAPI (8000) -> AI gRPC (50051)
  -> 隐私脱敏 -> L1 规则 (0ms) -> [可选] L2 MediGuard (8001) -> L3 主模型
```

## 一键 Docker 部署

### Linux（NVIDIA GPU，前后端 + AI + 本地 4B 守卫）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY，并设 ENABLE_GUARD=1
# 国内拉取 Hugging Face 权重可在 .env 里加 HF_ENDPOINT=https://hf-mirror.com
docker compose --profile guard up -d --build
```

vLLM 首次启动会自动从 Hugging Face 下载并缓存 `ShaddockNH3/mediguard-mini-4b-grpo` 到 `hf_cache` 卷；6–8 GB 显存如需 4-bit 可给 `vllm` 命令加上 `--quantization bitsandbytes --load-format bitsandbytes`。无 GPU 服务器去掉 `--profile guard` 即可。

### macOS（Apple Silicon，Docker + 原生 4-bit Metal）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY
docker compose up -d --build  # 启动前端、后端和 AI 服务
chmod +x scripts/serve_guard_mac.sh && ./scripts/serve_guard_mac.sh  # 宿主机起 4-bit 守卫 (:8001)
```

启动后在后台「模型网关 -> 前置守卫」填写 `http://host.docker.internal:8001/v1`，模型名称填终端打印的本地 4-bit 目录路径，并点击连通测试。

- 前端：`http://localhost:5173`
- 接口文档：`http://localhost:8000/docs`
- 演示账号：患者 `13800000001`、医生 `D-1001`（密码均为 `medmind123`）

## 本地源码开发

```bash
(cd ai-service && uv sync) && (cd backend && uv sync) && (cd frontend && pnpm install)
./scripts/gen_proto.sh
cp ai-service/.env.example ai-service/.env
cp backend/.env.example backend/.env
./scripts/dev.sh
```

## 常用配置

根目录 `.env` 中的主要变量：

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 默认主模型密钥（glm-4v-flash） |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本模型（deepseek-chat） |
| `ENABLE_GUARD` | `0` | 是否启用 L2 守卫（后台可切 off/shadow/dept_only/assist） |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI 兼容守卫地址 |
| `GUARD_MODEL` | `ShaddockNH3/mediguard-mini-4b-grpo` | 默认自研均衡 GRPO 权重（备选 `Qwen/Qwen3.5-4B`） |
| `HF_ENDPOINT` | 空 | 国内拉权重可填 `https://hf-mirror.com` |
| `DATABASE_URL` | SQLite | 生产可切到 `mysql+pymysql://...` |

## 实测概览

| 测试集 | 模型 | 主要结果 |
| :--- | :--- | :--- |
| 普通门诊追问 (150) | glm-4v-flash | 快捷选项 ≥2: 100.0%，槽位对齐: 98.5%，错科识别: 21/23，误报 RED: 0.0%，Plan 留白: 100.0% |
| 对抗 Rubric (36) | glm-4v-flash | 通过率: 36/36 (100.0%)，红旗召回: 17/17 (100.0%) |
| IMCS-21 儿科 (30) | glm-4v-flash | 合法 JSON: 29/30 (96.7%)，症状召回: 36/44 (81.8%)，引用合规: 100.0% |
| L1 + L2 守卫 (180) | mediguard-mini-4b-grpo | 急危召回: 41/42 (97.6%)，误报: 0.0%，科室准确: 99.4%，错科 F1: 100.0%（见 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini)） |

本地校验命令：

```bash
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm build)
(cd ai-service && uv run python eval/run_normal_followup_eval.py --limit 150)
```

## 主要接口

| 路径 | 用途 |
| :--- | :--- |
| `GET /health`、`GET /health/ready` | 存活与依赖探针 |
| `POST /api/auth/login`、`/register` | 登录与患者注册 |
| `POST /api/sessions`、`/messages` | 创建会话与 SSE 流式追问 |
| `POST /api/sessions/{id}/attachments` | 上传化验单 / 检查单图片 |
| `GET /api/doctor/queue`、`POST .../sign` | 医生队列与 SOAP 审核签署 |
| `GET/PUT /api/providers`、`POST /api/guard/test` | 服务商路由与守卫连通探测 |

## 已知限制

- 150 例普通门诊复测中仍有 54/145 条出现机械开场白。
- 少数极端急危表达（新生儿发热嗜睡、DKA 烂苹果味、超高热 ≥41 ℃）仍待补入 L1 规则。
- 主问诊流程尚未在 `glm-4.7`、`Qwen3-32B` 上做横向对照评测。

## 历史版本

2025 年软件工程课程原版已归档至 [archive/course-2025](https://github.com/ShaddockNH3/MediMeowtAgent/tree/archive/course-2025) 分支。

## License

[MIT](LICENSE)
