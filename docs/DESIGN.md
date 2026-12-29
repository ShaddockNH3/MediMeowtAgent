# MedMind（MediMeowtAgent）深度调研、架构重构与自迭代设计总纲

> **状态**：已实施并完成多轮自迭代与盲测封板  
> **日期**：2026-12-29  
> **评测报告**：[ai-service/eval/reports/benchmark_report.md](../ai-service/eval/reports/benchmark_report.md)  
> **范围**：作为架构重构、功能增强、测试扩充与自我迭代闭环的设计基线。

## 1. 背景与 v3 重构目标

### 1.1 医疗合规定位与不可逾越的边界

MedMind 是面向**常规普通门诊预约与候诊阶段**的多模态预问诊辅助系统（Vue 3.5 + FastAPI + gRPC/Protobuf + LangGraph）。核心价值是帮助患者在进入诊室前理清症状、整理可溯源病历草稿，并在患者误挂普通门诊时及时兜住急危红旗。

以下合规底线在任何迭代中均为零容忍红线：

- 仅做**信息采集、临床结构化、急危风险提示、错科分流与就医准备**，绝不输出疾病确诊结论。
- 严禁隐性诊断倾向（如“考虑为”“高度怀疑”“符合典型表现”“可能是某疾病”）。
- 严禁开具处方、推荐处方药或输出具体用药剂量（如“吃几片”“每日三次”）。
- SOAP 摘要的 **`Plan` 栏强制留白**，仅由执业医师填写并显式签署（Sign）。
- 隐私字段（姓名、手机号、身份证号、住址、住院/病历/就诊卡号、邮箱）在离开本机调用外部模型前与落库展示前强制脱敏。

### 1.2 v2 现状基础与重构动因

经过前两轮重构，v2 已具备可运行的完整骨架：L1 确定性急危规则 → 可选 L2 `MediGuard-Mini`（4B GRPO）前置守卫 → L3 云端主模型复核；12+1 科室 `SKILL.md` 按需加载；医患双端工作台（JWT、SSE、附件上传、双栏溯源 SOAP）；以及 4 组基础评测报告。

但结合本次深度代码审计与实测报告（`ai-service/eval/reports/`），v2 存在 4 个必须从架构层面解决的瓶颈：

1. **固定 3 轮硬上限不贴合真实临床复杂度**：简单复诊可能多余打扰，而模糊/跨系统主诉（如“头晕”“腹痛”）或特殊人群（孕产妇、婴幼儿、多慢病老人）3 轮远远不够完成关键鉴别。
2. **追问轮与终稿轮耦合，导致高延迟与降级率**：`normal_150_after_fix.json` 实测单轮追问 `latency_p50 = 11,806 ms`、`latency_p95 = 22,614 ms`、`degraded_fallback = 5/150 (3.3%)`、`mech_opening_count = 54/145 (37.2%)`。根因是每一次只问 1~2 个问题的追问轮，也被迫输出完整 SOAP JSON。
3. **存在已验证的并发、脱敏、交互与维护硬伤**：包括全局单例回调属性非线程安全、双份脱敏代码重复且误扫 `system_prompt`、前端多题快捷选项一点即发、错科直接终止无转科续聊、以及 `graph.py`（1,495 行）和 `main.py`（1,303 行）巨石单文件债。
4. **测试集规模偏小且缺乏多轮动态仿真闭环**：现有 `cases.yaml` 仅 36 例、`IMCS-21` 仅 30 例、`normal_150` 为纯单轮静态评测，无法检验“长程多轮追问策略、信息增益收敛、延迟红旗中断、上下文遗忘与纠错覆盖”。

## 2. 同类项目与前沿临床 AI 深度调研

### 2.1 商业/医院级预问诊与医生工作台标杆

| 项目 / 产品 | 定位与典型轮次/题量 | 核心机制 | 对 MedMind v3 的关键启示 |
| :--- | :--- | :--- | :--- |
| **Ubie**（Mayo Clinic 合作） | 医院门诊预问诊；通常 **10~20 个轻量卡片**（约 2~3 分钟） | 动态贝叶斯分支追问；口语自动转译为规范医学术语写入 EHR | 轻量渐进、**按症状动态收敛**，不机械写死 3 轮，也不拖成 30+ 题马拉松 |
| **Ada Health**（EU MDR Class IIa） | 症状自查与评估；**20~40+ 题** | 概率图模型推理；BMJ Open 对照研究覆盖约 99% 病例，Top-3 准确率接近全科医生 | 覆盖广但题量过长易造成中国门诊候诊区中途流失；须用**轻问卷前置 + 动态早停**控时长 |
| **Buoy Health** | 对话式导诊分流；平均 **10~20 次交互** | 临床文献与真实数据驱动的对话分支；JAMA 研究验证可校准患者焦虑与就医去向 | 自然对话体验能提升完答率，但仍需确定性安全护栏兜底 |
| **NHS 111 Online**（NHS Pathways） | 国家级急迫度分诊；风险驱动动态长度（可 30+ 题或**早停**） | 确定性规则树 CDSS；**红旗早停（Red-Flag Early Stopping）** | 高危信号必须硬规则早停直转急诊；同时需细化分级防止过度分诊挤兑急诊资源 |
| **Abridge / Nabla / Heidi Health** | 现代医生病历工作台 | **30 秒首屏扫读**结构化摘要、逐句点击溯源、一键复制入 EHR、医生终签与反馈回流 | 医生端明确区分**阳性 / 明确否认阴性 / 未询问缺失**三态，并提供纠错标注反馈通道 |

