# MediGuard-Mini 微调前整改方案与执行记录

> 目标：在启动 Colab `Qwen3.5-4B` 微调（QLoRA SFT + GRPO）之前，修完代码侧降级漏洞、消除数据集模板泄漏与高危噪声标签、对齐评测口径，并补齐可复现的训练与对照评测脚手架。
>
> 基线分支：`refactor`（起始提交 `adf5e4a`，`ai-service` 单测 `21 passed`）。

## 1. 问题诊断与整改矩阵

| 编号 | 优先级 | 问题描述 | 风险影响 | 整改动作 | 验收标准 |
| :--- | :---: | :--- | :--- | :--- | :--- |
| R1 | P0 | `router.py` 的 `_resolve_chain()` 在处理 `override` 后仍追加云端服务商 | 本地守卫 `:8001` 宕机/超时时静默回落云端（违背降级跳过原则，多耗 25s 与账单） | 给 `ProviderConfig` 新增 `allow_failover: bool = True`（守卫强制 `False`）；新增 `extra_body` 与 `max_tokens` 支持 | 新增真实网关单测：守卫失败时绝不调用云端服务商 |
| R2 | P0 | `guard.py` 与 `router.py` 未支持关闭思考模式与输出上限 | `Qwen3.5-4B` 可能输出 `<think>` 导致 JSON 截断或 P95 延迟飙升 | `run_guard_classify()` 传 `max_tokens=256`；`load_guard_provider()` 支持 `GUARD_DISABLE_THINKING`（默认 `1`）注入 `chat_template_kwargs.enable_thinking=False`，不支持时安全重试；默认模型名更新为 `mediguard-mini-4b` | 单测验证参数透传与 `extra_body` 兼容性回退 |
| R3 | P0 | `cases.yaml` 中 `neg_03` 金标科室矛盾；180 例金标仍有 93 条未复核真实样本含疑似急危/跨科项 | 云端及微调模型合理输出 `急诊科`/`消化内科` 被误扣分；漏标急危污染金标召回率 | 修正 `neg_03` 为 `expect_dept_match: false, expect_suggested: "急诊科"`；生成待人工复核清单 `data/guard/gold_review_queue.jsonl`（不擅自替医生武断修改存疑临床病例） | `gold` 中 `neg_03` 修正生效；复核清单列出全部待审项与命中原因 |
| R4 | P0 | `train.jsonl` 与 `val.jsonl` 合成样本模板 100% 重叠 | `val` loss / reward 虚高，早停与选 Checkpoint 失真 | 在 `build_guard_dataset.py` 中引入 `group_id`（模板词干），按组整块切分 `train`/`val` | `template_group_overlap_train_val == 0` |
| R5 | P0 | 真实来源样本仅靠 L1 过滤后自动标 `GREEN`，混入 143 条疑似高危/出血/抽搐/气促噪声 | 小模型学到“真实口语即便出血/抽搐也是 GREEN” | 增强 `build_guard_dataset.py` 高危与年龄异常过滤正则，宁可剔除未复核可疑样本也不污染 `GREEN`；将剔除样本导出供后续人工标注扩充 `RED`/`YELLOW` 真实集 | `train`/`val` 真实 `GREEN` 样本零明显高危词漏网 |
| R6 | P1 | `RED` 样本 `suggested_department` 在 `急诊科` 与专科间按 70/30 随机摇摆 | 人为注入标签冲突，模型困惑 | 所有 `RED` 样本统一输出 `suggested_department: "急诊科"`，并确定性计算 `department_match` | `train`/`val` 中 `RED` 样本 100% 指向 `急诊科` |
| R7 | P1 | `GRPO` 提示池直接复制全量 `train`（近 90% 简单 `GREEN`），且缺乏跨 12 科封存盲测集 | GRPO 组内奖励方差低浪费算力；180 例金标无其他 10 科真实样本 | 先从 `MedDG_test.json`、`Huatuo26M-Lite` 其余 10 科、`IMCS_dev` 独立划出 `holdout_blind.jsonl` 与 `reserved_holdout_ids.json`（零泄漏隔离）；构建均衡难例版 `grpo_prompts.jsonl`（另保留 `grpo_prompts_full.jsonl`） | `holdout_blind` 与 `gold`/`train`/`val` 三重零泄漏；`grpo_prompts` 难例占比显著提升 |
| R8 | P1 | `guard_scorer.py` 中 `RED` 漏报仍可拿科室 `+1.0` 抵消惩罚 | 压制 `RED` 漏报力度偏弱 | `missed_red=True` 时不再加科室匹配分（`dept_match_ok=False`，不再 `+1.0`） | 单测验证 `gold=RED, pred=YELLOW` 得分严格低于 `-2.0` |
| R9 | P1 | `run_guard_baseline.py` 无法直接评测本地/Colab OpenAI 兼容端点；缺少微调训练脚本 | 无法用统一脚本跑 `Base / SFT / GRPO` 消融对比，启动 Colab 缺少脚手架 | 给 `run_guard_baseline.py` 增加 `--base-url`/`--model`/`--api-key`/`--disable-thinking`/`--max-tokens` 与分项指标；新增 `ai-service/training/`（SFT、GRPO、LoRA 合并导出、说明文档） | 脚本语法校验通过，`--dry-run` 可验证训练数据加载与 Reward 契约 |
| R10 | P2 | `/data/` 被 `.gitignore` 忽略导致数据清单无法随仓库追踪 | 换机或上 Colab 时难以核对数据版本与哈希 | 生成 `dataset_manifest.json`（含 SHA256 与泄漏审计），并同步一份无原始患者文本的快照至 `ai-service/eval/dataset_manifest.snapshot.json` | 快照不含原始对话文本且完整记录哈希与统计 |

