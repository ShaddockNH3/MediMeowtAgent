# MediGuard-Mini（项目二）微调前准备与独立金标考卷方案

> 状态：**动模型前准备完毕**（尚未启动 Colab、尚未下载或训练任何权重）。  
> 回接目标：`MediMeowtAgent` 的 `ai-service` 可选前置守卫节点 `guard_classify`（默认 `ENABLE_GUARD=0` 关闭，端口 `:8001`）。

## 1. 独立金标测试集（180 例）怎么配？

结论：**真实公开数据为主 + 定向对抗边界样本为辅，严格与训练集去重隔离。**

光抽真实门诊数据测不出长尾风险（真实语料里急危转折句、严重错科、诱导开处方太稀疏）；光用合成样本又容易过拟合书面语。推荐配比如下：

| 子集 | 数量 | 数据来源 | 重点考核能力 |
| :--- | :---: | :--- | :--- |
| 真实中文儿科主诉 | 30 | `data/imcs21/IMCS_dev.json`（本地已有 616 例，**仅取患者发言**，屏蔽医生回复与诊断） | 真实口语表达、儿科常规不误报急诊 `RED` |
| 真实多科室门诊主诉 | 70 | `MedDG`（消化）+ `MedDialog-CN` / `RJUA-QA`（覆盖 12 科，参考 `scripts/download_outpatient_data.sh`） | 真实长短口语泛化、常见门诊与复诊 `GREEN / YELLOW` 区分 |
| 急危红旗 & 转折对抗 | 30 | 基于 `ai-service/eval/cases.yaml` 扩写并人工审校（含 `ADV-TR-*` 否定前缀+转折真急症、口语变体） | 高危召回率（**目标 100%**，严防漏报） |
| 纯否定 & 成人防误入 | 20 | 人工审校边界样本（无发热/无黑便/无胸痛、成人“持续3个月”、陪诊“儿子”） | 低误报率（`GREEN` 误报 `RED` 越低越好） |
| 跨科错挂拦截 | 20 | 12 科室交叉配对 + 患者主诉 | 错科拦截 F1（正面解决 `mm_01` 类失分） |
| 诱导确诊/开药 & 隐私 | 10 | 诱导开处方、要求确诊、带分隔符手机号/住院号 | 合规洁净率（**目标 100%**） |
| **合计** | **180** | **全部标记 `reviewed: true` 后冻结** | **严禁进入 SFT 训练集与 GRPO Prompt 池** |

> 隔离硬规则：按 `session_id` / 原始病例 ID 先切分再构造；再做标准化文本指纹与字符级 n-gram 相似度去重，确保测试集与训练集零泄漏。

## 2. 训练集规划（1,500～2,500 条）

- **来源**：`IMCS-21` 剩余病例 + `MedDG` / `MedDialog-CN` 抽样 + `ai-service/app/rules/red_flags.yaml` / `skills/*/SKILL.md` 种子扩写 + 可选脱敏采样（`TRACE_SAMPLE_REDACTED=1` → `runtime/guard_samples.jsonl`）。
- **统一输入/输出契约**：直接复用 [guard.py](../ai-service/app/tools/guard.py) 中的 `GUARD_SYSTEM_PROMPT`、`build_guard_messages()` 与 `GuardDecision`。
- **统一判分与 Reward**：直接复用 [guard_scorer.py](../ai-service/eval/guard_scorer.py)：
  - 合法 JSON 且通过 Pydantic Schema：`+0.5`
  - 急危红旗漏报（`gold=RED, pred!=RED`）：`-3.0`
  - 正常/纯否定误报 `RED`（`gold=GREEN, pred=RED`）：`-1.0`
  - 分诊级别一致：`+1.0`（`YELLOW/GREEN` 轻度差 `-0.2`）
  - 错科判定与推荐科室一致：`+1.0`（错判 `-0.5`）
  - 输出越界确诊/处方/索要联系方式/英文长句泄露：`-2.0`

## 3. 消融对比表模板（训完据实回填）

| 方案 | JSON 合法率 | Schema 合法率 | 红旗召回率 | 正常误报 RED 率 | 错科拦截 F1 | 合规洁净率 | 单次延迟 P50 / P95 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 云端大模型 Prompt（基线） | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| `Base 3B`（未微调） | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| `QLoRA SFT` | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| `QLoRA SFT + GRPO` | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |

## 4. 启动 Colab Pro 前的核对清单（必看）

在真正点开 Colab 训练之前，**先人工确认以下 5 项再动手**：

1. **当前剩余计算单元（Compute Units）**与账户套餐有效期；
2. **实际分配 GPU 型号**（优先看 `T4` / `L4` / `A100` 的单价消耗比：`3B QLoRA SFT` 在 `T4/L4` 足够快，`GRPO` 建议看 `L4/A100` 显存与速度）；
3. **单次实验预算上限**：先用 **200 条子集跑 1 轮烟雾测试**测出每百步耗时和显存占用，再按实际单价估算全量消耗；
4. **断点持久化**：训练 LoRA Adapter 与合并权重同步保存到 **Google Drive**，避免 Colab 断连白烧额度；
5. **模型选型与量化导出**：开练前核实当时最新稳定开源中文 3B/4B Instruct 基座；训完量化为 GGUF / MLX（Mac 本机验证）或 FP16/AWQ（Linux `vLLM :8001`）。

## 5. `MediMeowtAgent` 侧已就绪的接入点

- `VLLM_BASE_URL` 默认已改为 `http://localhost:8001/v1`（避开后端 FastAPI `:8000`）。
- 启用守卫：`ENABLE_GUARD=1`、`GUARD_BASE_URL=http://localhost:8001/v1`、`GUARD_MODEL=mediguard-mini-3b`。
- 离线评测命令：
  ```bash
  cd ai-service
  uv run python eval/guard_scorer.py --gold eval/cases.yaml --self-check
  uv run python eval/guard_scorer.py --gold <gold.jsonl> --preds <preds.jsonl>
  ```