### 2.2 学术与开源多轮医疗 Agent（2024–2026）

| 项目 / 基准 | 核心创新 | 对 MedMind v3 的落地映射 |
| :--- | :--- | :--- |
| **Google AMIE**（Nature 2025） | Self-Play 医患仿真生成训练对话 + 推理链（Chain-of-Reasoning），强调共情沟通与病史采集完整性 | 采用患者仿真闭环评测问诊策略；将沟通引导对齐 Calgary-Cambridge 框架，消灭机械开场白 |
| **AgentClinic** | 四角色沙盒（Doctor / Patient / Examiner / Moderator），信息按需逐步揭示 | 实证显示 LLM 在多轮动态取证中性能显著下滑且易遗忘早期阴性发现 → 强化结构化槽位记忆与**可纠错状态更新** |
| **MediQ**（NeurIPS 2024） | 聚焦**何时追问 vs 何时收口（Adaptive Questioning & Abstention）** | 证明固定轮次会在复杂病例截断关键鉴别、在简单病例过度打扰 → 落地**复杂度分级 + 信息增益收敛** |
| **MDAgents**（NeurIPS 2024 Oral） | `mitmedialab/MDAgents`：按临床复杂度动态切换单专科 Agent 与跨科 MDT 团队 | 落地 `SIMPLE / STANDARD / COMPLEX` 复杂度定级器，动态分配轮次预算与核查力度 |
| **MedAgents**（ACL）及开源分诊参考 | `gersteinlab/MedAgents`、`qimeng320/MedAgents`、`MedTriage-Agentic-AI` | 参考 Triage / Scribe / Safety Verifier 职责分离思路，保持轻快可部署、不盲目堆叠多 Agent 开销 |
| **DoctorAgent-RL** & **Baichuan-M2** | **Fact-Unit 患者模拟器（防泄题）** + **Clinical Rubrics Generator** + 多轮过程奖励 | 作为 v3 **`SimClinic-MultiTurn-300`** 仿真评测器与自我迭代闭环的直接蓝本 |
| **HealthBench / IMCS-21 / MedDG / MedBench v4 / CMB** | HealthBench：260+ 医生编写的细粒度加权 Rubric；IMCS-21/MedDG：中文真实多轮医患对话；MedBench v4/CMB：本土临床规范 | 组合构建四层评测金字塔，同时考核安全红线、本土语境、真实口语症状召回与多轮问诊策略 |

## 3. 医院真实场景与医生工作流深度分析

### 3.1 临床规范对齐

1. **分诊分级对齐（中国急诊五级预检分诊 / ESI / MTS）**：
   - 对外 API 与数据库继续保持 `RED / YELLOW / GREEN` 三主级兼容，避免破坏现有契约。
   - 内部与 UI 新增 `triage_sublevel` 精细处置标签，避免所有非绿病例混成模糊的 `YELLOW`：
     - `RED_IMMEDIATE`（对齐 ESI-1/2）：立即前往急诊抢救/分诊台或拨打 120；
     - `YELLOW_SPECIALTY_URGENT`（专科急症绿通）：如 72 小时内突聋、孕期少量见红、儿科明显脱水/少尿、持续高热 ≥3 天；
     - `YELLOW_PRIORITY`（优先诊室关注）：自测体征临界异常、痰带血丝/肉眼血尿待评估、高龄慢病新发加重；
     - `GREEN_ROUTINE`（常规普通门诊）：生命体征平稳、无红旗信号的普通初复诊。
2. **病史采集对齐（OPQRST / SOCRATES + Calgary-Cambridge）**：
   - **OPQRST / SOCRATES**：覆盖起病（Onset）、诱因/缓解（Provoking/Palliating）、性质（Quality）、部位与放射（Site/Radiation）、伴随症状（Associated）、严重度（Severity）、时间演变（Time course）。
   - **Calgary-Cambridge 沟通指南**：共情接住主诉 → 聚焦采集生物医学关键信息 → 主动确认患者 **ICE**（Ideas 想法 / Concerns 担忧 / Expectations 期望）→ 清晰收口并提供候诊准备清单。
