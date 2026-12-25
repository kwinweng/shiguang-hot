# 外文入译前初筛（`decision-2` Pre-Gate）

文章级外文入译前置初筛通过 AI Gateway `POST https://ai-gw.kwinweng.com/v1/decisions`（`model="decision-2"`）识别明显的推广广告、空壳预告与碎片闲聊，仅在文章级入译入口（`rebang.ingest.core.apply_translation`、`rebang.bloggers.common.apply_translation`、`rebang.bloggers.subscriptions.translate_preview`）执行，绝不对 `pending.json` 碎片段落调用。

## 环境变量与回滚开关

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `REBANG_DECISION_PREGATE_MODE` | `off` | `off`（关闭，零开销、一键回滚）/ `shadow`（仅打分、缓存与脱敏日志，绝不拦截）/ `enforce`（命中双条件噪音时跳过入译队列） |
| `REBANG_AI_GATEWAY_URL` | 未设置 | 仅允许 `https://ai-gw.kwinweng.com`（标准 443 端口），自动规范化至 `/v1/decisions` |
| `REBANG_AI_GATEWAY_TOKEN` | 未设置 | Bearer 凭据，仅进请求头，绝不落盘或打印 |
| `REBANG_AI_GATEWAY_DECISION_MODEL` | `decision-2` | 严格白名单，仅允许 `decision-2` |
| `REBANG_DECISION_PREGATE_CACHE` | `var/rebang/translate/decision-pregate-cache.json` | 独立轻量 JSON 去重缓存（默认与翻译缓存同目录；严禁指向 `tg.db` 或任何 SQLite 文件） |
| `REBANG_DECISION_PREGATE_LOG` | 未设置 | 可选：追加脱敏结构化 JSONL 日志路径 |

**一键回滚**：将 `REBANG_DECISION_PREGATE_MODE` 设为 `off` 或取消设置，即可立即关闭初筛并恢复全部外文条目直入翻译队列；已有去重缓存留档不影响现有翻译流程。

## 判定口径与安全护栏

1. **保守双条件与协议强校验**：仅当 `worth_translating.type == "noul"`、`noise_category.type == "choice"`、`usage`（`total_tokens`/`total_input_tokens`/`total_output_tokens` 为 `0..2^53-1` 精确整数）与 `Content-Length` 完整传输全部合法，且 `worth_translating.noul < 0.35` **且** `noise_category.choice != "substantive"` 时判为噪音；其余情况（含边界 `noul == 0.35` 或 `choice == "substantive"`）一律放行入译。
2. **零浪费跳过与并发去重**：跳过原始中文源（`lang.startswith("zh")` 与中文提示源）、禁译引擎（`Translator('none')`）及已命中翻译缓存条目；同文章按规范 URL 与内容稳定哈希保留完整浮点精度持久化去重（`rebang.decision-pregate-cache/2`），并支持按键 singleflight 并发协调。
3. **路径与软硬链隔离**：缓存、日志与锁路径独立校验，严禁与 `tg.db`、`pending.json`、`cache.json` 重叠；读写与原子落盘统一采用 `O_NOFOLLOW`、`fstat`（`S_ISREG` 且 `st_nlink == 1`）与随机独占临时文件。
4. **保留原文与干净回滚**：`enforce` 模式跳过入译时保留原条目与原链（`translated=false`），仅写入 `translation_skipped_reason=<noise_category>`；切回 `off`/`shadow` 或放行/熔断时自动清理历史跳过标记，恢复与无初筛完全一致的入译队列。
5. **传输脱敏、严格 Fail-Open 与进程内熔断**：沿用 `rebang/ai_gateway.py` 域名白名单、无代理、禁 3xx 重定向、0 自动重试、2MB 响应体上限；底层异常统一转为脱敏 `GatewayDecisionError`（无原始 reason/正文/异常链），元字段先完整脱敏再截断。先查熔断与凭据再查缓存，一旦触发首个 `429`/`GATEWAY_BUDGET_EXCEEDED`、缺凭据或连续 3 次网络/超时/5xx 错误即当轮熔断，冷热条目全部 fail-open 放行（成功与非目标错误重置连续失败计数）。
