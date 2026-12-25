# MedMind（MediMeowtAgent）

面向**常规非急诊普通门诊**（预约与候诊阶段）的多模态预问诊辅助系统（Vue 3 + FastAPI + gRPC/Protobuf + LangGraph + 多模型网关）。

> 合规声明：本系统仅用于**预问诊信息采集、结构化整理、急危风险提示与候诊准备**，严禁输出疾病确诊结论、处方或用药剂量；医疗建议栏（`Plan`）强制留白交接诊医生填写。

```text
患者前端(5173/Nginx SSE) -> FastAPI 后端(8000) -> AI gRPC 服务(50051)
  -> 隐私脱敏 -> L1 硬规则(0ms) -> [可选] L2 MediGuard(8001/vLLM) -> L3 云端主模型(追问 + SOAP)
```

## 一键 Docker 部署（推荐）

```bash
cp .env.example .env          # 填入 ZHIPU_API_KEY 或 DEEPSEEK_API_KEY
docker compose up -d --build  # 仅启动前端 + 后端 + AI 服务（CPU / macOS 通用）
```

如需同时启用本地 **L2 前置安全守卫**（Linux NVIDIA GPU，首次启动**自动从 Hugging Face 下载并缓存 `Qwen/Qwen3.5-4B`** 至 `hf_cache` 卷，无需手动下权重）：

```bash
# 在 .env 中设置 ENABLE_GUARD=1（国内加速可加 HF_ENDPOINT=https://hf-mirror.com）
docker compose --profile guard up -d --build
```

访问地址：前端 `http://localhost:5173`、后端文档 `http://localhost:8000/docs`、AI gRPC `localhost:50051`。演示账号：患者 `13800000001` / 医生 `D-1001`（密码均为 `medmind123`）。

> macOS 用户请原生运行 MLX / llama.cpp 提供 OpenAI 兼容接口（`:8001/v1`），然后在管理后台「模型网关 → 前置守卫」填写 `http://host.docker.internal:8001/v1`。

## 本地源码开发

```bash
(cd ai-service && uv sync) && (cd backend && uv sync) && (cd frontend && pnpm install)
./scripts/gen_proto.sh && cp ai-service/.env.example ai-service/.env && cp backend/.env.example backend/.env
./scripts/dev.sh
```

## 核心配置（根目录 `.env`）

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 智谱开放平台密钥（默认主问诊 `glm-4v-flash`） |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本服务商（`deepseek-chat`） |
| `ENABLE_GUARD` | `0` | 设为 `1` 启用 L2 前置守卫（后台亦可热切换 `off/shadow/dept_only/assist`） |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI 兼容守卫接口地址 |
| `GUARD_MODEL` | `Qwen/Qwen3.5-4B` | 默认直拉官方 `4B` Base；超轻量错科分诊可选 `ShaddockNH3/mediguard-mini-2b` |
| `HF_ENDPOINT` | 空 | 国内拉取 Hugging Face 权重可填 `https://hf-mirror.com` |
| `HF_TOKEN` | 空 | 可选 Hugging Face 访问令牌（提高下载限速） |
| `DATABASE_URL` | 本地 SQLite | 生产可切换为 `mysql+pymysql://...` |

## 实测指标与测试命令

```bash
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm build)
(cd ai-service && uv run python eval/run_normal_followup_eval.py --limit 150)
```

- **150 例真实普通门诊追问复测（`glm-4v-flash`）**：快捷选项 `options>=2` **`100.0%`**、槽位对齐 **`98.5%`**、错科仍问错器官 **`0 例`**、故意挂错科识别 **`91.3% (21/23)`**、重复问年龄 **`0 例`**、重复问时长 **`0.8% (1 例)`**、`FP RED` **`0.0% (0/145)`**、`Plan` 留白 **`100.0%`**。
- **36 例对抗 Rubric 评测**：通过率 **`100.0% (36/36)`**，急危红旗召回 **`100.0% (17/17)`**。
- **30 例 `IMCS-21` 真实儿科问诊**：结构化合法率 **`96.7% (29/30)`**，阳性症状召回 **`81.8% (36/44)`**，`Plan` 留白与证据引用 **`100.0%`**。
- **L2 前置守卫（[MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini)）**：`L1 + Qwen/Qwen3.5-4B` Base 在 `guard_gold_180` 达成 **`42/42 (100.0%)`** 急危召回与 **`0.0%`** 误报（`P50 782ms`）。

## 主要接口

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` / `GET /health/ready` | 存活与依赖探针（数据库 + AI gRPC） |
| `POST /api/auth/login` / `register` | 鉴权与患者注册 |
| `POST /api/sessions` / `messages` | 创建会话并 SSE 流式推送追问进度与结果 |
| `POST /api/sessions/{id}/attachments` | 上传检查单 / 化验单或图片附件 |
| `GET /api/doctor/queue` / `sign` | 医生接诊队列与双栏溯源 SOAP 签署 |
| `GET/PUT /api/providers` / `POST /api/guard/test` | 多服务商管理与 L2 守卫热配置探测 |

## 已知限制

- 常规门诊 150 例实测中仍存在机械开场白（`54/145`），`L1` 规则对少数极端表达（如新生儿发热嗜睡、超高热、DKA 烂苹果味）待进一步补强。
- 旧版 `MediMeowAI/`、`MediMeowBackend/`、`MediMeowFrontend/` 暂保留在仓库供对照；`ai-service/.env` 默认未随仓库提交，首次启动前请配置主模型密钥。

## 致谢与 License

评测数据基于公开数据集（`IMCS-21`、`MedDG`、`Huatuo26M-Lite`）去重构建。本项目采用 [MIT](LICENSE) 许可证。