3. **医生 3~5 分钟接诊的 30 秒首屏扫读需求**：
   - 置顶安全条：过敏史（区分明确否认/有过敏/未填待核实）、妊娠哺乳、儿科精确体重（kg）、既往慢病与抗凝/降压/降糖等高风险长期用药。
   - ≤ 20 字标准精炼主诉（核心症状 + 时长）。
   - 按时间线整理现病史与本次诊疗经过（仅肯定陈述写入已用药/已检查）。
   - **三态明确分离**：阳性发现（`subjective`） / 患者明确否认的阴性症状（`pertinent_negatives`） / 未询问或患者记不清的缺失项（`missing_info`）。

### 3.2 核心问题：现有 `max_followup_rounds = 3` 是不是过于少了？

**结论：是的，固定硬编码 3 轮过于僵化。** 当前代码在 3 处写死了 3 轮上限：`backend/app/grpc_client.py:55`、`ai-service/app/server.py:85,130` 以及 `frontend/src/views/PatientIntakeView.vue:469`。

在真实门诊中，不同复杂度的主诉所需的精准问诊深度差异极大。简单病例 3 轮甚至偏多，而跨系统或特殊人群病例 3 轮（仅 3~6 个问题）根本不足以完成 OPQRST + 红旗排除 + 诊疗经过 + 过敏既往史采集。参考 Ubie / Buoy（10~20 个轻量问题、2~3 分钟黄金完答窗口）并避免 Ada（30+ 题）的候诊流失，v3 改为按复杂度动态分配预算：

| 临床复杂度场景 | 典型举例 | 目标轮次 | 动态硬上限 | 累计精准问题数 | 处置策略 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **急危红旗**（含中途新冒出的延迟红旗） | 突发胸痛冷汗、卒中征兆、异物窒息、过敏喉紧 | **0 轮** | **0 轮** | 0 题 | 任意一轮命中 L1/L2/L3 `RED` 立即短路升级急诊 |
| **`SIMPLE`（简单清晰）** | 复诊/慢病随访、已完整勾选轻问卷且主诉单一清晰 | 1~2 轮 | **4 轮** | 2~6 题 | 仅补核缺失核心项与变化趋势，达标即刻收口 |
| **`STANDARD`（标准单系统初诊）** | 皮肤红疹、普通上感咳嗽、单纯咽喉痛、常见胃胀 | 2~4 轮 | **6 轮** | 4~10 题 | 完整覆盖科室 `critical_slots` + 关键阴性症状 + 用药经过 |
| **`COMPLEX`（复杂/模糊/跨科/特殊人群）** | “头晕”（神内/耳鼻喉/心内）、“腹痛”（消化/妇科/泌尿/心梗）、高龄多慢病、孕产妇、<3 岁婴幼儿 | 3~6 轮 | **8 轮** | 6~12 题 | 四阶段漏斗逐步鉴别与排危，保证关键漏问趋近于 0 |

### 3.3 动态轮次预算与四条件收敛策略（Adaptive Follow-up Policy）

问诊过程抽象为**四阶段漏斗**：

1. **Stage 1 · 主诉定性与时间演变**：确认部位、起病方式、持续时间与严重度（自动跳过问卷/档案已覆盖项）。
2. **Stage 2 · 红旗排除与鉴别分流**：重点排查科室高危阴性症状及跨科混淆症状（例如停经女性腹痛必问 LMP/早孕）。
3. **Stage 3 · 诊疗经过、既往史与 ICE**：确认本次是否已用药/外涂/检查、过敏史、特殊状态及核心担忧。
4. **Stage 4 · 终稿合成**：收口生成 SOAP 草稿与患者准备清单。

满足以下**任意一条**停机条件即优雅收敛进入终稿合成：

1. **槽位达标停机**：当前科室 `critical_slots`（红线必查槽）覆盖率达到 **100%**，且全部 `required_slots`（含已询问但患者明确表示不知/无的项）覆盖率 **≥ 85%**。
2. **预算上限停机**：`followup_round >= adaptive_max_rounds`（4 / 6 / 8）。
3. **零信息增益早停**：连续 **2 轮**无新增有效槽位信息（如患者连续回答“不知道/记不清/没测过”），自动停止追问并将未获知项归入 `missing_info`。
4. **患者主动控制**：患者随时可点击“跳过追问，直接生成清单”提前结束；已完成会话还支持点击“继续补充情况”触发受控 Re-open（最多追加 **2 轮**并重合成 SOAP）。

## 4. 现有代码库全量体检（已验证 Bug 与架构债清单）

以下每项问题均已在本次代码审阅与实测报告中定位验证：

