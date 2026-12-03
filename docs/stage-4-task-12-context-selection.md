# Stage 4 Task 12 · Context Selection

2026-12-03 的 52 问对照支持保留纯排名作为默认策略。适度文件多样性扩大了文件覆盖，但开发正例和历史集的完整证据范围 Recall 都下降。策略可通过内部 ContextSelector 显式选择，产品接入属于 Task 13。

## 使用方式

把已验证、按排名排列的同一仓库候选交给 `ContextSelector.select(repository, results)`。输入最多 20 个 Chunk。默认 `ranked` 按原排名选取前 5 个，保留原有 rank 值。`diverse` 从前 8 个候选中逐步选取 5 个。每选过同一文件一次，后续候选的排序位置加 2，最多加 4。同分时先选原位置靠前的候选。这个规则保留第一名，也仍允许多段同文件证据入选。窗口、候选数和惩罚可通过构造参数配置。

选择结果包含原列表位置和提交给 Builder 的候选。多样性模式在副本上编排 Builder rank，原候选的 UUID、分数、文件、Symbol、行号和代码保持可追溯。调用方应把同一份 `selection.results` 交给 ContextBuilder 和 CitationValidator。评测报告在每条选择记录中同时保存原排名和 Builder rank。

ContextBuilder 负责按文件和行去重、计算含序列化边界的字符开销，并在预算不足时保留可放入的完整行前缀。一次选择最多 5 个 Chunk，实际发出的 Sources 由 Builder 决定。正式预算为 5 个 Sources 和 16000 个字符。

## 固定候选对照

使用 Task 8 已保存的 Hybrid 排名及索引 SHA-256。每条问题的两种策略共用前 8 个候选，纯排名的 Context 与 Task 8 历史收据逐案相同。Chunker、代码、Prompt 和预算均沿用冻结版本。覆盖率从现有 RAG Prompt 中序列化后的 Sources 读取，并回查原文件的逐行字节内容。历史 12 问、开发正例 32 问、开发负例 8 问的分母保持原样。保留集未查询。

| 范围 | 指标 | 纯排名 | 文件多样性 |
| --- | --- | ---: | ---: |
| 开发正例 | 完整范围 Recall | 89.58% | 88.54% |
| 开发正例 | 必需行覆盖 | 91.83% | 91.11% |
| 开发正例 | 完整证据问题 | 24/32 | 24/32 |
| 开发正例 | 实际发出的不同文件数，均值 | 2.75 | 3.09 |
| 历史集 | 完整范围 Recall | 73.61% | 65.28% |
| 历史集 | 必需行覆盖 | 73.38% | 65.05% |
| 历史集 | 完整证据问题 | 8/12 | 7/12 |
| 跨两组的 9 个多文件问题 | 完整范围 Recall | 61.11% | 57.41% |

8 条负例在两种策略下均有 2 条空 Context。没有新增覆盖的标注范围。选择与构建合计 P50 分别约为 0.38ms 和 0.42ms，测量区间止于 Builder 返回。

| 案例 | 原融合与选择 | 对实际证据的影响 |
| --- | --- | --- |
| `wallet-credit` | 原第 5 名 `WalletService.java:10–18` 被第 6 名 `RefundService.java:5–7` 替换 | 完整范围 1/1 → 0/1 |
| `ledger-chain` | 同文件的原第 4 名 `WorkflowController.java:7–9` 被第 7 名 `README.md:1–7` 替换 | 完整范围 2/3 → 1/3 |
| `refund-call-chain` | 需要的 `OrderController.java:13–15` 位于第 7 名，两种策略都保留前 5 名 | 两种策略均覆盖 1/3。另一处 WalletService 证据在前 8 名之外 |

完整原排名、选择、有效行号、序列化 Context、Citation 和每段覆盖诊断见 [正式报告](../evaluation/reports/stage4_context_selection_20261203_task12.json)。

## 实际发往模型的验证

正式对照在本地重算全部 104 个策略结果。随后取两个实际损失案例 `wallet-credit` 和 `ledger-chain` 检查模型请求，并用 `empty-natural` 检查空 Context 门控。这三个案例用于验证请求内容和引用坐标，四次请求均使用现有本地 `qwen2.5:0.5b`、CodeChatService、Structured Output 和 Prompt。每个非空策略只提交一次。真实 HTTP 请求体中解析出的 Sources 覆盖与正式报告完全一致，四次均返回 HTTP 200，空 Context 的两次调用均跳过模型。

四条回答的 Citation 都通过坐标和文本映射校验。开发助手检查回答发现语义质量仍有限。纯排名的 `wallet-credit` 只复述方法开头并引用了 README，多样性版本将正值校验误说成 balances 字段约束。纯排名的 `ledger-chain` 也把实际扣减余额并调用 recorder 的行为说成再次调用 transfer。实际模型请求和服务返回见 [真实请求收据](../evaluation/reports/stage4_context_selection_20261203_task12_live.json)。

## 复现

在仓库根目录用 API Python 环境运行以下命令。两个 `--verify-only` 命令都可离线运行。

```powershell
& services/api/.venv/Scripts/python.exe evaluation/stage4/evaluate_context_selection.py --verify-only evaluation/reports/stage4_context_selection_20261203_task12.json
& services/api/.venv/Scripts/python.exe -m evaluation.stage4.verify_context_requests evaluation/reports/stage4_context_selection_20261203_task12.json --verify-only evaluation/reports/stage4_context_selection_20261203_task12_live.json
```

新跑正式评测时，用 `--output` 指定新的文件。实际模型请求验证同样支持 `--output`，并使用现有本地 Ollama 配置。工具拒绝覆盖旧输出。测试与生产索引保护证据见 [验收记录](stage-4-task-12-verification.json)。
