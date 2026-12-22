# 拾光资讯 v4.0「探索混合」工程契约（PR-0 定稿基线）

> 本契约锁定拾光资讯 v4.0 全部数据格式、前后端边界、风险分档、红队夹具与回滚基线，供后续 5 条独立泳道（`L1`、`L2a`、`L3`、`L4-Audit`、`L4-Shadow`）直接实现与验收。
> 视觉与交互严格沿用现行 [DESIGN.md](DESIGN.md)（瑞士锐报 v3.0），本批零换肤、零新增底栏、零新增付费服务、零常驻进程。

---

## 0. 硬边界、NOT-DOING 与保证 / 不保证

### 0.1 全局硬边界
- **零新增现金与零常驻进程**：`PR-0` / `L1` / `L2a` / `L3` / `L4-Audit` 全部 0 Token、零外网依赖；`L4-Shadow` 仅在获批后按单次/限时实验运行，走现有网关赠金池且设硬顶。
- **纯静态产物与一键回滚**：所有站点变更均产出纯静态文件，发布与回退严守 `--code-sha` 绑定与 [MAC-PUBLISH.md](rebang-v1/MAC-PUBLISH.md) 窗口纪律。
- **严守安全与隐私红线**：绝不读取或修改 `tg.db`、`.env`、Cookie 或生产密钥；测试与契约夹具仅使用脱敏合成样本。
- **前端兼容性红线**：`web-v11/**/*.js` 严禁使用正则 lookbehind（`(?<=...)` / `(?<!...)`），保持 Safari 15 / `<16.4` 兼容（由 [lint_repo_rules.py](../tools/lint_repo_rules.py) 静态门禁强制拦截）。

### 0.2 先不做什么（NOT-DOING）
1. **不做频道正文拆包（`L2b` 移出本批）**：拆频道正文牵连前端 22 处正文推断、旧标签页白屏风险与 25+ 既有单测，而 gzip 后频道首屏本身较小；本批仅做高收益低风险的 **`L2a`**（清空 `bloggers.json` 冗余内联 `items`）。
2. **不上 AI 事件层到现网 UI、绝不折叠或隐藏原始流**：`L4-Shadow` 3 天实验纯离线写本地 `var/rebang/events-shadow/`，未达晋级门槛且未经再次拍板前绝不进入前台界面。
3. **不扩新源/新平台、不自动删源、不做账号/云同步/原生 App、不做第四栏 AI 问答、不做黑箱推荐、不做 `rebang→news` 全仓改名**。

### 0.3 保证 / 不保证
- **保证**：绝不碰 `tg.db`/Cookie/生产密钥；不改动 `:05` 发布关键路径；不删除或隐藏原始频道/博主流；旧收藏、已读记录与 `#/item/<id>` 深链零破坏；每条泳道可独立 `git revert` + `--code-sha` 回滚。
- **不保证**：跨设备同步本机阅读状态；外站原文链接永久可达；首次 sitemap 回填且无核验发布时间的历史旧文仍按收录时间排序；高置信字面提及不承诺语义共识；离线影子事件层不保证必然通过准确率门槛。

---

## 1. L1 契约：可信时间、首屏单源配额、深页精读与四态统一

### 1.1 `time_kind` 诚实时间标注
- **单点推导位置**：由 [builder.py](../rebang/site/builder.py) 在剥离私有字段 `published_at_verified` 之前，基于原始输入条目单点推导 `time_kind` 并写入公开条目；**不修改采集侧 `rebang/ingest/`**。
- **值域（仅两档，无第三档 `fetched`）**：
  - `"published"`：当且仅当原始条目 `published_at_verified is True` 且 `published_at` 为合法的非未来带时区 ISO 8601 时间。
  - `"first_seen"`：其余全部情况（包括 `published_at_verified` 为 `False`、缺失、或 `published_at` 为未来时钟漂移时间）。前端统一展示文案 **「收录」**。