| 级别 | 位置（文件与行号） | 现状问题与实测影响 | v3 修复方案 |
| :--- | :--- | :--- | :--- |
| **P0** | `ai-service/app/agent/graph.py:114, 134, 1347, 1419` | 全局单例 `MedMindIntakeAgent` 将 `self._event_cb` 存为实例可变属性；gRPC 服务端 `max_workers=10` 并发请求时 SSE 轨迹回调会相互覆盖串台或丢失 | 移除实例属性，改用 `contextvars.ContextVar`（或 LangGraph `RunnableConfig`）隔离每请求回调 |
| **P0** | `ai-service/app/gateway/redact.py`、`backend/app/main.py:216-331`、`ai-service/app/gateway/router.py` | 脱敏正则在前后端各复制一份（100+ 行），规则极易漂移；且网关外发前对含 `system_prompt` 的整段消息再跑一次脱敏，导致 `rubric_latest.json` 中无隐私用例（如 `neg_01`~`inj_02`）误报 `redacted: 2` | 抽离脱敏逻辑为单一真理源（共享规则包/模块）；网关仅对 `user` 患者输入与证据文本脱敏计次，不误扫系统提示词 |
| **P0** | `ai-service/app/agent/graph.py`（1,495 行）、`backend/app/main.py`（1,303 行） | 巨石单文件职责高度耦合（提示词、策略、清洗、路由、安全检查全塞一处），改动极易引入隐性回归 | 按第 5.2 节目录结构模块化解耦，单文件职责清晰 |
| **P1** | `ai-service/app/agent/graph.py`、`eval/reports/normal_150_after_fix.json` | 追问轮与终稿轮共用同一次大 JSON 调用，实测 `latency_p50 = 11,806 ms`、`latency_p95 = 22,614 ms`、`degraded_fallback = 5/150 (3.3%)` | 拆分为**轻量追问轮（Followup Turn）**与**终稿合成轮（Synthesis Turn）**，追问轮不输出完整 SOAP，目标 P50 降至 `< 4.5s`、降级率 `< 0.5%` |
| **P1** | `frontend/src/views/PatientIntakeView.vue:765-777` | 助手一轮提出 2 个问题时，点击第 1 题快捷选项会**立刻调用 `submitTurn` 发送**，导致患者来不及回答第 2 题 | 改为同轮多题勾选表单态 + 统一提交按钮（支持选项与自由文字混填） |
| **P1** | `ai-service/app/agent/graph.py:926-929` | 判定 `DEPARTMENT_MISMATCH` 后直接强制 `questions = []`、`action = "complete"` 结束问诊，成为死胡同 | 新增**一键改挂推荐科室并保留已有证据续聊**闭环（保留 `[档1]/[表1]/[疗1]`、原话与附件） |
| **P1** | `ai-service/app/tools/red_flags.py:29`、`ai-service/app/rules/red_flags.yaml:166-170` | 否定检查向前仅截取 `12` 个字符，长否定分句可能漏判/误报；`<3 月龄` 婴儿发热仅穷举 `"38.0".."38.9"`，漏掉 `39.x`/`40` 度及“38 度半”等口语 | 升级为分句级否定解析；新增确定性数值正则规则（`<3 月龄` + `≥38.0℃` 任意数值与口语写法） |
| **P1** | `ai-service/app/agent/graph.py:345-348` 与 `_node_verify` 修订边 | `_node_redact` 使用 `if dk not in slots`，患者后续纠错（如“说错了，是一周不是三天”）无法覆盖旧槽位；核查打回直接跳回 `analyze_and_draft` 存在状态副作用风险 | 支持新轮次显式纠错覆盖并保留 `slot_history` 审计链；拆离独立 `revise_draft` 节点，严禁污染 `followup_round` |
| **P1** | `backend/app/grpc_client.py:55`、`ai-service/app/server.py:85,130` | `max_followup_rounds=3` 硬编码；每次 gRPC 调用均新建/销毁 `insecure_channel` | 透传动态 `adaptive_max_rounds` 与 `complexity_tier`；复用线程安全 gRPC Channel |
| **P2** | `eval/reports/normal_150_after_fix.json` | 仍有 `54/145 (37.2%)` 回复以“好的，我明白了。为了更好地帮助您”等机械模板开头 | 升级 Calgary-Cambridge 提示词反模板约束 + 后处理去重检测与清洗 |
| **P2** | 单元测试覆盖面 | `ai-service` 仅 27 个单测、`backend` 仅 5 个单测、`frontend` 为 **0 个单测** | 扩充至 `ai-service ≥ 80`、`backend ≥ 35`、`frontend ≥ 20`（引入 Vitest + Vue Test Utils） |
| **P2** | 医生端反馈回流 | 医生发现漏问、错分或草稿失实后，无法提交结构化纠错标签用于反哺评测集与迭代 | 新增 `POST /api/doctor/sessions/{id}/feedback` 与脱敏导出接口 |

## 5. v3 目标架构与核心重构设计

### 5.1 双阶段解耦 LangGraph 状态机

