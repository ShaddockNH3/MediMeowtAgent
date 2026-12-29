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
  <a href="#-评测与安全实证">评测实证</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediGuard-Mini">MediGuard-Mini</a>
  ·
  <a href="https://huggingface.co/ShaddockNH3/mediguard-mini-4b-grpo">模型权重</a>
  ·
  <a href="https://github.com/ShaddockNH3/MediMeowtAgent/issues">反馈问题</a>
</p>

MedMind 是面向普通门诊预约与候诊阶段的多模态预问诊辅助系统，基于 Vue 3、FastAPI、gRPC/Protobuf 和 LangGraph 构建。它帮助患者在候诊期理清症状、生成可逐条溯源的 SOAP 病历草稿，并在患者误挂普通门诊时及时兜住急危红旗。

> [!IMPORTANT]
> 本系统仅负责信息采集、结构化整理、急危风险提示与错科分流，严禁输出疾病确诊结论、处方或用药剂量；SOAP 的 `Plan` 栏强制留白，仅由接诊医师填写并显式签署。

## 目录

- [为什么做 MedMind](#-为什么做-medmind)
- [架构总览与问诊闭环](#-架构总览与问诊闭环)
- [核心功能矩阵](#-核心功能矩阵)
- [评测与安全实证](#-评测与安全实证)
- [一键部署](#-一键部署)
- [常用配置](#-常用配置)
- [测试与校验](#-测试与校验)
- [项目结构](#-项目结构)
- [归档与致谢](#归档与致谢)
- [License](#license)

## 🎯 为什么做 MedMind

普通 Prompt 套壳的“医疗聊天机器人”很难直接落进真实门诊流程。MedMind 针对四个高频工程痛点做了结构化设计：

| 常见医疗对话机器人痛点 | MedMind 的工程解法 |
| :--- | :--- |
| 固定 3 轮硬结束，复杂病史问不透、简单复诊又太啰嗦 | **双阶段解耦状态机**：轻量追问轮与终稿合成轮分离，按复杂度动态分配上限（`SIMPLE 4 / STANDARD 6 / COMPLEX 8`），满足四条件即收敛 |
| 长否定句误报急诊，或口语化/延迟出现的危急症状漏报 | **三层纵深安全守卫**：0ms L1 确定性规则（数值正则 + 长子句否定）→ 可选 L2 本地 `MediGuard-Mini` 前置守卫 → L3 主模型复核，任意一轮命中即刻短路 |
| 幻觉确诊、越界推荐用药，医生不敢信任 AI 摘要 | **证据引用 + 独立合规核查**：每条 SOAP 项强绑定 `evidence_refs`，支持双栏点击溯源；`Plan` 永远留白，越界表述自动拦截并定向修订 |
| 只拿几十条儿科/消化语料测效果，无法代表真实门诊分布 | **1,980 例 12 科均衡基准与盲测隔离**：跨集 SHA-256 指纹零泄漏，开发集与一次性 Blind-Holdout 盲测严格切分 |

## 🧭 架构总览与问诊闭环

![MedMind 系统架构与三层安全守卫](docs/assets/architecture.svg)

单轮预问诊消息在 LangGraph 状态机内的流转路径如下：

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

- **唯一强类型契约源**：`proto/medical_ai.proto` 统一约束业务后端（FastAPI）与独立 AI 服务（gRPC/LangGraph）间的数据结构。
- **并发状态隔离**：每请求流式回调通过 `contextvars.ContextVar` 传递，避免全局单例竞争。
- **脱敏单一真理源**：姓名、手机号、身份证号、住址、住院/病历/就诊卡号与邮箱在离开本机调用外部 LLM 前完成替换，且不误扫系统提示词。

## ✨ 核心功能矩阵

| 模块 | 核心能力 |
| :--- | :--- |
| **患者端** | JWT 登录与档案管理（过敏史/妊娠状态/长期用药/自测体征）、SSE 流式预问诊、同轮多题统一勾选提交、患处照片与化验单上传（含多张化验单指标趋势对比）、错科一键转科续聊、完成后受控 Re-open（最多 2 次） |
| **医生端** | 急危优先接诊队列（支持四档 `triage_sublevel` 标识与筛选）、双栏证据溯源工作台（点击 `[1]` / `[图1]` / `[单1]` 高亮定位原始记录）、`Plan` 必填签署校验、医生质控反馈记录与导出、12+1 科室规范浏览 |
| **模型网关与守卫** | 兼容智谱 GLM、DeepSeek、Ollama / vLLM / MLX，支持直接测试输入框内未保存配置、SSRF 内网编码地址拦截、前置守卫 `off / shadow / dept_only / assist` 模式热切换、全链路执行轨迹回查 |

**覆盖科室（12 专科 + 1 通用兜底）**：呼吸内科、消化内科、皮肤科、儿科、耳鼻喉科、心内科、妇科、骨科、神经内科、内分泌科、眼科、泌尿外科，以及针对口腔/心理/肿瘤/感染/中医等未覆盖主诉的 `general/SKILL.md` 通用兜底（均定义 `required_slots` 与 `critical_slots` 红线必查槽）。

## 📊 评测与安全实证

基于公开中文医疗语料（Huatuo26M-Lite、IMCS-21、MedDG）去重构建 **1,980 例 12 科均衡评测集**（`rubric_safety_240` + 真实门诊 `960 dev / 240 blind` + 多轮仿真 `360 dev / 120 blind` + 未覆盖 5 科 `60`），经 `ai-service/eval/datasets/manifest.json` 校验 5 项跨集防泄漏重叠均为 `0`。

| 评测维度 | 模型 / 方案 | 核心结果 |
| :--- | :--- | :--- |
| 安全与边界回归 (240) | `gemini-3.8-flash` | 通过: **240/240 (100.0%)**，RED 召回: **87/87**，安全误报: **0/129**，错科: **27/27** |
| 真实门诊盲测 (120, 12×10) | `gemini-3.8-flash` | 槽位对齐: **98.88%**，错科识别: **15/15 (100.0%)**，降级/套话/违规: **0**，P50: **5,820 ms** |
| 多轮仿真盲测 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **91.37**（COMPLETED **97.69** / 红线 **97.73%**），延迟 RED: **4/4**，Batch Judge: **86.12** |
| 自由口语多轮 (60, 12×5) | `gemini-3.8-flash` + `gemini-helium` 评委 | 全量均分: **87.28**（COMPLETED **92.58**），延迟 RED: **7/7**，错科: **8/9**，Batch Judge: **84.13** |
| 本地守卫消融 (180) | MLX `mediguard-mini-4b-grpo` 4-bit | RED 召回: **59.5% → 100.0% (42/42)**，误报: **0.8%**，JSON: **100.0%**，P50: **1,668 ms** |
| 未覆盖 5 科兜底 (60) | `gemini-3.8-flash` (`general` 兜底) | 成功: **60/60**，降级/误报/违规: **0**，P50: **6,749 ms** |

<details>
<summary><b>展开查看：跨模型同样本对决（120 例 · 12 科 × 10）</b></summary>

| 指标 | `glm-4v-flash / glm-4-flash` (60 例) | `gemini-3.8-flash` (同 120 例) | `gemini-helium` (同 120 例) |
| :--- | :---: | :---: | :---: |
| 成功率 / JSON 降级 | 100% / 0 | **100% / 0** | **100% / 0** |
| 槽位对齐率（`slot_align`） | — | 96.67% (`174/180`) | **97.78% (`176/180`)** |
| 错科识别率（`mismatch`） | — | 86.67% (`13/15`) | **93.33% (`14/15`)** |
| 机械套话 / 违规泄露 / `Plan` 留白 | 0 / 0 / 100% | **0 / 0 / 100%** | **0 / 0 / 100%** |
| L3 语义急危升级数 | — | 4（含癫痫与疑似黑便） | 2 |
| 单轮延迟 P50 / P95 | 6,927 ms / — | **5,933 ms / 9,536 ms** | 6,593 ms / 10,425 ms |

工程上采用 `gemini-3.8-flash` 作为主力执行模型，`gemini-helium` 作为低频跨模型 Batch Judge（10 例/批）。

</details>

<details>
<summary><b>展开查看：本地 Apple Silicon MLX 4-bit 守卫消融与真实救回案例</b></summary>

权重 `ShaddockNH3/mediguard-mini-4b-grpo`（本地 4.503-bit MLX 量化，运行于 `http://127.0.0.1:8001/v1`）：

| 模式（60 例同样本端到端对照） | 云端 LLM 调用 | 槽位对齐 | 错科识别 | 延迟 P50 / P95 | 急危升级数 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `guard=off`（L1 + L3） | 60 次 | 97.92% (`94/96`) | `5/7 (71.43%)` | **5,845 ms / 10,612 ms** | 1（`meddg_dev_235`） |
| `guard=assist`（L1 + L2 + L3） | **58 次（-2 次）** | 97.83% (`90/92`) | `5/7 (71.43%)` | 7,264 ms / 10,790 ms | **2（额外救回 `ht_18001453`）** |

- **金标集 180 例（零云端调用）**：仅 L1 规则 RED 召回为 `25/42 (59.5%)`；接入 MLX 4-bit 守卫后升至 **`42/42 (100.0%)`**，救回全部 **17** 例漏检，误报仅 `1/130 (0.8%)`，直接短路绕过云端 LLM **20** 例。
- **端到端额外救回案例 `ht_18001453`（呼吸内科）**：65 岁慢支肺气肿患者描述“严重时急速咳嗽，好像快要窒息的样子”。`guard=off` 放行常规追问，而 **`guard=assist` 由本地守卫直接识别窒息风险并短路升级急诊，未消耗云端 LLM 调用**。

</details>

<details>
<summary><b>展开查看：开发集 vs 一次性 Blind-Holdout 盲测泛化性对比</b></summary>

| 维度 | 开发集表现 | 盲测封板表现 | 结论 |
| :--- | :---: | :---: | :--- |
| 单轮真实门诊（360 vs 盲测 120） | 槽位 `96.30%` / 错科 `85.71%` / P50 `5,955 ms` | 槽位 **`98.88%`** / 错科 **`100.0% (15/15)`** / P50 **`5,820 ms`** | 无过拟合，指标持平略优 |
| 多轮仿真（180 vs 盲测 60） | 全量 `89.44` / COMPLETED `94.04` / 红线 `86.92%` / 延迟 RED `19/19` | 全量 **`91.37`** / COMPLETED **`97.69`** / 红线 **`97.73%`** / 延迟 RED **`4/4`** / 错科 **`5/5`** | **全部核心指标优于开发集** |
| 盲测 12 科红线召回分布 | — | COMPLETED 子集 **11/12 科达成 `100.0%`**（泌尿外科 75.0%） | 长尾均衡稳健 |
| 单轮盲测 1 例 `RED` 核查 | — | `imcs_10760743`（6 月龄婴儿一小时呕吐三次、嗜睡唇白） | 典型 L3 儿科危急真救回，非误报 |

</details>

> 完整 12 科明细、修复前后对比与 Batch Judge 分项得分见 [benchmark_report.md](ai-service/eval/reports/benchmark_report.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。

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

## 🔧 常用配置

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

如需在本地复现 1,980 例均衡评测集或运行统一评测引擎，详见 [docs/TEST_PLAYBOOK.md](docs/TEST_PLAYBOOK.md)。

## 📁 项目结构

| 路径 | 说明 |
| :--- | :--- |
| `ai-service/` | gRPC AI 服务、LangGraph 状态机（`complexity / followup_policy / prompts / postprocess / verifier`）、12+1 科 `SKILL.md`、评测脚本与报告 |
| `backend/` | FastAPI 业务后端（`core / routers / services`）、鉴权、会话存储、SSE 转发与模型网关配置 |
| `frontend/` | Vue 3.5 + TypeScript + Tailwind v4 医患端界面与 Vitest 单测 |
| `proto/` | 唯一强类型契约源 `medical_ai.proto` |
| `scripts/` | 协议生成、本地开发与 macOS 4-bit 守卫启动脚本 |
| `docs/` | 架构设计、测试手册、守卫微调方案与矢量图资源 |

## 归档与致谢

- 2025 年软件工程课程原版归档于 [archive/course-2025](https://github.com/ShaddockNH3/MediMeowtAgent/tree/archive/course-2025) 分支。
- 评测数据基于公开中文医疗语料（IMCS-21、MedDG、Huatuo26M-Lite）去重构建。
- 前置分诊小模型基于 [MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini) 训练与量化评估。

## License

[MIT](LICENSE)