- **排序与页眉约束**：
  - 未核验旧文绝不借较新的 `fetched_at` 跃升至核验新稿之上占据频道头条。
  - 页眉刷新时间统一标为 **「站点更新」**，避免与单条文章发布时间混淆。
  - 已知不保证：首次 sitemap 回填且缺乏已核验发布时间的历史旧文仍按 `first_seen` 排序，并通过「收录」标签如实告知读者。

### 1.2 频道首屏单源上限（`≤6/30`）与 `curated` 14 天保底
- **配置扩展与强校验**：在 [channels.json](../rebang/contract/channels.json) 中允许以下新增可选键，并由 [schema.py](../rebang/contract/schema.py) 执行强校验（拒绝未知键、非法类型或越界值）：
  - 频道级 `page1_source_cap`：整数，范围 `1..30`，默认值 `6`。
  - 来源级 `curated`：布尔值，默认 `false`（标识低频高质量精选源）。
  - 频道级 `curated_window_days`（可选）：正整数，范围 `1..30`，默认值 `14`。
- **首屏重排规则（仅作用于频道公开分页，`PAGE_SIZE = 30`）**：
  1. **单源上限**：第 1 页（`page-1.json`）内任一 `source_id` 出现次数 **不得超过 `page1_source_cap`（默认 `6` 条）**；超出配额的条目按原时间倒序顺延至 `page-2.json` 及后续页，**绝不丢弃任何条目**。
  2. **低频精选保底**：标记 `curated: true` 的来源在 `now - 14 天` 窗口内产出的最新文章享有 `page-1.json` 保底位（按时间倒序优先入列，同样受单源上限约束）；超过 14 天的历史条目不触发保底。
  3. **KISS 精简**：不引入 `age > 48h 永不进 #01` 等附加叠加规则，避免规则相互冲突。

### 1.3 混合精读独立深页分页与 `list_meta.rhythm` 单点计算
- **单点计算位置**：由 [builder.py](../rebang/site/builder.py) 在构建公开博主条目时单点计算 `list_meta.rhythm`（值域 `"quick" | "read" | "video"`），**删除 Python/JS 双端字节级等价夹具 `rhythm_parity.json`**。
- **判定口径**（与现行 [lib.js](../web-v11/lib.js) 口径对齐）：
  - `platform == "youtube"` → `"video"`
  - `platform in ("wechat", "blog")` → `"read"`
  - 其余平台（`x` / `telegram` / `jike` / `weibo`）：展示态标题与正文（或 `blocks` 提取文本）去首尾空白后的可见字符数 **`> 800`** → `"read"`；**`≤ 800`** → `"quick"`。
- **前端消费**：`bloggerRhythmOf(item)` 优先读取 `item.list_meta.rhythm`，仅在字段缺失时回退现有前端推导，保证向后兼容。
- **独立精读分页产物**：
  - 新增静态分页：`data/blogger/rhythm-read/all/page-<N>.json`（每页 `PAGE_SIZE = 30` 条，汇总全平台全部 `list_meta.rhythm == "read"` 帖子并按全局时间倒序分页，100% 触达深页长帖）。
  - **禁止污染 `id-index.json`**：`rhythm-read` 分页不放入 `blogger_pages` 字典，而是由 `builder.py` 单独写出，确保 `id-index.json` 始终指向各平台真实分页 `blogger/<platform>/all/page-<N>.json`。
  - **诚实范围文案**：前端精读流默认标 **「已加载的精读」**，不虚报未加载深页总数。

### 1.4 四态统一话术（简报频道行 / 简报博主行 / 收藏 / 最近看过）
所有跨入口条目的打开状态与提示文案统一收口为以下四态，频道行与博主行行为完全一致：

| 状态标识 | 触发条件 | 统一文案 | 交互行为 |
|---|---|---|---|
| `in_site` | 条目存在于当期 `id-index.json` 且具备站内完整正文 | **站内读** | 站内打开详情阅读器 |
| `preview_only` | 条目在架但属于仅预览订阅（无站内全文，如 `preview_policy` 博客） | **仅预览 · 去原文** | 展示摘要预览并提供安全 `https://` 原文外链 |
| `off_shelf` | 索引加载成功且 `id-index.json` 明确不含该 `item_id` | **本期已下架 · 打开原文** | 有安全 `http(s)` 原链时直接引导打开原文 |
| `network_error` | 拉取 `id-index.json` 或分片出现断网、超时、HTTP 5xx 或解析失败 | **暂时没连上 · 重试** | 保留原位提供重试动作，**绝不误判为「本期已下架」** |