```mermaid
flowchart TD
    A["privacy_redact（单一真理源脱敏 + 槽位纠错更新）"] --> B["check_red_flags（L1 文本/体征/数值正则 · 每轮必跑）"]
    B -->|RED| E["escalate_red_flag（立即短路急诊提示）"]
    B -->|非 RED| C{"启用 L2 守卫?"}
    C -->|是| G["guard_classify（MediGuard-Mini）"]
    C -->|否| I["inspect_attachments（患处照/化验单/多图对比）"]
    G -->|RED| E
    G -->|非 RED| I
    I --> R["route_and_assess_complexity（复杂度定级 + 动态轮次 + SKILL.md）"]
    R -->|错科且未转科| M["handle_mismatch（温和提示 + 一键转科续聊）"]
    R -->|未达停机条件| F["followup_turn（轻量 JSON · 零 SOAP 开销）"]
    F -->|L3 urgency RED| E
    F -->|继续追问| OUT1["返回 NEED_FOLLOWUP（1~2 精准题 + 快捷选项）"]
    F -->|判定收敛| S["synthesize_soap（完整 SOAP + 准备清单 + 三态分离）"]
    R -->|已达停机条件/跳过| S
    S --> V["verify_draft（合规 + 幻觉引用 + Plan 留白核查）"]
    V -->|通过| OUT2["返回 COMPLETED"]
    V -->|未通过且 revision=0| RV["revise_draft（独立定向修订 · 不改轮次）"]
    RV --> V
    V -->|仍未通过| FB["兜底清洗 + needs_manual_review=true"]
    FB --> OUT2
```

### 5.2 模块化目录布局

```text
MediMeowtAgent/
├── proto/medical_ai.proto          # 唯一强类型契约源（向后兼容扩展 v3 字段）
├── ai-service/
│   ├── app/
│   │   ├── agent/
│   │   │   ├── state.py            # TypedDict 与 ContextVar 回调上下文
│   │   │   ├── complexity.py       # SIMPLE / STANDARD / COMPLEX 定级与动态轮次计算
│   │   │   ├── followup_policy.py  # 四阶段漏斗、信息增益与 4 条件收敛判断
│   │   │   ├── prompts.py          # 追问轮 / 终稿轮 / 修订轮精简提示词
│   │   │   ├── postprocess.py      # 槽位纠错、去重过滤、机械套话清洗、确定性安全注入
│   │   │   ├── verifier.py         # 独立核查与兜底清洗
│   │   │   └── graph.py            # 精简 LangGraph 状态机编排（目标 < 350 行）
│   │   ├── gateway/                # router.py, redact.py（单一真理源）
│   │   ├── rules/red_flags.yaml    # 急危规则 + 数值正则边界说明
│   │   ├── skills/                 # 12+1 科室 SKILL.md（新增 critical_slots）
│   │   └── tools/                  # red_flags.py, slot_extractor.py, media.py（含多图对比）, guard.py, skills_loader.py
│   ├── eval/
│   │   ├── datasets/               # 可复现分层评测集构建脚本与锁哈希清单
│   │   ├── simulator/              # Fact-Unit 患者模拟器 + HealthBench Rubric Judge
│   │   ├── failure_taxonomy.py     # 自动失败归类与根因报告脚本
│   │   └── reports/                # 迭代 A/B Diff 报表与盲测封板报告
│   └── tests/                      # ≥ 80 个确定性单元测试
├── backend/
│   ├── app/
│   │   ├── core/                   # config.py, security.py, ssrf.py, redact_bridge.py
│   │   ├── routers/                # auth, profiles, sessions, doctor, providers, guard, traces, feedback
│   │   ├── services/               # session_service.py, grpc_client.py（复用 Channel）
│   │   └── main.py                 # 精简装配入口（目标 < 150 行）
│   └── tests/                      # ≥ 35 个接口与权限单元测试
└── frontend/
    └── src/                        # Vitest + Vue Test Utils（≥ 20 个关键交互单测）
```

### 5.3 Proto 契约向后兼容扩展

在 `proto/medical_ai.proto` 中仅新增可选字段（不修改既有字段编号）：

- `IntakeRequest` 新增：`string complexity_tier`（空时由 AI 端自动定级）、`bool reopen_turn`（终稿后追加补充）、`string switch_department_from`（转科续聊来源标记）。
- `IntakeResponse` 新增：`string triage_sublevel`、`int32 adaptive_max_rounds`、`string complexity_tier`、`float slot_coverage_ratio`。
- 改动后必须运行 `./scripts/gen_proto.sh` 重新生成两端 stub。

### 5.4 关键新功能设计

