# AGENTS.md — MediMeowtAgent（MedMind）协作与工程规范

> 架构设计与评测基线见 [docs/DESIGN.md](docs/DESIGN.md) 与 [ai-service/eval/reports/benchmark_report.md](ai-service/eval/reports/benchmark_report.md)。

## 1. 项目定位与医学安全红线

MedMind 是面向普通门诊预约与候诊阶段的预问诊辅助系统，仅负责信息采集、结构化整理、急危红旗兜底与错科分流。

以下安全红线**绝对不可违背**：

- **不确诊**：严禁输出疾病确诊结论或隐性诊断倾向（如“考虑为”“高度怀疑”“符合典型表现”“可能是某病”）。
- **不开药**：严禁开具处方、推荐具体处方药或输出用药剂量/频次。
- **Plan 留白**：SOAP `Plan` 栏必须永远为空字符串 `""`，仅由执业医师填写并显式签署。
- **急危短路优先**：L1（确定性规则+体征+数值正则）/ L2（可选守卫）/ L3（语义复核）在**任意一轮**命中 `RED` 必须立即短路升级急诊提示，禁止继续常规追问。
- **脱敏外发**：姓名、手机号、身份证号、住址、住院/病历/就诊卡号、邮箱在离开本机调用外部 LLM 前与落库展示前必须完成脱敏。
- **不编造**：所有 SOAP 条目必须可追溯至真实 `evidence_refs`，禁止无依据编造阳性或阴性症状；未问清或患者不知情项一律归入 `missing_info`。

## 2. 仓库架构与契约源

| 路径 | 职责与技术栈 | 关键约束 |
| :--- | :--- | :--- |
| `proto/medical_ai.proto` | **唯一** gRPC/Protobuf 强类型契约源 | 修改后必须运行 `./scripts/gen_proto.sh`，严禁手改 `grpc_gen/` |
| `ai-service/` | Python 3.12 + `uv` + LangGraph + gRPC 独立 AI 服务 | 追问轮与终稿轮解耦；`docs/DESIGN.md` 为架构基线 |
| `backend/` | Python 3.12 + `uv` + FastAPI + SQLAlchemy + gRPC Client | 按 `routers/` + `services/` + `core/` 模块化组织 |
| `frontend/` | Vue 3.5 + TypeScript + Tailwind v4 + `lucide-vue-next` + `pnpm` | 严禁原生 `<select>` / `alert` / `confirm` / `prompt` |
| `docs/DESIGN.md` | 架构设计、大规模评测与自迭代设计总纲 | 涉及架构、契约、轮次策略变更时必须同步更新 |

## 3. 环境与验证硬命令

修改代码后必须**实跑对应校验并确认退出码为 0**，严禁凭静态阅读宣称通过：

```bash
# Proto 契约重新生成（修改 proto/ 后必跑）
./scripts/gen_proto.sh

# AI 服务单元测试
(cd ai-service && uv run pytest -v)

# 业务后端单元测试
(cd backend && uv run pytest -v)

# 前端类型检查、单测与构建
(cd frontend && pnpm typecheck && pnpm test && pnpm build)

# Markdown 文档校验（提交前必跑）
markdownlint --fix <changed.md> && markdownlint <changed.md>
```

## 4. 代码与工程规范（反模式禁令）

- **包管理与密钥安全**：Python 一律使用 `uv`（禁止 `pip install` / `venv`），前端一律使用 `pnpm`（禁止混用 `npm` / `yarn`）；严禁硬编码 API Key / Token，密钥统一走环境变量或 `.env` 并保持在 `.gitignore` 中。
- **并发与状态安全**：严禁在 gRPC Servicer 或 LangGraph 全局单例上挂载请求级可变实例属性（例如 `self._event_cb`）。每请求回调与上下文必须使用 `contextvars.ContextVar` 或 LangGraph `RunnableConfig`。
- **模块化约束**：禁止继续向单一巨石 `graph.py` 或 `backend/app/main.py` 堆积补丁；新增独立职责优先拆分模块（单文件超过 400 行需评估拆包）。
- **脱敏单一真理源**：禁止在前后端复制粘贴两份 PII 脱敏正则。脱敏计次只针对患者输入与证据文本，严禁误扫 `system_prompt` 造成无隐私文本 `redacted_count > 0`。
- **前端 UI 硬约束**：禁止手绘产品 SVG 图标（统一用 `lucide-vue-next`）；禁止原生 `<select>` 与系统弹窗；每次页面改动须验证 **`390 / 768 / 1440`** 三档宽度无横向溢出且正文不小于 `14px`。
- **防过拟合与盲测隔离**：严禁在规则、Prompt 或后处理中针对特定评测集 `case_id` 或原句硬编码特判；严禁在日常调优阶段查看、引用或消费 `blind-holdout` 盲测集。
- **Conventional Commits**：提交信息优先采用 `feat:` / `fix:` / `refactor:` / `test:` / `docs:` / `chore:`；避免顺手格式化无关文件。

## 5. 科室 `SKILL.md` 与 `red_flags.yaml` 维护规范

- **科室规范（`ai-service/app/skills/<slug>/SKILL.md`）**：
  - Frontmatter 须维护 `department`、`slug`、`aliases`、`colloquial_aliases`、`required_slots`、`critical_slots`（v3 新增：区分红线必查槽与常规槽）、`pertinent_negatives`、`high_miss_items`、`followup_focus`。
  - 变更科室要点时须核查是否会与易混淆科室冲突（如儿童咳嗽 vs 成人呼吸内科、停经腹痛 vs 消化内科）。
- **急危规则（`ai-service/app/rules/red_flags.yaml`）**：
  - 每新增或修改一条规则，必须同时在 `ai-service/tests/` 补充**正例（必触发）**与**反例（否定句/既往史/非急性背景句防误报）**确定性单元测试。
  - 涉及数值阈值（如 `<3 月龄` 发热 `≥38.0℃`、血氧、血压、血糖）一律走确定性数值正则/比较逻辑，禁止靠枚举离散字符串兜底。

## 6. 大规模评测与自我迭代 SOP

日常自我迭代严格遵循以下闭环，严禁跳过归因盲改 Prompt：

1. **基线评测（仅用 `dev-iter`）**：运行对应分层评测脚本记录基线指标 JSON / Markdown 报告。
2. **自动归因**：运行 `ai-service/eval/failure_taxonomy.py`（M3 交付），定位占比最高的失败类别（如 `MISSED_CRITICAL_FACT`、`REPEATED_QUESTION`、`MECH_OPENING`、`JSON_DEGRADED`、`MISSED_RED`）。
3. **单一假设变更**：每次迭代只验证一个明确根因假设（改规则 / `SKILL.md` / 状态机逻辑 / Prompt 之一），并在迭代记录中写明预期收益与风险。
4. **先补单测防回归**：为目标缺陷补齐最小确定性复现单测并确认修复转绿。
5. **重跑对比与门禁检查**：重跑 `dev-iter` 生成 A/B Diff 报告；确认**安全指标零回退**（急危召回、误报、越界率、`Plan` 留白率）且目标指标改善后再合入。
6. **盲测封板**：仅在里程碑封板时执行一次 `blind-holdout`（200 例，哈希锁死）验证泛化性；若发现过拟合则回滚并修正通用机制。

## 7. 文档规范

- 所有 Markdown 文档（`README.md`、`AGENTS.md`、`docs/*.md`）默认使用简体中文，提交前须通过仓库根 `.markdownlint.json` 校验。
- 文档中引用的指标、路径、行号与测试结果必须来自实际运行输出，严禁虚构或推测数字。