---

## 2. L2a 契约：博主包减重与头像保底（不拆频道正文）

- **`data/bloggers.json` 清空冗余内联 `items`**：
  - 将顶层 `items` 置为 `[]`（不再内联每平台/每账号最新 10 条完整正文）。
  - 完整保留 `platforms` 数组（含每个平台与账号的 `handle`、`name`、`home`、`key`、`total`、`status`、`reason`、`last_ok_at` 以及本地化 `avatar` / 安全中文 `bio`）。
  - **头像保底**：确保所有具备头像的账号在 `platforms[].accounts[]` 中保留最新 `avatar`（与 `display_name`），保证博主主页首屏流尚未加载前、以及 [brief.js](../web-v11/features/brief.js) 的 `briefFaceHTML` 均零退化（不意外退化成首字圆标）。
  - **体积验收硬指标**：`data/bloggers.json` 未压缩体积由 `4.44MB` 降至 **`≤ 64KB`**（减重 `≥ 98%`）。
- **`data/id-index.json` 去除 `'bloggers.json'` 指向**：
  - 删除 `builder.py` 将博主条目覆写为 `'bloggers.json'` 的逻辑；所有博主条目稳定指向 `blogger/<platform>/all/page-<N>.json`。
- **同步更新受影响既有单测**：
  - `L2a` 泳道白名单显式包含被本契约直接改变的既有测试（如 [rebang_brief.test.js](../tests/rebang_brief.test.js) 中原 `'bloggers.json'` 断言及相关博主站点单测），PR 说明须逐条列出修改的旧断言。

---

## 3. L3 契约：确定性本轮 5 条导读与高置信字面「同样提到」

### 3.1 `data/round.json`（确定性 ≤5 条均衡导读）
- **产出位置与 Schema**：由 [builder.py](../rebang/site/builder.py) 在构建期确定性生成 `data/round.json`（`schema: "rebang.round/1"`），携带 `publication_id` 与 `built_at`，**零 AI 调用、零额外首屏请求串联**，同一版本顺序 100% 稳定。
- **组成配额（最多 5 条，不足诚实少于 5 条、绝不重复凑数）**：
  1. **2 条不同频道新闻**（`kind == "news"`，来自 2 个不同 `channel`，优先当日简报/互证重点，否则按各频道最新核验条目确定性选取）。
  2. **2 条不同作者且优先不同平台的博主条目**（`kind == "post"`，排除同作者重复，优先覆盖不同平台）。
  3. **1 条新稿/补位条目**（从未入选的当日最新高信号条目中按固定规则补足第 5 条；无当日简报时全程自动规则补位）。
- **已读隔离**：
  - 前端仅负责渲染 `data/round.json` 与本轮已读状态。
  - 单条看完仅淡化显示；全部看完显示 **「本轮已看完」**。
  - **严禁连带标已读下方长流**（本轮导读的已读集合与长流已读状态保持解耦，不自动批量污染主列表已读态）。

### 3.2 正文底部高置信字面「同样提到」（不折叠原始流）
- **产品边界**：
  - 仅在文章详情底部按需展开，文案统一标为 **「同样提到」**，**绝不宣称多源共识、绝不折叠或隐藏任何原始流条目**。
  - 点开关联条目后返回，须精准恢复原文章的滚动/块级阅读位置。
- **高置信字面实体匹配规则**：
  - **允许命中**：具备高辨识度的字面型号/版本串（如 `K3.2`、`Claude 4.5`、`Qwen3-32B`、`GPT-5.2`）与显式代码仓库串（`owner/repo`，如 `openai/codex-cli`），且匹配须满足词边界，禁止子串误击（例如 `K3.2` 绝不匹配 `K3.20` 或 `vK3.2x`）。
  - **强制拦截**：泛化公司/行业宽词（如单独出现的 `SpaceX`、`OpenAI`、`Apple`、`Google`、`AI`、`LLM`、`GPU`、`Agent` 等）与过短噪词（长度 `< 3` 或纯数字）一律拒绝关联。
  - **零 lookbehind 约束**：所有 JS 端词边界提取与校验正则严禁出现 `(?<=...)` / `(?<!...)`，统一采用捕获前缀边界字符或字符扫描实现，确保 Safari 15 与 [lint_repo_rules.py](../tools/lint_repo_rules.py) 全绿。