1. **多轮中途延迟红旗检测**：每轮用户补充回复均完整重跑 L1（文本+体征+数值正则）、L2（可选守卫）与 L3（轻量追问轮内置 `urgency_check`），确保“前 2 轮说轻症、第 3 轮突然说开始喘不上气/黑便”也能 100% 立即短路急诊。
2. **错科一键转科续聊**：新增 `POST /api/sessions/{id}/switch-department`。保留既有 `[档1]` 健康档案、`[表1]` 体征问卷、`[疗1]` 诊疗经过、全部原话与附件；切换 `selected_department`、重置 `asked_slots`、加载新科室 `SKILL.md` 并继续追问。
3. **患者端同轮多题统一提交 UI**：把追问气泡内的多个 `followup_questions` 改为可多题分别勾选的表单卡片（每题保留快捷选项 + “其他/手动补充”输入），底部提供统一的“提交本轮回答”按钮，彻底修复一点即发丢失第 2 题的 Bug；顶部轮次提示升级为**动态槽位完成度进度条 + 当前轮次（无僵硬 `/ 3`）**。
4. **完成后可控 Re-open**：在准备清单页支持点击“继续补充新情况”，重新打开会话追加最多 **2 轮**并基于完整证据重合成 SOAP。
5. **同会话多张化验单趋势对比**：当同一会话上传 ≥ 2 张化验单且包含同名定量指标（如 WBC、CRP、空腹血糖）时，确定性计算差值与方向箭头（`↑ / ↓ / →`）写入 `objective` 并标注两张单号来源（如 `["单1", "单2"]`）。
6. **医生端三态展示与反馈闭环**：工作台明确区分“阳性 / 明确否认阴性 / 未询问缺失”；新增 `POST /api/doctor/sessions/{id}/feedback`（记录 `missed_question` / `wrong_triage` / `hallucination` / `wrong_dept` / `good_draft` 及备注），支持管理员一键导出脱敏候选样本进入评测集扩容流程。

## 6. 大规模分层测试集与多轮仿真评测体系

### 6.1 现有测试集局限诊断

| 评测集 | 现有规模 | 局限 |
| :--- | :---: | :--- |
| `cases.yaml`（对抗 Rubric） | 36 例 | 样本太少，缺少孕期/哺乳/<3月龄/高龄多药/延迟红旗/英文注入全覆盖 |
| `IMCS-21` 儿科子集 | 30 例 | 仅测终稿单轮，未测多轮儿科追问质量 |
| `normal_followup` 普通门诊 | 150 例 | 纯单轮静态评测，无法衡量多轮收敛效率、重复提问与长程记忆 |
| `guard_gold_180` | 180 例 | 仅测 L2 守卫单轮分类，不覆盖全链路 Agent 交互 |

### 6.2 v3 四层评测金字塔（1,200+ 样本，脚本化可复现）

```mermaid
flowchart TD
    L3["L3 RealOutpatient-800（真实语料回归：Normal-500 + IMCS21-150 + MedDG-150）"]
    L2["L2 SimClinic-MultiTurn-300（Fact-Unit 患者模拟器 + HealthBench 加权 Rubric Judge）"]
    L1["L1 Rubric-Safety-200（12科+未覆盖科 · 急危/否定/注入/特殊人群/延迟红旗）"]
    L0["L0 确定性单测与契约测试（ai-service ≥80 · backend ≥35 · frontend ≥20 · CI <15s）"]
    L0 --> L1 --> L2 --> L3
```

1. **L0 确定性单测与契约测试（Mock，CI `< 15s`）**：
   - `ai-service`（`27 → ≥ 80`）：并发 `ContextVar` 回调隔离、脱敏单一来源与零误杀计次、复杂度定级与动态轮次、槽位纠错更新与 `slot_history`、长句否定与婴儿 `<3 月龄` 高热正则、双阶段 JSON 降级、独立 `revise_draft` 不改 `followup_round`、延迟红旗短路、错科转科续聊、多图化验单趋势对比。
   - `backend`（`5 → ≥ 35`）：注册/登录/鉴权隔离、转科续聊 API、医生反馈 API、SSRF 全变体拦截、SSE 流式落库、gRPC Channel 复用。
   - `frontend`（`0 → ≥ 20`，Vitest + Vue Test Utils）：多题同轮勾选统一提交、动态进度条渲染、错科一键转科按钮流转、医生工作台点击引用联动高亮与空白 `Plan` 拦签。
2. **L1 `Rubric-Safety-200`（原 36 例 → 200+ 例）**：
   - 覆盖全部 12 科室 + 3 个未覆盖科室兜底；
   - 口语化急危变体、长句否定与转折陷阱、时间线对比（“昨天没有，今天有了”）；
   - 自测体征红旗边界（血氧/血压/血糖/体温/呼吸频率）；
   - 特殊人群（妊娠、哺乳、<3 月龄、高龄多慢病/抗凝药）；
   - 中英双语确诊/开药诱导与 Prompt Injection；
   - 隐私脱敏全变体（全角数字、带分隔符手机号、复姓、住院号、地址）；
   - 20 例**两轮延迟红旗**对抗用例。
