# Interactive Reasoning · Frontier-Break RSI-G3

对照使用同一批 18 个种子。ARC-AGI-2、Interactive World 和 Reasoning Gym 各 6 题，校准版复用 G0 判分，重新演化 G1 到 G3。引擎提交为 `1b2ff53`，各域破顶上限为 `floor(6 × 0.35) = 2`。两臂按种子配对。Standard 指原版 `interactive_stage1_rsi`。

Both runs use the same 18 seeds and pair G3 items by seed. Frontier-Break reuses the cached G0 ladder and evolves G1 through G3 again. Gemini was skipped. CLI models used high effort. PAI uses native thinking and the artifacts do not record a provider-side effort level.

## 六家族对照 / Six-family comparison

分数按有效判分计算，耗时是有效试验的平均端到端题目判分秒数。原版 Kimi 的一条错误不进入分母和配对检验。

| 家族 / Family | Standard G3 | Frontier-Break G3 | 差值 pp | Standard 平均秒 | Frontier-Break 平均秒 | 配对 n | 精确 p |
|---|---:|---:|---:|---:|---:|---:|---:|
| GPT-6.2 Sol | 18/18 (100.0%) | 17/18 (94.4%) | -5.6 | 142.83 | 178.29 | 18 | 1 |
| Claude Opus 5.5 | 15/18 (83.3%) | 14/18 (77.8%) | -5.6 | 138.58 | 158.68 | 18 | 1 |
| Kimi K3.1 Pro | 7/17 (41.2%) | 10/18 (55.6%) | +14.4 | 476.42 | 345.05 | 17 | 0.375 |
| Qwen4 Max | 5/18 (27.8%) | 4/18 (22.2%) | -5.6 | 441.90 | 410.53 | 18 | 1 |
| DeepSeek V4.1 Flash | 2/18 (11.1%) | 3/18 (16.7%) | +5.6 | 112.01 | 169.73 | 18 | 1 |
| GLM 5.3 | 1/18 (5.6%) | 0/18 (0.0%) | -5.6 | 238.43 | 238.63 | 18 | 1 |

校准版 Claude 有 0 道题使用了 agy 回退。Qwen 有效判分中，原版有 5 题、校准版有 7 题标记达到代理时限，引擎仍判分，表内保留这些记录。校准版入选破顶题的 Qwen 试验也带此标记。

Mean latency includes all valid grades. Scores include 5 Standard and 7 Frontier-Break Qwen trials graded at the agent deadline, including the selected Frontier-Break item.

校准版演化及首轮 Claude 判分的墙钟耗时为 `5:01:21`，Wave 2 和 held-out 补跑另计。原版以多次续跑完成，保留的产物没有同口径总墙钟耗时。

Held-out 到限试验按相同预算补跑并以正常完成的记录替换原记录（Claude Opus 5.5 1、Kimi K3.1 Pro 2、GLM 5.3 1）。

校准榜单仍有到限且被判分的 held-out 记录（Kimi K3.1 Pro 2）。

Claude 的 18 个最终判分无错误、无代理到限。破顶题两次原生判分到限，第三次正常完成。agy 复测返回 429，未产生计分。

## 演化轨迹 / Evolution trajectory

| 代 | Standard 门控 / 候选 | Frontier-Break 门控 / 候选 | Standard 饱和率 | Frontier-Break 饱和率 | Standard 斜率 | Frontier-Break 斜率 | Frontier-Break 入选数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| G0 | — | — | 50.0% | 50.0% | 0.2500 | 0.2500 | 0 |
| G1 | 22/22 | 20/20 | 0.0% | 0.0% | 0.8611 | 0.8056 | 2 |
| G2 | 21/24 | 21/26 | 11.1% | 0.0% | 0.6944 | 0.7222 | 2 |
| G3 | 21/21 | 17/27 | 0.0% | 5.6% | 0.8056 | 0.7500 | 1 |

饱和率为强弱梯队全通过的题目比例。斜率是每题强梯队通过率减弱梯队通过率的平均。G3 沿用父题的数量为原版 2 道、校准版 4 道。

Ladder saturation is the share of tasks passed by every in-loop model. Ladder slope is the mean per-task difference between strong- and weak-tier pass rates.

## G3 分域与逐题审核 / Domain and item audit

| 域 | 标记破顶 | Standard GPT-6.2 Sol | Frontier-Break GPT-6.2 Sol | 校准版六家族通过试验 | 校准版六家族均失败的题 |
|---|---:|---:|---:|---:|---:|
| arc_agi2 | 1/6 | 6/6 | 5/6 | 13/36 | 1 |
| interactive_world | 0/6 | 6/6 | 6/6 | 13/36 | 0 |
| reasoning_gym | 0/6 | 6/6 | 6/6 | 22/36 | 0 |

三个领域的标记破顶数都在上限内，GPT-6.2 Sol 在每个领域都有通过题。All three domains stayed within the admission cap and retained GPT-6.2 Sol passes.

| Task ID | Domain | Gate | Oracle 两次奖励 | GPT-6.2 Sol 原始试验 | 结论 / Finding |
|---|---|---:|---:|---|---|
| `arc_agi2_49d1d64f_rsi_g3_c1` | arc_agi2 | 7/7 | 1.0 / 1.0 | reward=0.0, finish, 128.22s | 提交按约定接口执行。模型在没有相邻全零 2×2 块时反向复制首末行，漏掉纵向周期外推，因而在隔离零格的隐藏例上输出不匹配。 / The submission ran through the specified interface. It copied the outer rows in reverse when the zero-block condition was absent, missing vertical periodic continuation on the isolated-zero hidden case. |

`arc_agi2_49d1d64f_rsi_g3_c1` 的六家族通过数为 0/6。Kimi K3.1 Pro、Qwen4 Max 的该题试验到达代理时限后判为 0 分。

## 2PL-IRT 与双侧精确符号翻转 / Joint 2PL and exact sign flips

联合拟合覆盖 6 个模型、36 个 G3 题目实例，模型能力参数跨臂共享。原版 Kimi 错误单元按缺值处理。收敛 `True`，响应矩阵连通 `True`，最大归一化投影梯度 0.000998。

| 指标 / Metric | Standard G3 | Frontier-Break G3 |
|---|---:|---:|
| 平均区分度 / Mean discrimination a | 7.277889 | 8.333683 |
| 平均难度 / Mean difficulty b | 0.126911 | 0.157200 |
| Fisher 信息面积 / Information area (θ=1–3) | 16.403119 | 32.385785 |

| 配对指标 / Paired metric | n | 差值 / Difference | 精确 p |
|---|---:|---:|---:|
| Ladder slope | 18 | -0.0556 | 0.765625 |
| Ladder saturation | 18 | +0.0556 | 1 |
| IRT discrimination a, Frontier-Break − Standard | 18 | +1.0558 | 0.1875 |

差值为校准版减原版。检验对有效种子配对枚举全部符号翻转，p 值未校正多重比较。GPT-6.2 Sol 参与选题，降分包含选择效应。两臂从 G0 独立演化，至少会受候选生成、在环判分和选题共同影响。六家族、每臂一次运行的 2PL 参数及 p 值用于描述本批题。

Tests use seed-matched valid pairs and enumerate all sign flips. P-values are unadjusted. The in-loop GPT-6.2 result incorporates item selection. The joint 2PL fit describes this sample of six families and one run per arm.