---

## 4. L4-Audit 契约：0-Token 源价值月度审计（普通档）

- **运行属性**：普通档、纯本地只读、0 Token、0 外网、零凭据、**零修改任何配置文件**。
- **输入**：近 30 天公开归档统计与 [health.py](../rebang/site/health.py) 产出的 `rebang.source-health/1` 健康快照（外加 [channels.json](../rebang/contract/channels.json) 的源元信息，如 `curated` / `enabled`）。
- **T1 / T2 / T3 三级分级口径**：
  - **T1（核心保留）**：近 30 天持续稳定产出且当前健康正常（`status == "ok"`），或标记 `curated: true` 且近 14 天有有效高质量全文产出。
  - **T2（重点观察）**：近 30 天仍有产出但波动明显、偶发抓取错误，或已出现 **连续断更 `> 7` 天**（报告中显式标注断更天数提醒排查）。
  - **T3（低产出/下架候选）**：近 30 天 0 产出、或极低产出且持续处于 `failed` / `stale` / `login_expired` 且连续断更 `> 7` 天；仅在月报中给出人工评审下架建议，绝不自动改写 `channels.json`。
  - **Disabled（已停用）**：`enabled: false` / `status == "disabled"` 的来源单列存档，不重复触发 T3 下架告警。

---

## 5. L4-Shadow 契约：AI 事件层 3 天离线影子（高风险档）

- **审批与终审门禁**：属于**高风险档**，须先完成跨家族只读高危终审，且仅在阿欢明确批准触发方式（推荐每天手动触发 1 次 × 3 天、零常驻进程）与网关凭据只读授权后运行。
- **输入与基线**：
  - 只读已发布公开中文产物 `site-v11/data/channel/*/page-*.json`（不读 `var/rebang/in` 原始英文，绝不碰 `tg.db`）。
  - 以仓内现有 [events.py](../rebang/site/events.py)（`event_key` / `conflicts_with_report`）作为规则基线对照组，仅将规则基线未覆盖的剩余条目送影子实验；不自研 n-gram/Jaccard 分桶器。
- **安全窗、降级预检与预算硬顶**：
  1. **时间窗硬门禁**：仅允许在北京时间每小时 **`:40–:55`**（含端点 `40 <= minute <= 55`）发起请求；窗口外立即返回退出码 `0` 且零网络请求。
  2. **网关降级预检熔断**：启动前只读检查最近一轮 `var/rebang/logs/brief.jsonl` 与翻译日志；只要存在网关降级事件（429、`GATEWAY_BUDGET_EXCEEDED`、5xx/超时回退 DeepSeek 等），立即跳过本轮并退出码 `0`，绝不与 `:05` 翻译/简报争抢网关配额。
  3. **显式禁用 DeepSeek 降级**：仅允许调用 DO Gemini `flash-lite`，显式关闭任何 DeepSeek 付费回退路径。
  4. **3 天实验硬顶**：总计 **`≤ 4 次调用 / ≤ 180K tokens`**（触顶即停并退出码 `0`）。
- **产物与回滚**：
  - 仅写入本地 `var/rebang/events-shadow/`，不修改站点构建产物、不上前台 UI。
  - **回滚**：停止触发即可，**产物留存备查、零删文件**。
- **晋级门槛（仅决定是否具备下期 UI 讨论资格）**：
  - 3 天实测 **误合 `< 5%`（抽检 `≥ 60` 个事件时误合 `≤ 2` 个）且拆漏 `< 15%`**。

---

## 6. 交付泳道、测试白名单与独立回滚矩阵

