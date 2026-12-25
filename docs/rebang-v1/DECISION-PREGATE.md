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

1. **保守双条件判定**：仅当 `worth_translating.noul < 0.35` **且** `noise_category.choice != "substantive"` 时判为噪音；其余情况（含边界 `noul == 0.35` 或 `choice == "substantive"`）一律放行入译。
2. **零浪费跳过**：跳过中文源（`lang.startswith("zh")`）、跳过已命中翻译缓存的条目；同一文章按稳定内容哈希持久化初筛结论，避免每小时轮询重复请求网关。
3. **保留原文不删条目**：`enforce` 模式跳过入译时保留原条目与原链（`translated=false`），仅写入 `translation_skipped_reason=<noise_category>`。
4. **传输隔离**：沿用 `rebang/ai_gateway.py` 域名白名单、无代理、禁 3xx 重定向、0 自动重试、2MB 响应体上限与 `redact_secrets()` 脱敏。
5. **严格 Fail-Open 与进程内熔断**：缺凭据、配置非法、单次超时（10s）、网络错误、429/`GATEWAY_BUDGET_EXCEEDED`、5xx、非 200 或畸形返回体一律 fail-open 放行入译且不缓存失败结论；触发首个 `429`/`GATEWAY_BUDGET_EXCEEDED` 或连续 3 次网络/超时/5xx 错误时，当轮进程内立即熔断，后续条目跳过网关直接放行。
