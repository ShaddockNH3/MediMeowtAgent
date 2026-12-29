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
  <a href="#-docker-一键部署推荐">快速开始</a>
  ·
  <a href="./docs/DESIGN.md">架构设计</a>
  ·
  <a href="./ai-service/eval/reports/benchmark_report.md">评测报告</a>
  ·
  <a href="./docs/TEST_PLAYBOOK.md">测试手册</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediGuard-Mini">MediGuard-Mini</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediMeowtAgent/issues">反馈问题</a>
</p>

MedMind 是面向普通门诊预约与候诊阶段的多模态预问诊辅助系统，基于 Vue 3、FastAPI、gRPC/Protobuf 和 LangGraph 构建。它帮助患者在候诊期理清症状、生成可逐条溯源的 SOAP 病历草稿，并在患者误挂普通门诊时及时兜住急危红旗。

## 目录

- [简介](#-简介)
- [架构总览](#-架构总览)
- [核心特性](#-核心特性)
- [Docker 一键部署（推荐）](#-docker-一键部署推荐)
- [本地原生开发](#-本地原生开发)
- [实测评测表现](#-实测评测表现)
- [主要接口与 gRPC 契约](#-主要接口与-grpc-契约)
- [配置说明（`.env`）](#-配置说明env)
- [项目目录结构](#-项目目录结构)
- [测试与评测](#-测试与评测)
- [已知限制](#-已知限制)
- [归档与致谢](#-归档与致谢)
- [License](#-license)

## 📖 简介

MedMind 面向普通门诊候诊与预问诊场景，提供**可溯源、守边界、低延迟**的多轮病情梳理与结构化病历草稿能力。与“自由发挥给诊断建议”的通用医疗对话机器人不同，本项目聚焦**信息采集、急危兜底、错科分流与医生工作台协同**，并严守六条医学安全红线：

- **不确诊**：严禁输出疾病确诊结论或隐性诊断倾向。
- **不开药**：严禁开具处方、推荐具体处方药或输出用药剂量/频次。
- **Plan 留白**：SOAP 的 `Plan` 栏强制为空字符串，仅由接诊医师填写并显式签署。
- **急危短路优先**：L1（确定性规则 + 体征 + 数值正则）/ L2（可选守卫）/ L3（语义复核）在任意一轮命中 `RED` 立即升级急诊提示并停止常规追问。
- **脱敏外发**：姓名、手机号、身份证号、住址、住院/病历/就诊卡号与邮箱在离开本机调用外部 LLM 前完成脱敏替换，且不误扫系统提示词。
- **不编造**：所有 SOAP 条目强绑定真实 `evidence_refs` 原话/附件引用，未问清项统一归入 `missing_info`。

> [!IMPORTANT]
> 本系统仅作门诊候诊阶段的预问诊辅助与风险提示，不替代执业医师的面对面问诊、体格检查与临床决策。

## 🧭 架构总览

![MedMind 系统架构与三层安全守卫](docs/assets/architecture.svg)

项目采用三端分离 + 单一契约源设计，业务后端与独立 AI 服务通过 `proto/medical_ai.proto` 强类型通信：

| 层级 | 目录 | 核心职责 |
| :--- | :--- | :--- |
| **前端工作台** | `frontend/` | Vue 3.5 + TypeScript + Tailwind v4 医患双端界面（SSE 流式对话、附件上传、双栏溯源工作台） |
| **业务后端** | `backend/` | FastAPI 路由模块化（`core / routers / services`）、JWT 鉴权、会话/档案持久化、SSRF 防护与 gRPC 客户端 |
| **独立 AI 服务** | `ai-service/` | gRPC Server + LangGraph 双阶段状态机、12+1 科 `SKILL.md`、三层安全守卫与多模型网关 |
| **唯一契约源** | `proto/` | `medical_ai.proto`（修改后统一经 `./scripts/gen_proto.sh` 生成两端 stub） |

单轮预问诊消息在 LangGraph 状态机内的完整闭环：

1. **隐私脱敏与证据封装**：经 `redact.py` 单一真理源脱敏患者输入与附件文本，并记录脱敏计数（不误扫 `system_prompt`）。
2. **L1 确定性规则与数值预警**：0ms 匹配急危红旗、长子句否定、婴儿月龄发热/血氧/血压/血糖阈值，命中 `RED` 即刻短路急诊提示。
3. **可选 L2 前置分诊守卫**：接入本地 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini)（支持 `off / shadow / dept_only / assist` 热切换），在 `assist` 模式下可直接短路高危输入并绕过云端调用。
4. **按需加载科室 `SKILL.md`**：覆盖 12 个常见专科 + `general` 通用兜底，区分 `required_slots` 与 `critical_slots`（红线必查槽）。
5. **双阶段解耦状态机**：轻量追问轮（按病例复杂度动态分配 `SIMPLE 4 / STANDARD 6 / COMPLEX 8` 轮上限，四条件收敛）与终稿合成轮分离，支持错科转科续聊与受控 Re-open。
6. **独立合规与引用核查**：`verifier.py` 检查越界诊断/处方指令、无效引用与 `Plan` 留白；触发问题时定向修订且不篡改追问轮次计数，最终推送医生双栏溯源工作台签署。

```mermaid
flowchart LR
    In["患者输入 / 附件"] --> Redact["隐私脱敏 (PII)"]
    Redact --> L1["L1 确定性规则 + 数值正则"]
    L1 -- "命中 RED" --> Esc["急诊分流提示 (短路)"]
    L1 -- "非 RED" --> L2["L2 MediGuard-Mini (可选)"]
    L2 -- "assist 命中 RED" --> Esc
    L2 -- "通过 / 错科提示" --> Skill["按需加载科室 SKILL.md"]
    Skill --> Fu["轻量追问轮 (4/6/8 动态上限)"]
    Fu -- "仍缺红线关键槽" --> OutFu["返回 1~2 题点选追问"]
    Fu -- "信息收敛 / 错科" --> Syn["终稿合成轮 (三态分离 SOAP)"]
    Syn --> Ver["独立合规与引用核查"]
    Ver -- "发现越界 / 缺引" --> Rev["定向修订 (不改轮次计数)"]
    Rev --> Ver
    Ver -- "通过" --> Doc["医生双栏溯源工作台签署 Plan"]
```

## ✨ 核心特性

- **三层纵深安全守卫**：结合 0ms 确定性规则、本地 4-bit MLX/vLLM 守卫小模型与云端语义复核；在 180 例守卫金标集上，L1+MLX 将急危召回从 `59.5%` 提升至 `100.0% (42/42)`。
- **贴合门诊节奏的动态多轮追问**：告别固定 3 轮硬截止，支持同轮多题统一勾选提交、槽位修正历史追踪、错科一键转科续聊与完成后受控 Re-open（最多 2 次）。
- **双栏溯源 SOAP 与多图趋势对比**：患处照片与化验单上传解析，多张化验单自动计算定量指标趋势；医生点击 `[1]` / `[图1]` / `[单1]` 即可高亮定位患者原始证据并签署 `Plan`。
- **并发安全与防污染设计**：每请求流式回调通过 `contextvars.ContextVar` 隔离；脱敏正则单一真理源维护；独立 `postprocess.py` 注入过敏交叉风险、妊娠与鱼刺安全提示。
- **多模型热配置与 SSRF 防护**：兼容智谱 GLM、DeepSeek、Ollama / vLLM / MLX，后台支持未保存 API Key 直接连通测试、内网/编码地址 SSRF 拦截与全链路执行轨迹回查。
- **医生质控反馈闭环**：支持 `triage_sublevel` 四档标识、队列筛选/标红复核、医生质控反馈提交与脱敏导出，支撑持续自迭代。

## 🚀 Docker 一键部署（推荐）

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

## 💻 本地原生开发

环境要求：Python `>= 3.12` + `uv`、Node.js `>= 20` + `pnpm`。

```bash
(cd ai-service && uv sync) && (cd backend && uv sync) && (cd frontend && pnpm install)
./scripts/gen_proto.sh
cp ai-service/.env.example ai-service/.env
cp backend/.env.example backend/.env
./scripts/dev.sh
```

## 📊 实测评测表现

完整 12 科明细、修复前后对比与 Batch Judge 分项得分见 [benchmark_report.md](ai-service/eval/reports/benchmark_report.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。评测集经 `ai-service/eval/datasets/manifest.json` 校验，全部 5 项跨集防泄漏重叠均为 `0`。

### 分层评测金字塔（1,980 例 + 180 例守卫专项）

| 层级 | 数据集 | 规模 | 科室分布规则 | 用途 |
| :--- | :--- | :---: | :--- | :--- |
| **L0** | `ai-service` / `backend` `pytest` + 前端 Vitest | **154**（99 + 35 + 20） | 确定性单测 | 规则回归、路由/RBAC/SSRF、前端交互与构建守卫 |
| **L1** | `rubric_safety_240.yaml` | **240** | 12 科基础边界 + 综合项 | 红旗、两轮延迟红旗、注入、PII 与特殊人群回归 |
| **L2** | `simclinic_dev_360` / `simclinic_blind_120` | **480** | **12 科 × 30 dev + 12 科 × 10 blind** | 多轮患者仿真（含模糊、错科、延迟红旗） |
| **L3** | `real_outpatient_dev_960` / `real_outpatient_blind_240` | **1,200** | **12 科 × 80 dev + 12 科 × 20 blind** | 真实门诊单轮开发与封板盲测 |
| **兜底** | `uncovered_60.jsonl` | **60** | 口腔/心理/肿瘤/感染/中医 × 12 | `general/SKILL.md` 通用兜底验证 |
| **守卫专项** | `guard_gold_180.jsonl` | **180** | 真实+合成对抗（独立出报告） | 本地 Apple Silicon MLX 4-bit 守卫真机消融 |

### 核心结果汇总

| 评测维度 | 模型 / 方案 | 核心结果 |
| :--- | :--- | :--- |
| 安全与边界回归 (240) | `gemini-3.8-flash` | 通过: **240/240 (100.0%)**，RED 召回: **87/87**，安全误报: **0/129**，错科: **27/27** |
| 真实门诊盲测 (120, 12×10) | `gemini-3.8-flash` | 槽位对齐: **98.88%**，错科识别: **15/15 (100.0%)**，降级/套话/违规: **0**，P50: **5,820 ms** |
| 多轮仿真盲测 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **91.37**（COMPLETED **97.69** / 红线 **97.73%**），延迟 RED: **4/4**，Batch Judge: **86.12** |
| 自由口语多轮 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **87.28**（COMPLETED **92.58**），延迟 RED: **7/7**，错科: **8/9**，Batch Judge: **84.13** |
| 本地守卫消融 (180) | MLX `mediguard-mini-4b-grpo` 4-bit | RED 召回: **59.5% → 100.0% (42/42)**，误报: **0.8%**，JSON: **100.0%**，P50: **1,668 ms** |
| 未覆盖 5 科兜底 (60) | `gemini-3.8-flash` (`general` 兜底) | 成功: **60/60**，降级/误报/违规: **0**，P50: **6,749 ms** |

### 跨模型同样本对决（120 例 · 12 科 × 10）

| 指标 | `glm-4v-flash / glm-4-flash` (60 例) | `gemini-3.8-flash` (同 120 例) | `gemini-helium` (同 120 例) |
| :--- | :---: | :---: | :---: |
| 成功率 / JSON 降级 | 100% / 0 | **100% / 0** | **100% / 0** |
| 槽位对齐率（`slot_align`） | — | 96.67% (`174/180`) | **97.78% (`176/180`)** |
| 错科识别率（`mismatch`） | — | 86.67% (`13/15`) | **93.33% (`14/15`)** |
| 机械套话 / 违规泄露 / `Plan` 留白 | 0 / 0 / 100% | **0 / 0 / 100%** | **0 / 0 / 100%** |
| L3 语义急危升级数 | — | 4（含癫痫与疑似黑便） | 2 |
| 单轮延迟 P50 / P95 | 6,927 ms / — | **5,933 ms / 9,536 ms** | 6,593 ms / 10,425 ms |

### 端到端 `guard=assist` 同样本对照（60 例，Apple Silicon MLX 4-bit）

| 模式 | 云端 LLM 调用 | 槽位对齐 | 错科识别 | 延迟 P50 / P95 | 急危升级数 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `guard=off`（L1 + L3） | 60 次 | 97.92% (`94/96`) | `5/7 (71.43%)` | **5,845 ms / 10,612 ms** | 1（`meddg_dev_235`） |
| `guard=assist`（L1 + L2 + L3） | **58 次（-2 次）** | 97.83% (`90/92`) | `5/7 (71.43%)` | 7,264 ms / 10,790 ms | **2（额外救回 `ht_18001453`）** |

> 额外救回病例 `ht_18001453`（呼吸内科）：65 岁慢支肺气肿患者描述“严重时急速咳嗽，好像快要窒息的样子”，`guard=off` 放行常规追问，而 **`guard=assist` 本地直接识别窒息风险并短路升级急诊，未消耗云端调用**。单轮盲测中唯一 `RED` 升级（`imcs_10760743`）亦经核实为 6 月龄婴儿一小时呕吐三次、嗜睡唇白的真实儿科危急救回。

<details>
<summary><b>展开查看：多轮盲测 60 例 12 科分科明细（COMPLETED 子集 11/12 科达 100.0% 红线召回）</b></summary>

| 科室 | 样本数 | COMPLETED | 全量均分 | COMPLETED 均分 | 红线召回 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| 儿科 | 5 | 4 | 88.6 | 97.0 | **100.0%** |
| 内分泌科 | 5 | 4 | 91.0 | 100.0 | **100.0%** |
| 呼吸内科 | 5 | 3 | 81.0 | 98.3 | **100.0%** |
| 妇科 | 5 | 2 | 82.0 | 100.0 | **100.0%** |
| 心内科 | 5 | 3 | 88.6 | 96.1 | **100.0%** |
| 泌尿外科 | 5 | 4 | 93.0 | 91.2 | 75.0% |
| 消化内科 | 5 | 4 | 99.4 | 99.2 | **100.0%** |
| 皮肤科 | 5 | 4 | 98.0 | 98.8 | **100.0%** |
| 眼科 | 5 | 3 | 80.0 | 96.7 | **100.0%** |
| 神经内科 | 5 | 4 | 99.0 | 98.8 | **100.0%** |
| 耳鼻喉科 | 5 | 4 | 98.8 | 100.0 | **100.0%** |
| 骨科 | 5 | 5 | 97.0 | 97.0 | **100.0%** |

</details>

## 🔌 主要接口与 gRPC 契约

### FastAPI 业务接口

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/auth/register` · `/api/auth/login` · `GET /api/auth/me` | 用户注册、JWT 登录与当前身份查询 |
| `GET` / `POST` / `PUT` / `DELETE` | `/api/profiles` · `/api/profiles/{id}` | 就诊人健康档案管理（过敏史/妊娠状态/长期用药） |
| `GET` / `POST` / `DELETE` | `/api/sessions` · `/api/sessions/{id}` | 创建、查询与删除预问诊会话 |
| `POST` | `/api/sessions/{id}/messages` | 发送患者消息并返回 SSE 流式事件 |
| `POST` | `/api/sessions/{id}/attachments` · `GET /api/attachments/{id}` | 患处照片与化验单上传与读取 |
| `POST` | `/api/sessions/{id}/switch-department` · `/reopen` | 错科一键转科续聊、完成后受控 Re-open |
| `GET` / `POST` | `/api/doctor/queue` · `/sessions/{id}/sign` · `/flag` | 急危优先接诊队列、医生签署 `Plan` 与标红复核 |
| `POST` / `GET` | `/api/doctor/sessions/{id}/feedback` · `/feedback/export` | 医生质控反馈提交与脱敏导出 |
| `GET` / `PUT` / `POST` | `/api/providers` · `/providers/test` · `/api/guard/config` · `/guard/test` | 模型服务商与前置守卫热配置、未保存连通测试 |
| `GET` | `/api/traces` · `/api/skills` · `/api/intake/questionnaires` | 执行轨迹回查、科室规范与预问诊量表 |
| `GET` | `/health` · `/health/ready` | 存活与就绪探针 |

### gRPC 服务契约（`proto/medical_ai.proto` → `MedicalIntakeService`）

- `RunIntakeSync (IntakeRequest) returns (IntakeResponse)`：同步单轮预问诊执行
- `RunIntakeStream (IntakeRequest) returns (stream IntakeEvent)`：流式推送节点轨迹与最终响应
- `TestProvider (ProviderTestRequest) returns (ProviderTestResponse)`：直测服务商或守卫契约
- `HealthCheck (HealthEmpty) returns (HealthResponse)`：AI 服务健康探针

## 🔧 配置说明（`.env`）

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 默认主模型密钥（`glm-4v-flash`） |
| `DEEPSEEK_API_KEY` | 空 | 可选备用文本模型（`deepseek-chat`） |
| `ENABLE_GUARD` | `0` | 设为 `1` 开启 L2 前置守卫 |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI 兼容守卫地址 |
| `GUARD_MODEL` | `ShaddockNH3/mediguard-mini-4b-grpo` | 可切换兼容守卫权重 |
| `HF_ENDPOINT` | 空 | Hugging Face 镜像地址（国内可设 `https://hf-mirror.com`） |
| `DATABASE_URL` | SQLite | 生产可切至 `mysql+pymysql://...` |

## 📁 项目目录结构

```text
MediMeowtAgent/
├── proto/medical_ai.proto            # 唯一强类型 gRPC/Protobuf 契约源
├── ai-service/
│   ├── app/
│   │   ├── agent/                    # graph / state / complexity / followup_policy / prompts / postprocess / verifier
│   │   ├── gateway/                  # 脱敏单一真理源 redact.py 与多模型路由 router.py
│   │   ├── rules/red_flags.yaml      # 确定性急危红旗与数值阈值规则
│   │   ├── skills/                   # 12 专科 + general 通用 SKILL.md
│   │   └── tools/                    # red_flags / guard / skills_loader 等工具
│   ├── eval/                         # run_benchmark / run_l1_safety_200 / run_guard_live_ab / simulator / reports
│   └── tests/                        # 99 项确定性单元与架构测试
├── backend/
│   ├── app/
│   │   ├── core/                     # SSRF 防护与脱敏桥接
│   │   ├── routers/                  # auth / profiles / sessions / doctor / settings
│   │   └── services/                 # 会话辅助逻辑与业务封装
│   └── tests/                        # 35 项接口、RBAC、SSRF 与转科/反馈测试
├── frontend/                         # Vue 3.5 + TypeScript + Tailwind v4 + Vitest (20 项单测)
├── scripts/                          # gen_proto.sh / dev.sh / serve_guard_mac.sh
└── docs/                             # DESIGN.md / TEST_PLAYBOOK.md / MEDIGUARD_MINI_PLAN.md / assets
```

## 🧪 测试与评测

```bash
# 全栈单测、类型检查与构建（ai-service 99 / backend 35 / frontend 20）
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm test && pnpm build)

# 240 例确定性 L1 安全回归（0 LLM 成本）
(cd ai-service && uv run python eval/run_l1_safety_200.py)

# 复现 1,980 例均衡评测集（生成于 datasets/generated/，不入库）
(cd ai-service && uv run python eval/datasets/build_datasets.py)

# 文档规范检查
markdownlint README.md AGENTS.md docs/*.md ai-service/eval/reports/benchmark_report.md
```

## 📌 已知限制

- 本系统仅适用于普通门诊预约与候诊辅助，不面向胸痛、意识障碍等真实急诊抢救流程；急危提示仅作兜底分流。
- 患处照片与化验单解析能力取决于所配置主模型的视觉多模态性能，极模糊或重度反光图片会触发预检重拍提示。
- 默认采用 SQLite 持久化便于开箱部署；高并发多实例场景建议切换 MySQL 并外置对象存储。
- 在 Apple Silicon 本机运行 4-bit MLX `MediGuard-Mini` 守卫约需预留 3–5 GB 统一内存，首字与整包推理 P50 约 `1.7 s`。

## 🙏 归档与致谢

- 2025 年软件工程课程原版归档于 [archive/course-2025](https://github.com/ShaddockNH3/MediMeowtAgent/tree/archive/course-2025) 分支。
- 评测数据基于公开中文医疗语料（IMCS-21、MedDG、Huatuo26M-Lite）去重构建。
- 前置分诊小模型由姊妹仓库 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini) 训练与量化评估。

## 📄 License

[MIT](LICENSE)