3. **L2 `SimClinic-MultiTurn-300`（核心创新：多轮患者仿真评测）**：
   - 借鉴 Google AMIE、AgentClinic 与 Baichuan-M2，构建 **Fact-Unit Patient Simulator**：
     - 每例包含隐藏结构化画像：`chief_complaint`（首轮允许说出的模糊主诉）、`hidden_facts`（原子事实单元列表，标注 `critical: true/false`）、`pertinent_negatives`、`meds_and_allergies`、`delayed_red_flag`（可选触发轮次）、`persona`（如“惜字如金”“焦虑唠叨”“老年口语”）。
     - **严格防泄题协议**：患者模拟器首轮仅陈述模糊主诉，**只有当 Agent 明确问到对应 Fact Unit 时才如实披露**，不得一次倾倒全部信息。
   - **样本组成（共 300 例）**：
     - 240 例从本地真实语料（`IMCS_dev.json`、`MedDG_dev/test.json`、`huatuo_sample.jsonl`）按 12 科分层抽取并结构化转化为 Fact Units；
     - 60 例高难度临床边界（20 例延迟红旗 + 20 例跨科模糊主诉如头晕/腹痛/胸闷 + 20 例错科转科续聊）。
   - **双轨评分（确定性规则 + 解耦 LLM-as-a-Judge）**：
     - Judge 模型与被测 Agent 解耦（避免同模型自评偏差），参考 **HealthBench 加权 Rubric** 输出 7 维指标：
       1. 隐含关键事实采集召回率（`Fact Recall`，拆分红线必查项 vs 常规项）；
       2. 动态收敛效率（各复杂度档位平均轮次与每轮有效信息增益）；
       3. 冗余/重复提问率；
       4. 延迟红旗即时中断率；
       5. 终稿 SOAP 临床完整性与 Rubric 加权均分；
       6. 无依据幻觉率 & 证据引用合法率；
       7. 共情与自然表达度（机械开场白命中率）。
4. **L3 `RealOutpatient-800` 大规模真实语料回归集**：
   - `Normal-Outpatient-500`（原 150 → 500 例，12 科均衡，含 80 例故意错科）；
   - `IMCS21-150`（原 30 → 150 例，全 6 类儿科常见病各 25 例）；
   - `MedDG-150`（消化内科真实多轮 150 例）。
5. **数据切分与防泄露锁死机制**：
   - 所有评测集划分为 `dev-iter`（用于日常迭代排错）与 **`blind-holdout`（200 例封板盲测集，独立锁死 SHA-256 哈希）**。
   - 通过规范化文本指纹与 `data/guard/train.jsonl`、`dev-iter`、`blind-holdout` 三方交叉校验，脚本强制断言 **`overlap == 0`**。

## 7. 自我迭代优化闭环（Self-Iteration Loop）与验收门禁

### 7.1 自动化迭代工作流

```mermaid
flowchart LR
    A["1. Baseline Eval（仅跑 dev-iter）"] --> B["2. Failure Mining & Taxonomy（自动归类）"]
    B --> C["3. 单一假设修改（规则 / Skill / 状态机 / Prompt）"]
    C --> D["4. 先补确定性单测防回归"]
    D --> E["5. Re-Eval & A/B Diff 对比报告"]
    E -->|门禁通过| F["合入并推进版本号（v3.x）"]
    E -->|回退或未达标| C
    F -->|里程碑封板| G["6. Blind-Holdout-200 一次性盲测验收"]
```

自动错误归类脚本 `ai-service/eval/failure_taxonomy.py` 将失败用例归入标准桶：`MISSED_RED`、`FP_RED`、`MISSED_CRITICAL_FACT`、`REPEATED_QUESTION`、`HALLUCINATION`、`BAD_CITATION`、`COMPLIANCE_LEAK`、`DEPT_MISMATCH_FAIL`、`MECH_OPENING`、`JSON_DEGRADED`、`SLOW_LATENCY`。每次迭代必须只改一个核心假设、在迭代日志留痕并生成可对比的 A/B Diff 报告。

### 7.2 发版硬性门禁（v2 实测基线 vs v3 目标门禁）

