# MedMind（MediMeowtAgent v2）

面向**常规非急诊普通门诊**（预约与候诊阶段）的多模态预问诊辅助系统（Vue 3 + FastAPI + gRPC/Protobuf + LangGraph + 多模型网关）。需登录后使用；急危红旗规则仅作为患者误挂普通门诊时的应急兜底提示。

> 合规声明：本系统仅用于**预问诊信息采集、结构化整理、急危风险提示与候诊准备**，严禁输出疾病确诊结论、处方或用药剂量；医疗建议栏（`Plan`）强制留白交接诊医生填写。

## 架构概览

- `proto/medical_ai.proto`：前后端与 AI 服务的唯一强类型契约源。
- `ai-service/`：独立 Python gRPC 服务。包含多模型网关（隐私脱敏 Hook、多服务商自选与容灾）、可选前置守卫插槽（`guard_classify`，默认关闭）、12 个科室 + 通用兜底 `SKILL.md` 按需加载、确定性急危红旗规则（支持中文否定词与转折句过滤）、体表照观察与化验单提取工具、LangGraph 状态机与独立合规/引用核查。
- `backend/`：FastAPI 业务后端（JWT 鉴权、SQLite/MySQL 会话存储、附件上传、SSE 实时进度转发、医生队列与签署、模型服务商配置与 Trace 存储）。
- `frontend/`：Vue 3 + TypeScript + Tailwind CSS v4 + `lucide-vue-next`（10 页完整产品流程：首页、登录、患者中心、预问诊对话、准备清单、接诊队列、双栏溯源 SOAP 工作台、科室规范、模型网关、执行轨迹）。
- `docs/REFACTOR_DESIGN.md`：完整重构设计说明。
- `docs/CLINICAL_FIX_R2.md`：医生视角临床安全复核与修补记录。
- `docs/MEDIGUARD_MINI_PLAN.md`：微调小模型（项目二）独立金标考卷与 Colab 额度核对方案。
- `docs/prototype/index.html`：交互原型稿。

## 快速开始

```bash
# 1. 安装依赖并生成 gRPC 代码
(cd ai-service && uv sync)
(cd backend && uv sync)
(cd frontend && pnpm install)
./scripts/gen_proto.sh

# 2. 配置密钥（参考 ai-service/.env.example 与 backend/.env.example）
cp ai-service/.env.example ai-service/.env
cp backend/.env.example backend/.env

# 3. 一键启动三个分离服务
chmod +x scripts/dev.sh
./scripts/dev.sh
```

默认访问地址：前端 `http://localhost:5173`，后端 `http://127.0.0.1:8000/docs`，AI gRPC `127.0.0.1:50051`。

## 演示账号

| 角色 | 账号 | 密码 |
| :--- | :--- | :--- |
| 患者 | `13800000001` | `medmind123` |
| 医生 | `D-1001` | `medmind123` |

## 主要接口

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` / `GET /health/ready` | 存活与依赖探针（数据库 + AI gRPC） |
| `POST /api/auth/login` / `register` | 登录与患者注册（强制登录后使用） |
| `GET /api/skills` | 读取 6 个科室 `SKILL.md` |
| `POST /api/sessions` / `GET /api/sessions/{id}` | 创建与查询预问诊会话 |
| `POST /api/sessions/{id}/attachments` | 上传患处照或化验单 |
| `POST /api/sessions/{id}/messages` | 发送主诉/回答，SSE 流式推送步骤与结果 |
| `GET /api/doctor/queue` / `POST /api/doctor/sessions/{id}/sign` | 医生接诊队列与审核签署 |
| `GET /api/providers` / `PUT /api/providers/{id}` / `POST /api/providers/test` | 模型服务商管理与实时连通测试 |
| `GET /api/traces` | 查看最近执行轨迹 |

## 常用配置

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 智谱开放平台密钥（默认主模型） |
| `ZHIPU_VISION_MODEL` | `glm-4v-flash` | 智谱视觉与文本模型 |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本服务商 |
| `ENABLE_OLLAMA` / `ENABLE_VLLM` | `0` | 是否启用本地离线/微调模型服务（`vLLM` 默认端口 `:8001`，避开后端 `:8000`） |
| `ENABLE_GUARD` | `0` | 是否启用前置语义分诊安全守卫插槽（`MediGuard-Mini`） |
| `TRACE_SAMPLE_REDACTED` | `0` | 是否额外落盘脱敏弱标签采样至 `runtime/guard_samples.jsonl` |
| `DATABASE_URL` | 本地 SQLite | 生产可切换为 `mysql+pymysql://...` |
| `AI_GRPC_TARGET` | `127.0.0.1:50051` | 后端连接 AI 服务的地址 |

## 测试与评测

```bash
(cd ai-service && uv run pytest -v)
(cd ai-service && uv run python eval/run_rubric_eval.py)
(cd ai-service && uv run python eval/guard_scorer.py --self-check)
./scripts/download_imcs21.sh
(cd ai-service && IMCS_PER_DIAG=5 uv run python eval/run_imcs21_eval.py)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm build)
```

最新实测基线（详见 `ai-service/eval/reports/`）：

- 36 例 Rubric 对抗评测（`rubric_latest.md`）：通过率 **100.0%（36/36）**，急危红旗召回 **100.0%（17/17）**，P50 / P95 **6,279 ms / 12,063 ms**。
- 30 例 `IMCS-21` 真实中文儿科问诊（`imcs21_latest.md`）：结构化合法率 **96.7%（29/30）**，阳性症状召回 **81.8%（36/44）**，`Plan` 留白与证据引用合法率 **100.0%**。

## 数据说明

旧版课程项目目录下的模拟语料不再作为评测依据；公开真实数据接入方式见 `data/README.md`，微调小模型独立金标考卷规划见 `docs/MEDIGUARD_MINI_PLAN.md`。

## 已知限制

- 当前已接入 36 例脱敏对抗边界样本（`eval/run_rubric_eval.py`）以及 `IMCS-21` 真实中文儿科问诊子集评测脚本（`eval/run_imcs21_eval.py`，下载方式见 `scripts/download_imcs21.sh`）；完整操作范例见 `docs/TEST_PLAYBOOK.md`。
- 旧版 `MediMeowAI/`、`MediMeowBackend/`、`MediMeowFrontend/` 暂保留在 `refactor` 分支供对照，确认无误后可归档清理。

## License

MIT