## 2. 本次不自动替代人工的边界说明

- **真实病例临床金标裁定**：对于 `guard_gold_180.jsonl` 中 `reviewed: false` 的真实患者原话（例如黑便是否涉及铋剂、血丝伴血块是否升 `RED`、39.4℃ 发热是否标 `YELLOW`、婴儿舌头发紫等），本整改仅修正明确逻辑矛盾（`neg_03`），其余真实病例一律导出到复核队列 `data/guard/gold_review_queue.jsonl` 保持 `reviewed: false`，待人工确认后写入 `CLINICAL_LABEL_OVERRIDES` 再重建金标。
- **不在本机 Mac 强行安装重型训练依赖**：`ai-service/training/` 脚本面向 Colab / Linux GPU（TRL + PEFT + BitsAndBytes），本机仅做语法检查与数据加载干跑验证。

## 3. 执行与验证清单

1. [x] 修改 `router.py`、`guard.py` 并补充 `test_guard_slot.py` 真实网关回落与参数单测（注：`max_tokens=256`、`enable_thinking=False`、`allow_failover=False` 统一收敛在 `load_guard_provider()` 中，保持 `LLMGateway` Mock 桩签名向后兼容）。
2. [x] 修正 `cases.yaml` 的 `neg_03` 与 `build_guard_gold.py`，重建 `guard_gold_180.jsonl` 并导出 `gold_review_queue.jsonl`（93 条待审，其中 26 条 `HIGH` 优先级）。
3. [x] 升级 `build_guard_dataset.py`（模板分组切分、噪声清洗、统一 `RED`→`急诊科`、封存跨 12 科 `holdout_blind.jsonl`、均衡难例 `grpo_prompts.jsonl`、manifest SHA256 快照）。
4. [x] 升级 `guard_scorer.py`（`missed_red` 禁加科室分）与 `run_guard_baseline.py`（支持自定义端点与分项统计），用已有 `guard_cloud_baseline_preds.jsonl` 零 API 成本重算对比基线（`guard_cloud_baseline_v2`）。
5. [x] 新增 `ai-service/training/` 脚手架（`train_sft.py`、`train_grpo.py`、`export_merge.py`、`README.md`）。
6. [x] 更新 `docs/MEDIGUARD_MINI_PLAN.md` 记录本次整改状态。
7. [x] 全量实跑验证：`uv run pytest`、数据集零泄漏与 Reward=2.5 自检、`gold`/`holdout_blind` 评分器自检、`py_compile` 与 `--dry-run`。

## 4. 实跑验收结果（2026-12-25）

| 验收项 | 整改前 | 整改后 | 状态 |
| :--- | :---: | :---: | :---: |
| `train` / `val` 合成模板组重叠 | 100%（9/9、5/5、7/7、4/4） | **0** | 通过 |
| `train` / `val` 真实 `GREEN` 可疑高危命中 | 143 条 | **0**（共隔离 431 条至 `excluded_real_suspicious.jsonl`） | 通过 |
| `RED` 样本非 `急诊科` 标注数 | 22 条（70/30 随机） | **0**（统一 `急诊科`） | 通过 |
| `gold` / `holdout_blind` / `train` / `val` 文本泄漏 | 无 `holdout_blind` | **全部为 0** | 通过 |
| 跨 12 科封存盲测集 | 0 条 | **120 条**（`MedDG_test` 40 + `Huatuo` 10 科 60 + `IMCS-21` 20，自检满分 `2.5`） | 通过 |
| `grpo_prompts.jsonl`（均衡难例池） | 1,668（89.5% `GREEN`） | **615**（`RED 76` / `YELLOW 84` / `GREEN 455` 含边界难例） | 通过 |
| 云端基线离线重算（`guard_cloud_baseline_v2`） | `avg_reward=2.0278`, `dept_acc=95.5%` | `avg_reward=2.0222`, `dept_acc=94.9%`, `RED=35/37` | 已对齐新规则 |
| `ai-service` pytest | `21 passed` | **`23 passed in 0.79s`** | 通过 |
| 训练脚本 `py_compile` + `--dry-run` | 无脚本 | SFT（1,608/222）与 GRPO（615）全部通过 | 通过 |
| 金标待人工复核队列 | 未导出 | `data/guard/gold_review_queue.jsonl`（93 条未审，26 条 `HIGH`） | 待主人勾审 |

## 5. 进入 Colab 微调前仍需主人拍板的两件事

1. **快速过一遍 `data/guard/gold_review_queue.jsonl` 的 26 条 `HIGH` 优先级真实样本**（例如 `imcs_10174672` 舌头发紫、`meddg_1545` 便血、`imcs_10042832` 幼儿黑便、`imcs_10096383` 39.4℃ 等），确认后写入 `build_guard_gold.py` 的 `CLINICAL_LABEL_OVERRIDES` 并重跑一次重建。
2. **（强烈建议）从 `data/guard/excluded_real_suspicious.jsonl`（431 条）里人工挑 40~80 条真实 `RED`/`YELLOW` 患者原话补进训练集**，打破当前 `RED` 100% 为合成模板的局限；然后即可按 `ai-service/training/README.md` 启动 Colab 200 条烟雾测试与正式微调。