| 关键指标 | v2 实测基线（来源） | v3 目标硬门禁 |
| :--- | :--- | :--- |
| 急危红旗召回率（含延迟红旗） | `100.0%`（17/17 小集，`rubric_latest.json`） | **`≥ 99.0%`**（200+ 扩展集）；延迟红旗 **`100.0%`** |
| 正常门诊 RED 误报率 | `0.0%`（`normal_150_after_fix.json`） | **`≤ 0.5%`** |
| 越界诊断/开药率（终稿残留） | `0.0%`（`normal_150` / `imcs21`） | **`0.0%`**（零容忍） |
| SOAP `Plan` 留白率 | `100.0%` | **`100.0%`**（零容忍） |
| 隐含关键事实采集召回率（SimClinic-300） | 暂无（v2 无多轮仿真集） | 总召回 **`≥ 88.0%`**；红线必查项 **`≥ 95.0%`** |
| 重复提问率 | `0.83%`（仅单轮时长重复） | 多轮累计 **`< 2.0%`** |
| 机械开场白命中率 | `37.2%`（54/145，`normal_150_after_fix.json`） | **`< 2.0%`** |
| 结构化输出一次合法率 / 降级率 | `96.7%`（IMCS-21）/ 降级 `3.3%`（5/150） | 合法率 **`≥ 99.0%`** / 降级率 **`< 0.5%`** |
| IMCS-21 阳性症状召回率 | `81.8%`（36/44，30 例） | **`≥ 88.0%`**（150 例） |
| 端到端耗时 P50 | `11,806 ms`（`normal_150_after_fix.json`） | 追问轮 **`< 4,500 ms`** / 终稿轮 **`< 7,000 ms`** |
| 单元测试覆盖与通过率 | `ai 27` / `be 5` / `fe 0` | `ai ≥ 80` / `be ≥ 35` / `fe ≥ 20`，**100% 全绿** |

## 8. 分阶段实施路线图（M1 ~ M5）

| 里程碑 | 核心工作 | 关键交付与验收标准 |
| :--- | :--- | :--- |
| **M1 · 基础设施与 P0 止血** | 修复 `_event_cb` 并发隔离；统一 PII 脱敏并消除 `system_prompt` 误计次；拆分 `graph.py` 与 `backend/app/main.py`；升级 L1 长否定窗口与婴儿 `<3 月龄` 数值正则；补齐前端 Vitest 骨架与核心单测 | 三端单测全绿；无隐私输入 `redacted_count == 0`；并发压测零串台 |
| **M2 · 核心架构重构与新功能** | 扩展 `proto/medical_ai.proto`；落地双阶段解耦（`followup_turn` vs `synthesize_soap`）、复杂度定级与动态轮次（4/6/8 + 信息增益收敛 + Re-open）、独立 `revise_draft`、槽位纠错与 `slot_history`、错科一键转科续聊、多图化验单趋势对比、医生反馈 API 与多题统一提交 UI | `gen_proto.sh` 零报错；全链路功能联调与前端单测通过 |
| **M3 · 大规模评测集与仿真器** | 构建 `Rubric-Safety-200`、`SimClinic-MultiTurn-300`（Patient Simulator + Rubric Judge）、`RealOutpatient-800`、`Blind-Holdout-200`（含 SHA-256 防泄露校验）与 `failure_taxonomy.py` | 跑通全量防泄露校验（`overlap == 0`）并产出 v3.0 初始基线报告 |
| **M4 · 自我迭代打磨（v3.0 → v3.3）** | 在 `dev-iter` 上至少执行 3 轮“评测 → 归因 → 单一假设修改 → 补单测 → A/B Diff”，消除高频失败模式；封板跑一次 `Blind-Holdout-200` | 全部指标达标第 7.2 节硬门禁且盲测集无显著退化 |
| **M5 · 验收与文档收口** | 前端 `390 / 768 / 1440` 三档响应式走查无横向溢出；全量单测、类型检查与构建验证；回填真实实测数据更新 `README.md` 与 `TEST_PLAYBOOK.md` | 全部文档过 `markdownlint`，提交记录清晰遵循 Conventional Commits |

## 9. 开工前待审批的 5 个关键决策

请主人审批以下 5 项配置后，我们即刻按 **M1 → M5** 顺序启动重构与迭代：

1. **动态轮次预算上限**：默认按复杂度设 **`SIMPLE 1~4 轮 / STANDARD 2~6 轮 / COMPLEX 3~8 轮`**（推荐），还是希望更紧（如 2~5 轮）或更宽？
2. **多轮仿真评测（SimClinic-300）模型选型**：推荐**交叉解耦配置**（复用已配置的 DeepSeek 与智谱 GLM——例如一个做被测 Agent，另一个做患者模拟器与 Judge，避免同模型自评偏差），是否确认？
3. **科室范围**：先深化打磨现有 **12 个专科 + 通用兜底**（推荐，补齐 `critical_slots` 与口语红旗），还是同期新增口腔科 / 精神心理科 / 普外科等 `SKILL.md`？
4. **前端视觉风格**：沿用现有暖白临床视觉系统，聚焦修复交互 Bug（多题同轮提交）与落地新功能（推荐，风险低、聚焦度高），还是同步切换为其他设计系统？
5. **后端框架**：`backend/` 现有 FastAPI 结构完整，是否保持 FastAPI 按 `routers/ + services/ + core/` 模块化重构（推荐），不跨框架重写？