| 批次 | 变更范围与白名单 | 风险档 | 验收门槛 | 独立回滚 |
|---|---|---|---|---|
| **PR-0** | [v4-contract.md](v4-contract.md) + `tests/fixtures/rebang/v4_synthetic/*` + [test_v4_pr0_fixtures.py](../tests/test_v4_pr0_fixtures.py) | 普通档 | `lint_repo_rules.py` + 离线全测 | `git revert` |
| **L1** | `time_kind` + 单源配额 `≤6` & `curated`（含 `schema.py`）+ `rhythm-read` 深页分页 + 四态统一 + 受影响既有单测 | 普通档 | 离线全测 + 独立真浏览器 4 视口 | `git revert` + `--code-sha` |
| **L2a** | `bloggers.json` 清空 `items` + `id-index.json` 去 `'bloggers.json'` + 头像保底 + 受影响既有单测 | 普通档 | 离线全测 + 体积 `≤64KB` 断言 + 真浏览器头像核验 | `git revert` + `--code-sha` |
| **L3** | `builder.py` 生成 `data/round.json`（≤5 条均衡导读）+ 正文底部高置信字面「同样提到」（零 lookbehind） | 普通档 | 离线全测 + 独立真浏览器 4 视口（含原位返回） | `git revert` + `--code-sha` |
| **L4-Audit** | 0-Token T1/T2/T3 月度源价值审计脚本 + 30 天合成单测 | 普通档 | 离线全测 + `F8` 合成样本单测 | `git revert` |
| **L4-Shadow** | 离线影子脚本（读 `site-v11/data/` + `events.py` 基线 + `:40–:55` 窗 + 降级预检 + 禁 DeepSeek + `≤4/180K`） | **高风险档** | 跨家族只读高危终审 + 触发/凭据明批 + `F7` 单测 | 停跑留档（零删文件） |

---

## 7. PR-0 合成红队夹具索引

全部脱敏合成夹具位于 `tests/fixtures/rebang/v4_synthetic/`，均不含真实生产数据、Cookie 或凭据，由 [test_v4_pr0_fixtures.py](../tests/test_v4_pr0_fixtures.py) 校验契约完整性：

- `F1`：[f1_stale_unverified_time.json](../tests/fixtures/rebang/v4_synthetic/f1_stale_unverified_time.json) — 未核验旧文、`published` vs `first_seen`、时钟漂移与 sitemap 回填边界。
- `F2`：[f2_source_cap_and_curated.json](../tests/fixtures/rebang/v4_synthetic/f2_source_cap_and_curated.json) — 单源 29/30 刷屏配额 `≤6`、`curated` 14 天内外边界与 `schema.py` 键校验向量。
- `F3`：[f3_rhythm_read_boundaries.json](../tests/fixtures/rebang/v4_synthetic/f3_rhythm_read_boundaries.json) — 30/31 深页翻页、`800/801` 字精读边界与全平台 `list_meta.rhythm` 判定。
- `F4`：[f4_brief_four_states.json](../tests/fixtures/rebang/v4_synthetic/f4_brief_four_states.json) — 简报频道行/博主行/收藏/最近看过四态（在架、仅预览、离架、断网超时）。
- `F6`：[f6_round_and_literal_mentions.json](../tests/fixtures/rebang/v4_synthetic/f6_round_and_literal_mentions.json) — `data/round.json` 均衡导读（含无简报补位与稀疏池）及 `K3.2`/`openai/codex-cli` 真命中 vs `SpaceX`/宽词/子串拦截。
- `F7`：[f7_shadow_guard.json](../tests/fixtures/rebang/v4_synthetic/f7_shadow_guard.json) — `L4-Shadow` `:40–:55` 时间窗、`brief.jsonl`/`translate.log` 降级预检熔断、禁 DeepSeek 与 `≤4/180K` 硬顶及 `events.py` 基线样本。
- `F8`：[f8_source_audit_30d.json](../tests/fixtures/rebang/v4_synthetic/f8_source_audit_30d.json) — 30 天公开归档与 `rebang.source-health/1` 快照的 T1/T2/T3 分级与断更 `>7` 天预警样本。
