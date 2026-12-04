# 资讯优化清单：20 选 10

基线：`8b0a72652ca0c3170f75ed502fec65ffd2014b5e`。这是候选清单，不是实现、生产操作或发布授权。静态发现不是线上测量；文中估算、请求频次与预期收益未经实测。

- 调研：Gemini 4 Neon，只提出候选，不签复核，附录保留 20 条原文。
- 独立筛选：组 3，最终回复的 Magpie `served=claude-opus-5-5`，审前与审后工作树守卫通过（`unchanged`）。
- 威胁模型：单用户自用、内部路径由自己的配置固定、没有外部不可信输入。不按罕见边角凑数。

## 本轮执行边界

- 排名不等于派单许可。**02** 改付费送译范围，**06** 涉及生产数据路径及发布包结构，**09** 的缓存淘汰可能删除真实数据或引发重译，**10** 的表结构、验封与归档涉及私有库，均不安排实现。**01** 归 ②-F，本轮不改正文入队策略。涉及写生产数据、花钱或改库结构的工作留待确认。
- **03**、**07 的退出码部分**、**12**、**13** 涉及发布门禁、发布流程或服务器部署；**09 的 `tg.db` 读取部分**、**19** 涉及用户数据路径。均不走本轮 Sol 单人复核合并流程；不改服务器、不部署、不删东西。**03** 即使排首位，也不先派。
- **05** 等 ②-F；**18、19、20** 要再核对 ②-F 最终文件与职责范围。**14** 和 ②-F 都可能改 `rebang/site/builder.py`，只有静态资源注入与正文投影能分开验收、且不会同时改同一处时才可先做。
- **04** 只做合成数据验证的缓存命中回填，不调翻译、不新增待译、不用真实数据做验收。**08** 如果要引入持久化缓存，先确定不会在本任务中写、回填或清理生产文件；不能满足就暂缓，不以进程内缓存冒充跨轮收益。
- **18** 保留现有失败后的恢复机会：只跳过已成功加载且版本相同的索引；首次失败、错版、显式重试和带 `query` 的深链仍需能加载正确索引。
- 可做的项各自开 PR，按对应档位过测试和独立复核，严格串行合并。清单合并不代表任何优化已上线。

## 独立筛选：留下的 10 条（按收益排序）


| 排名 | 原编号 | 为什么留 | 小范围怎么验收 | 不做的部分 | 复核档 |
|---|---|---|---|---|---|
| 1 | **03** | 已核：最近 200 个提交里有 134 个是 `Refresh public collection data`，抽查的 40 个都只改 `tg.db`。这些提交每次都完整跑一遍 Actions：装 Chromium、全量 pytest 加 node。仓库是私有的（见 NOT-DOING 第 1 条），所以消耗的是免费分钟额度。每天约 22 次，估计会超出免费额度。这个用量是我推算的，没有查过账单。 | `.github/workflows/news-release-validation.yml` 里 job 名不变，开头加一步：用 `github.event.before..github.sha` 判断，改动只有 `tg.db` 时跳过后面的步骤，job 照样以绿色结束。验收：造一个只改 `tg.db` 的提交和一个改了代码的提交，前者跳过，后者跑全量。 | 不加缓存；不加 `concurrency` 取消（可能取消掉代码提交的检查）；不用 `paths-ignore`（会让门禁找不到这次检查）。 | **高风险**：job 头注释写明 Mini 发布门禁依赖它，按改发布流程算，并且属于改 workflow，A-268 不适用。 |
| 2 | **04** | 已核：`rebang/bloggers/run.py:484` 只翻译本轮新抓的条目。X 收件箱里复用的卡片和 `_keep_recent` 并回来的旧帖都还带着旧 `fetched_at`，全仓找不到别处会给它们回填译文。结果是译文已经付费进了缓存，站上仍显示英文。 | 对没译完的沿用条目**只查缓存**、回填 `translation` 和评论的 `text_zh`；不改 `fetched_at`，不新增待译。验收用合成数据：第 1 轮入队，往缓存写入译文，第 2 轮同一卡片应显示中文，`pending` 不增加。 | 不扩大入队范围（扩大会改变花钱行为）。 | 常规。不碰 ②-F，那边只管网页新闻。 |
| 3 | **14** | 已核：`web-v11/index.html:50,146-148` 里的 `app.css`、`lib.js`、`health.js`、`app.js`，以及 `builder.py:_inject_features` 注入的 `features/*.js`，都没有版本参数。换版后浏览器可能拿旧 JS 读新数据。 | 在 `rebang/site/builder.py` 里按文件内容算短哈希，给 index 里这几个引用加上 `?v=`。验收：构建后每个引用都带哈希，改一个 JS 字节哈希就变，其它引用不变。 | 不改文件名，不动图标的 `?v=20261201`。 | 常规（改的是 Python 建站代码）。 |
| 4 | **18** | 已核：`loadAll` 一开头就调用 `mounted.search?.refresh?.()`，`boot` 挂载搜索时也会马上拉 `search-index.json`。`doRefresh` 在版本没变（`changed===false`）时仍会再拉一次（`app.js:1361`）。 | 只做两件：`search-index.json` 改成第一次打开搜索面板时才加载；版本没变就不重拉。验收用 node 或离线浏览器：冷启动不请求索引，打开搜索请求 1 次，无变化刷新请求 0 次。深链里的 `query` 仍然能用。 | 不拆 `loadAll` 的首屏并发（时序风险较大，另开单）。 | 常规，只动前端。如 ②-F 动到 `search.js` 的投影，排在它后面。 |
| 5 | **05** | 已核：`rebang/archive/build.py:379-403` 在有 `publication_id` 时仍逐个读、逐个排序全部历史日文件，结果只拿来填 `dates`。`builder.py:626` 并不用这个返回值。这部分开销随天数线性增长。 | 有 publication 时跳过日文件循环。验收：搜索索引产物逐字节不变；没有 publication 的独立调用行为不变；`tests/test_rebang_archive.py` 全过。 | 不改 `_search_entry` 的字段。 | 常规。**和 ②-F 都改 `rebang/archive/build.py`**（旧文与混排的投影），排在 ②-F 之后再做。 |
| 6 | **08** | 已核：`weread.py:392-396` 走兜底路径时，每轮都会下载可能有几 MB 的 `/web/mp/content`，而且只回填了 `published`，`content_meta` 已经解析出来的 `url` 被丢掉。`id` 由 `review_id` 生成（`weread.py:357`），所以改链接不会改 id，也不影响收藏。 | 给 `wechat_posts` 的兜底路径加一个有上限的缓存，按 `review_id` 存 `published` 和 `url`；`url` 必须是 `https://mp.weixin.qq.com/` 开头才写回。验收：同一个 `review_id` 第二轮不再请求 content；`url` 合法时被替换，不合法时保留短链。 | 无。 | 常规。 |
| 7 | **19** | 已核：每次打开正文，`openItem` 都会调用 `attachFav`，进而 `mountFeature('favorites')`。挂载时就执行 `refresh()`，再跑 `checkRows` 去解析收藏列表。而正文里的这个槽位已经用 CSS 藏起来了。 | 打开正文时不再挂载收藏模块：要么不渲染被隐藏的槽位，要么只调用 `RebangFavorites.attachButton`。验收：打开正文时对收藏不发请求，`#dFav` 的状态同步测试照常通过。 | 不改 `findItem` 的去重和重试。核对后发现「请求风暴」说法夸大了：并发请求共用同一个 `idIndex ||=` 的 Promise。 | **高风险**：碰到收藏这类用户数据的读路径，按项目规则须跨模型复核，不能当常规单由 Sol 一人合。 |
| 8 | **20** | 已核：`search.js:129-140` 每次 `input` 都把全部命中结果渲染出来，没有上限，图片也没有 `loading="lazy"`。 | 只做搜索结果的条数上限或分批渲染，加上图片懒加载。验收：用合成的大索引输入单字，DOM 行数不超过上限，可以继续加载。 | 不做 CSS 三代清理、`Intl` 缓存、键盘操作、桌面看图点空白关闭。顺带记一下：`.bl-chip` 和 `#platChips .chip` 选择器不匹配的 bug 已核实（`app.css:1017-1019` 没命中），可以另开一个极小单。 | 常规，只动前端。 |
| 9 | **02** | 已核：`common.py:164-176` 里，超过 200 字的长帖会把摘要单独送译，正文译回来后又用正文截出的摘要把它覆盖掉。按字数估算，这笔浪费只占正文的一小部分，收益不大。 | 当 `derive_summary` 为真时只送正文。验收：长帖的送译列表里没有摘要；没有长正文的帖子照旧翻摘要。 | 无。 | **高风险**：改的是送去付费翻译的内容，按项目里「涉及花钱」那条处理。 |
| 10 | **07** 的一部分 | 已核：`youtube.py:206-209` 每个频道 RSS 失败后会等 20 秒再试一次，13 个频道是串行的。Neon 说 RSS「经常」失败，这个没核实，所以收益只在 RSS 出故障时才有。 | 同一轮里连续 N 个频道的 RSS 都失败后，剩下的频道不再重试、不等待，直接走频道页面兜底。验收：用模拟的 http 让 RSS 全部失败，睡眠次数不超过 N，结果和原来一样。 | 不改 `rebang_refresh.sh` 的退出码。它带 `check=True`、失败即停，属于发布流程。不做并发抓取。 | 常规。 |

## 淘汰的 10 条

- **01**：和 ②-F 直接冲突。②-F 要逐句送翻正文、记账并有 5,000 句上限，这时停掉正文入队，会和它的设计打架。跳过，等 ②-F 定了再看。
- **06**：要停止写生产 `tg.db` 的 `trial_item`，还要改发布包的结构。这属于改生产数据加改发布流程，见下面的单列清单。
- **09**：混了三件事。`cache.json` 和 `translations.json` 的清理与 ②-F 的私有翻译库重叠；按时间窗读 `tg.db` 属于高风险读路径；剩下的只是很小的性能收益。
- **10**：`request_state.py` 和 `translate_deepseek.py` 属于 ②-F 范围（私有翻译库整轮只读、付费记账）；改 seal 或表结构就是改库结构。
- **11**：说「`_when(got)` 为空会崩」，但 `fetched_at` 是我们自己写进去的，损坏概率极低，按这次的威胁模型不算问题。剩下的 BeautifulSoup 重复解析只是很小的性能收益。
- **12**：属实，很有价值。`news-sync.sh:300-357` 在内容没变时也会轮换目录，把 `.news-sync-previous` 换成和现网一样的副本，真正的上一版就没了。但这要改服务器脚本，算部署，见单列清单。
- **13**：要改服务器脚本，`publish_pages.sh` 的退出码又属于发布流程，见单列清单。
- **15**：`hotsearch.json` 写到一半被打断属于罕见边角，下一轮就会重写；锁和退出码那部分属于发布流程。
- **16**：服务器开了 gzip 后，`indent=1` 多出的体积压缩后很小；去掉重复字段会动搜索契约，还可能碰到 ②-F 的 `summary_source` 门禁。收益小，风险不小。
- **17**：已核实问题存在（`bloggers.items` 只用来 `remember`，首屏又重新拉 `page-1`），但要同时改 builder、archive 的 `id-index`、`app.js` 三处的契约，而 `id-index` 正是收藏用来解析条目的路径。风险中等，收益中等，排不进前 10。

## 单列：要写生产数据、改库结构、部署服务器或动发布流程的（不能当作马上可做）

- **03**：改发布门禁依赖的 workflow。我把它列进了前 10，但必须按高风险档做跨模型复核，不能当常规单合。
- **06**：停止写 `tg.db` 的 `trial_item` 表，裁掉旧站树和重复的 `media/`。改生产数据加改发布包结构，要先问阿欢。
- **07 退出码那半**：`rebang_refresh.sh` 和 `mac_publish.py` 的失败语义，属于发布流程。
- **10**：`requests.sqlite3` 的表结构、seal 算法、归档。改库结构，而且归 ②-F。
- **12 和 13**：`deploy/news-sync.sh`，部署到 DO 服务器。13 还涉及 `tools/publish_pages.sh`，属于发布流程。
- **09 里读 `tg.db` 那部分**：项目规定动 `tg.db` 的路径、哪怕只读也按高风险，不能当常规单。

## 和 ②-F 的重叠

- 01 和 10：属于 ②-F 范围，跳过。
- 05：同一个文件 `rebang/archive/build.py`，排在 ②-F 之后。
- 04 和 08：在 `rebang/bloggers/*`，和 ②-F 不重叠。
- 18、19、20：都在 `web-v11/`。我从线程里看到 ②-F 的 PR #139 目前还只有文档，但它计划改前端的正文显示判定。所以 `app.js` 里打开正文那一段（19）以及 `search.js`（18、20）合并时要再对一次。

---

## 附录：Neon 20 条原文

# 拾光资讯优化调研清单（基准提交 `8b0a72652ca0c3170f75ed502fec65ffd2014b5e`）

> 范围：面向单用户自用场景（Mac mini 定时采集发布 → GitHub `main`/`gh-pages` → 服务器 `news-sync` → 移动/桌面浏览器），基于固定提交 `8b0a72652ca0c3170f75ed502fec65ffd2014b5e` 的静态代码、配置与文档证据，覆盖**省额度、性能、可靠性、阅读体验、代码质量**五个维度。以下 20 项均仅提出，不执行。

---

### 01. 【省额度 / 性能】英文官网新闻正文（`body` 与 `blocks`）在全量暂扣期间仍双份排队翻译

- **问题**：当前 A-281 规则下，所有官方网页新闻（`type: feed/page`）的正文与正文块在公开发布投影阶段会被无条件清空并标为 `web_body_pending=True`，不会展示给读者；但入库翻译阶段不仅仍为每篇英文网页新闻排队翻译正文，而且同时把拼接后的整篇 `body` 和拆分后的全部 `blocks` 一起送入待译队列，相当于对同一篇不会上架的正文消耗两倍 DeepSeek Flash 额度。
- **证据**：
  - `rebang/ingest/core.py:725-734`（`apply_translation`）：`missing_body` 与 `missing_blocks` 同时为真时，将整篇 `body` 与 `_blocks_texts(item.get('blocks'))` 一并拼入 `texts` 调用 `_translate_one` 入队。
  - `rebang/chinese_news.py:105-113`（`public_item`）：对所有 `is_web_news(item)` 固定执行 `projection.update(body='', blocks=[], web_body_pending=True)`（注释明确写明当前无生产者提供可信逐句覆盖证明）。
  - `rebang/site/builder.py:512`（`build`）：所有新闻先经 `public_item` 投影后再写公开分页。
  - `rebang/contract/channels.json:10-46`：共配置 13 个启用的英文官方订阅源 + 1 个 GitHub Trending 页面。
- **预期效果**：在正文可信发布链路落地前，停止对不会上架的网页新闻正文及块排队翻译，显著降低 DeepSeek Flash token 消耗与 `pending.json`/`cache.json`/`translations.json` 膨胀；未来恢复正文上架时，也应由译后 `blocks` 派生 `body`，消除同篇双份翻译。
- **改动大小**：小（调整 `rebang/ingest/core.py` 的入队条件并补充对应单测）。
- **风险**：低；需核对依赖正文待译队列行为的既有测试（如 `tests/test_rebang_translate.py`、`tests/test_rebang_chinese_publication.py`），确保标题与摘要翻译及 `web_body_pending` 展示契约不变。

---

### 02. 【省额度】博主长帖（X 等超 200 字条目）重复翻译 `summary` 与 `body` 后覆盖丢弃 `summary` 译文

- **问题**：博主条目（如英文 X 长推文）长度超过 200 字时，`summary` 是 `body` 的前 200 字截断加省略号，与 `body` 原文不同、`text_key` 哈希不同。入库翻译先将 `summary` 与 `body` 分别入队，待 `body` 译好后又直接用 `summary_of(translation['body'])` 覆盖 `translation['summary']`，此前为 `summary` 单独消耗的翻译额度被直接丢弃。
- **证据**：
  - `rebang/bloggers/common.py:164-176`（`apply_translation`）：当 `derive_summary` 为真时仍将 `summary` 放入 `head` 调用 `_translate_fields`，随后在 `body` 译出后以 `translation['summary'] = summary_of(translation['body'])` 覆盖。
  - `rebang/bloggers/x.py:405`（`x_posts`）：X 条目固定按 `summary_of(display)` 与 `clip(display, BODY_CHARS)` 生成 `summary` 和 `body`。
- **预期效果**：避免超 200 字英文推文/短帖为同一段开头文字付费翻译两次，减少 `pending.json` 条目数与 DeepSeek token 消耗。
- **改动大小**：极小（在 `derive_summary` 为真且无需单独等待短摘要时只排队 `body`，或仅在 `body` 超过阈值且确实需要优先预览时才单排 `summary`）。
- **风险**：低；若改为只译 `body`，在 `body` 尚未译回前该长推文列表页会先显示原文或空摘要，需按阅读偏好在“省额度”与“先出摘要预览”间取舍。

---

### 03. 【省额度 / 性能】纯 `tg.db` 数据提交每轮触发完整 GitHub Actions（含 Playwright Chromium）且无依赖缓存

- **问题**：Mac mini 发布器每轮都会向 `main` 推送一笔 `Refresh public collection data` 提交（仅改动 `tg.db` 甚至为空提交）；而 `news-release-validation.yml` 监听 `main` 的全部 `push`，既未跳过纯数据提交，也未配置 `concurrency` 取消或 pip/Playwright 缓存，导致每小时（若按目标频率提至每 30 分钟则翻倍）都在 GitHub 免费 runner 上重新下载依赖与 Chromium 并跑完整测试集。
- **证据**：
  - `.github/workflows/news-release-validation.yml:3-5, 11-53`：`on: push: branches: [main]`，无 `paths-ignore`、无缓存步骤，每轮执行 `pip install -r requirements-test.txt`、`playwright install --with-deps chromium`、`pytest` 与 `node --test`。
  - `tools/mac_publish.py:362-366`（`run_cycle`）及 `tools/mac_publish.launchd.plist.example:27-31`：每小时固定构造并推送 `main` 数据提交（库无变化也建空提交）。
  - `NOT-DOING.md:8`：明确暂不升级 GitHub Pro，仓库使用免费 Actions 额度。
- **预期效果**：消除纯数据提交触发的 90% 以上无效 Actions 消耗，避免耗尽月度免费额度；对真正改代码的提交增加 pip/Playwright 缓存也能缩短 CI 等待时间。
- **改动大小**：小（在 `.github/workflows/news-release-validation.yml` 中增加缓存及纯数据提交快速跳过逻辑）。
- **风险**：中；`news-release-validation.yml:13` 注明发布门禁依赖该 job 名与 workflow 路径，若使用 `paths-ignore` 会导致数据提交无 check 记录；建议保留 workflow 触发，在 job 开头检查与父提交差异仅含 `tg.db` 或为空时直接早退返回 0（仅跳过安装 Chromium 与测试），兼顾门禁名称与省额度。

---

### 04. 【阅读体验 / 省额度】博主沿用条目（X 收件箱 / `_keep_recent` / 失败保留）永远吃不到后续补齐的译文缓存

- **问题**：`rebang.bloggers` 的翻译回填循环仅处理 `item.get('fetched_at') == fetched_at`（本轮新构造）的条目；但 X 收件箱复用同包/旧包卡片、YouTube/X/微博/公众号经 `_keep_recent` 合并旧帖、以及单号失败降级保留的旧帖，均沿用首次抓取时的旧 `fetched_at`。当第 1 轮把这些英文帖排进 `pending.json`、随后 DeepSeek 译完写入 `cache.json` 后，第 2 轮及以后因 `fetched_at` 不等于当前时间而跳过回填，导致译文已经花钱产出却长期不在站上生效。
- **证据**：
  - `rebang/bloggers/run.py:483-486`（`run`）：`if item.get('fetched_at') == fetched_at:` 才调用 `apply_translation` 与 `translate_comments`。
  - `rebang/bloggers/x_inbox.py:228-232, 244-245`（`read_inbox`）：同一 `x_package_at` 或缓存残留卡片直接返回 `candidate.card`，保留旧 `fetched_at`。
  - `rebang/bloggers/run.py:337-356`（`_keep_recent`）及 `451-457`：保留的旧条目维持旧 `fetched_at`。
- **预期效果**：英文 X 推文、YouTube 视频与缓存保留的英文博客在 `cache.json` 补齐后的下一次建站即可立刻显示中文译文与中文热评，消除“已花额度翻译却永远看英文”的断层。
- **改动大小**：小（`rebang/bloggers/run.py:483-486` 放开对非中文且未译完/评论未译完的沿用条目做缓存回填）。
- **风险**：低；需确保回填仅更新 `translated`/`translation`/`comments[*].text_zh`，不篡改 `fetched_at`，并避免因沿用条目重复触发不必要的 `pending.json` 脏写。

---

### 05. 【性能】`rebang.archive.build` 在站点构建模式仍全量读取并排序所有历史归档日文件

- **问题**：正常站点构建传入已生成 `publication_id` 的 `meta.json`，此时 `search-index.json` 的数据完全来自本轮 `incoming` 与 `id-index.json` 核验。但 `rebang/archive/build.py` 紧接着仍遍历 `var/rebang/archive/` 下的每一天历史 JSON，逐个反序列化并排序，随后因 `() if publication else items_out` 什么也不做就把结果丢弃，返回值 `dates` 也被调用方忽略。随着归档天数累计，每次建站都会做线性增长的无效磁盘 I/O 与 JSON 解析。
- **证据**：
  - `rebang/archive/build.py:364-404`（`build`）：`if publication:` 已构建完 `searchable`，但第 379–403 行仍执行 `for path in _day_files(archive_dir): day = _load_json(path) ...`，并在第 396 行空转。
  - `rebang/site/builder.py:471, 605, 626`（`_run_archive`、`build`）：站点构建固定先写带 `publication_id` 的 `meta.json`，再调用 `archive.build(items, out_dir)` 且不读取其返回值。
- **预期效果**：将站点构建阶段的归档步骤开销从 `O(全部历史天数 × 历史条目)` 降为 `O(本轮变更天数)`，长期运行后建站耗时保持稳定。
- **改动大小**：小（在 `publication` 模式下跳过历史日文件遍历；若需保留返回字典里的 `dates`/`item_count` 字段，可由已加载的 `id_index` 统计或仅在独立归档模式计算）。
- **风险**：低；需核对 `tests/test_rebang_archive.py` 对 `build()` 返回字段的断言，保证无 `publication_id` 的独立调用路径行为完全不变。

---

### 06. 【性能 / 省带宽】生产发布链路仍每轮采集 13 个未上站旧试跑源并打包双份 Telegram `media/`

- **问题**：Mac mini 发布器每轮仍执行旧站 `pipeline.py`，其中两项开销在 v11 成为唯一线上站点后已成冗余：其一，`trial.run` 按每源至少隔 1 秒抓取 `trial-sources.json` 中 13 个试跑源写入 `tg.db` 的 `trial_item` 表（其中 `apple-newsroom` 还被 `rebang.ingest` 重复抓取），这些数据在 v11 上均不展示；其二，旧站构建复制一份 `media/` 到 `site/media/`，v11 构建又复制一份到 `site-v11/media/`，导致 `gh-pages` 仓库与 `news-sync.sh` 每 20 分钟拉取的压缩包长期携带双份 Telegram 图片及整套旧站页面。
- **证据**：
  - `tools/mac_publish.py:332`（`run_cycle`）：每轮调用 `pipeline.py`。
  - `pipeline.py:40-42`、`trial-sources.json:11-25`、`shiguang/ingest/trial.py:139-162`：每小时抓取 13 个试跑源并 `time.sleep(1)`。
  - `shiguang/site/pages.py:198-201`、`rebang/site/builder.py:391-406`、`tools/publish_pages.sh:43-58`：`site/media/` 与 `site-v11/media/` 同进 `gh-pages`。
  - `docs/rebang-v1/OPERATIONS.md:8, 49`：线上 nginx 仅提供 `/rebang/`，保留旧站树仅为兼容 `news-sync.sh` 旧格式校验。
- **预期效果**：停用未使用的试跑源抓取可减少无效外部请求、缩短发布周期并减缓 `tg.db` 增长；待条目 13 的 `news-sync.sh` 升级完成后进一步去除双份 `media/` 与旧站冗余文件，可显著缩小 `gh-pages` 体积与同步耗时。
- **改动大小**：分两步——停用试跑源为小改动；解耦旧站产物与双份媒体为中～大改动（依赖条目 13）。
- **风险**：中；**【标记：涉及停止写入生产 `tg.db` 的 `trial_item` 表及调整发布包结构，不改库结构，须经阿欢确认并先更新 `news-sync.sh` 校验后再裁旧站文件】**。

---

### 07. 【性能 / 可靠性】YouTube RSS 故障时 13 频道串行 `sleep(20)` 阻塞整轮刷新，且 `rebang_refresh.sh` 退出码与单步容错设计冲突

- **问题**：
  1. YouTube 官方 RSS 接口经常整段返回 404/500，但 `channel_posts` 对每个频道失败后固定 `sleep(20)` 重试一次，且 `_platform_youtube` 对全部 13 个频道严格串行执行，最坏仅睡眠等待就超过 260 秒，再加上 `rebang_refresh.sh` 依次串行跑 `tgmeta → hotsearch → bloggers → ingest → build`，极易拖慢整轮发布。
  2. `rebang_refresh.sh` 头注释声明“任何一步失败：保留上一份数据继续往下走；建站失败则不替换 site-v11”，但末尾 `[ -z "$failed" ]` 使任一前置采集步非零退出就令脚本整体返回 1，而 `mac_publish.py` 以 `check=True` 调用它，导致单个辅助步骤意外失败即阻断整轮发布。
- **证据**：
  - `rebang/bloggers/youtube.py:30, 206-215`（`RETRY_PAUSE = 20`、`channel_posts`）与 `rebang/bloggers/run.py:233-250`（`_platform_youtube`）及 `rebang/contract/bloggers.json:51-65`（13 个频道）。
  - `tools/rebang_refresh.sh:5, 36-40, 71-80`（`step` 与末尾 `[ -z "$failed" ]`）。
  - `tools/mac_publish.py:336`（`run('sh', 'tools/rebang_refresh.sh', '--no-publish', ...)`，内含 `check=True`）。
- **预期效果**：同轮 YouTube RSS 连续失败后快速切换公开页兜底（不再逐频道盲等 20 秒），并合理并发彼此独立的抓取步骤/平台，可将单轮采集耗时大幅压缩；同时明确区分“建站/入库致命失败”与“辅助采集步失败”，避免整轮发布被偶发异常误杀。
- **改动大小**：中（优化 YouTube 同轮退避与 `rebang_refresh.sh` 步骤并行/退出码策略）。
- **风险**：低～中；并发抓取需保持同域名请求间隔与缓存写隔离，退出码放宽需确保 `build` 或 `ingest` 失败仍严格返回非零，防止静默发布坏数据。

---

### 08. 【性能 / 阅读体验】微信读书兜底路径每轮重复拉取数 MB 正文页且丢弃已解析的 `og:url` 原文链接

- **问题**：5 个微信读书公众号因 `/web/mp/articles` 常回 `-2041` 而走 `/api/mp/cover` + `/web/mp/content` 兜底。其一，`content_meta` 专门解析了 `og:url` 存入 `meta['url']`，但 `wechat_posts` 只回填了 `meta['published']`，漏掉了 `meta['url']`，导致文章链接停留在短链；其二，即便某公众号最新 `review_id` 与上一轮完全相同，每轮仍会重新拉取数 MB 的 `/web/mp/content` HTML 正文页，既浪费带宽又增加微信读书限流或超时风险。
- **证据**：
  - `rebang/bloggers/weread.py:173`（注释说明正文页可达数 MB）、`311-329`（`content_meta` 解析 `og:url` 到 `out['url']`）、`374-398`（`wechat_posts` 仅赋值 `row['published'] = meta['published']`，且未按 `review_id` 缓存结果）。
  - `docs/rebang-v1/MODULES.md:44`：明确约定 `+ /web/mp/content 补发布时间和原文链接`。
- **预期效果**：对已解析过的 `review_id` 直接复用缓存的发布时间与原文链接，每轮省去最多 5 次多 MB HTML 下载并降低接口失败率；同时兑现原文规范链接回填。
- **改动大小**：小（在 `rebang/bloggers/weread.py` 增加有上限的 `review_id` 元数据缓存，并在 `meta.get('url')` 合法时写入 `row['url']`）。
- **风险**：低；需校验 `og:url` 仍为合法 `https://mp.weixin.qq.com/...` 地址再覆盖短链。

---

### 09. 【性能 / 可靠性】本地翻译/抽取缓存无脏写短路且无限增长，`tg.db` 读取无时间窗过滤

- **问题**：
  1. `Cache.save()` 在 `_dirty_entries` 和 `_dirty_pending` 均为空时仍加锁重读整个 `cache.json`/`pending.json`，对每一条历史记录重算 SHA-256 `text_key` 和 `json.dumps().encode('utf-8')`，并以 `indent=1` 全量原子重写；`rebang.ingest` 与 `rebang.bloggers` 每轮都会调用它。
  2. `ExtractCache`（`pages.json`）在 `report['fetched'] == 0` 时仍无条件重写，且与 `translations.json`、`cache.json` 一样均无过期清理机制，文件随月数单调膨胀。
  3. `rebang.ingest` 读取 `tg.db` 时执行 `select ... from msg where ch=? order by id desc`，遇到早于 14 天窗口的消息仅 `continue` 而不提前终止或加 SQL `ts` 条件，每次刷新都全量扫描 18 个频道全部历史消息。
- **证据**：
  - `rebang/translate/__init__.py:64-95, 116-147, 152`（`Cache.save`、`_read_section`、`_cache_row`、`_write_atomic`）。
  - `rebang/extract/__init__.py:181-203, 286`（`ExtractCache`、`apply_extraction`）。
  - `rebang/ingest/core.py:242-246`（`telegram_items`）、`648-653, 766-767`（`translations.json`）。
- **预期效果**：空转轮次省去全量哈希校验与大 JSON 重写，抑制本地磁盘与内存占用随时间膨胀，加快 `rebang.ingest` 与翻译器保存速度。
- **改动大小**：小～中（加 dirty 短路、为 `pages.json`/`translations.json` 增加按窗口淘汰、在 `telegram_items` 加安全边界早停或 SQL 过滤）。
- **风险**：低；`tg.db` 历史消息若存在少量乱序时间，早停需留出余量或改用 `WHERE ts >= ?`；`cache.json` 若清理需留足保留期（如 90–180 天），避免误删仍在使用的译文导致重复花钱。

---

### 10. 【性能 / 可靠性】`RequestStore` 每次事务双次全表 SHA-256 验封 + `PRAGMA quick_check` 存在长周期锁竞争瓶颈

- **问题**：私有翻译请求状态库 `RequestStore._transaction` 在每一次读写事务入口都会执行 `PRAGMA quick_check` 并全表扫描 `requests` 与 `segments` 逐行 `json.dumps` 计算 SHA-256 校验 `seal`，写事务提交前还要再全表扫描重算一次；同时 `translate_deepseek.py` 默认开 4 线程并发执行 `claim_batch` 与 `finish_batch`（后者仅对锁冲突重试 2 次：`0.05s`、`0.10s`），且 `unclaimed_keys` 对待查键逐条执行 `SELECT`。随着 `requests` 表长期积累到数万条记录，单次事务耗时与持锁窗口会线性拉长，极易引发并发锁超时与批结算失败。
- **证据**：
  - `rebang/translate/request_state.py:58-75`（`_digest` 全表扫描+逐行序列化哈希）、`141-165`（`_transaction` 每次事务入口 `PRAGMA quick_check` + `_digest`，写提交前再 `_digest`）、`251-254`（`unclaimed_keys` N+1 查询）、`272-284`（`finish_batch` 仅 2 次短退避重试）。
  - `tools/translate_deepseek.py:250, 347`（默认 `threads=4` 并发调 `claim_batch`/`finish_batch`）。
- **预期效果**：近期可先在应用层串行化写库访问/扩大退避并批量化 `unclaimed_keys` 查询，立即可消除多线程锁冲突；中长期优化验封粒度或按周期归档已结算历史请求，避免翻译器随时间变慢甚至不可用。
- **改动大小**：应用层锁协调与批量查询为小改动；若改变 `seal` 校验算法或表结构则为中改动。
- **风险**：高；**【标记：若调整 `requests.sqlite3` 的表结构、归档策略或 `seal` 算法，涉及私有状态库结构变更与不可回退约束，必须单独做迁移方案与双复核，且不可替换/清空现有请求库】**；仅在 `translate_deepseek.py` 侧加进程内互斥锁保护 `store` 调用并优化 `unclaimed_keys` 批量 SQL 则不改库结构、风险低。

---

### 11. 【可靠性 / 性能 / 代码质量】`tgmeta` 评论时间解析缺判空隐患，且多处存在重复 `BeautifulSoup(str(node))` 解析与串行子进程开销

- **问题**：
  1. `rebang/tgmeta/__init__.py:321` 直接计算 `now - _when(got)` 而未判断 `_when(got)` 是否为 `None`，一旦缓存中的评论 `fetched_at` 字符串损坏，将抛出未捕获的 `TypeError` 中断整轮 `tgmeta` 刷新。
  2. `tgmeta._text`、`bloggers.common.html_blocks.inline_text` 在已解析的 DOM 上对每个节点再执行 `BeautifulSoup(str(node), 'html.parser')`；`extract.extract_html` 更将同一篇文章连续解析 3 遍（`BeautifulSoup(html, 'lxml')` → `BeautifulSoup(str(root), 'lxml')` → `html_blocks(str(target))`）。
  3. `tgmeta.refresh` 逐频道串行起 `curl` 子进程（无连接复用）且在频道循环内每次全量扫描 `msgs.items()`（`O(频道数 × 总消息数)`）。
- **证据**：
  - `rebang/tgmeta/__init__.py:33-43`（`_text`）、`215-220`（`_get` 子进程 `curl`）、`299`（每次遍历全部 `msgs`）、`320-322`（`now - _when(got)` 未判空）。
  - `rebang/bloggers/common.py:276-282`（`inline_text` 重复 `BeautifulSoup(str(node))`）。
  - `rebang/extract/__init__.py:157, 164, 170`（`extract_html` 三次解析同一 HTML）。
- **预期效果**：消除缓存异常时间戳引发整轮崩溃的隐患，减少采集阶段的 HTML 重复序列化/解析 CPU 开销，加快 `tgmeta` 刷新速度。
- **改动大小**：小～中（修判空、按频道预分组与消除重复 `BeautifulSoup` 为小改动；复用 HTTP 连接为中改动）。
- **风险**：低；改造 `_text`/`inline_text` 时改为只读遍历子节点（处理 `<br>` 与跳过标签）即可避免修改原树影响调用方。

---

### 12. 【可靠性 / 性能】`deploy/news-sync.sh` 在 `gh-pages` 无变更时仍原地轮换目录，覆写 `.news-sync-previous` 破坏真实回退版本

- **问题**：服务器 `news-sync.timer` 每 20 分钟运行一次，而 Mac mini 发布频率低于此（每小时 `:05` 一次）。当 `gh-pages` 尚未更新时，`deploy/news-sync.sh` 不仅仍全量下载、解压并哈希校验整个压缩包，而且在 `added=0, removed=0, changed=0` 的情况下依然执行 `renameat2` 目录交换并删掉旧的 `.news-sync-previous`、将相同内容的树挪过去——导致不到 20 分钟后 `.news-sync-previous` 就变成与现网完全一致的副本，真正上一版的回退备份被静默摧毁。
- **证据**：
  - `deploy/news-sync.sh:55-60`（无条件 `curl` 下载全量 tarball）、`303-308`（计算 `added`/`removed`/`changed` 却未判空早退）、`335-356`（无条件执行 `renameat2`、`shutil.rmtree(previous)`、`os.rename(stage, previous)`）。
  - `deploy/news-sync.timer:5`（每 20 分钟触发）。
  - `docs/rebang-v1/OPERATIONS.md:46`：明确将 `/var/www/news.kwinweng.com.news-sync-previous` 作为站点内容出错时的上一版回退路径。
- **预期效果**：无变更同步直接早退不轮换，保住 `.news-sync-previous` 始终指向真正的上一发布版本；若同步前先比对远端分支 commit 或 ETag，还可省去 2/3 的服务器下载与解压 I/O。
- **改动大小**：小（在 `added == removed == changed == 0` 时直接打印 `unchanged=true` 退出 0，可选加下载前变更检测）。
- **风险**：低～中；涉及服务器部署脚本，上线需按运维规矩审批更新 DO 上的脚本，并补充 `tests/test_news_server_sync.py` 回归用例。

---

### 13. 【可靠性】`deploy/news-sync.sh` 仅校验旧站结构与新鲜度，未对线上实际服务的 `rebang/`（v11）产物做门禁校验

- **问题**：`https://news.kwinweng.com/` 实际由 nginx 挂在 `rebang/` 子目录，但 `deploy/news-sync.sh` 的 `candidate()` 只校验旧站的 `index.html`、`archive/manifest.json`、`archive/data/*.json` 与 `data/live.json` 时间戳，对 `rebang/` 仅做了通用的隐私字段扫描，既不检查 `rebang/index.html` 和 `rebang/data/meta.json` 是否存在，也不检查 `fixture === false`、`counts.news >= 1` 或 `built_at` 新鲜度。与此同时，`tools/publish_pages.sh:47` 若 `site-v11` 缺失会静默略过 `rebang/` 目录而不报错。
- **证据**：
  - `deploy/news-sync.sh:243-299`（`candidate`）：全程仅校验旧站结构与 `data/live.json` 的 `updated`，未检查 `rebang/index.html` 或 `rebang/data/meta.json`。
  - `tools/publish_pages.sh:47-59`：`if ... [ -f "$rebang_site/index.html" ] && [ -f "$rebang_site/data/meta.json" ]` 不满足时静默跳过打包 `rebang/`。
  - `docs/rebang-v1/OPERATIONS.md:8`：nginx 通过 `try_files /rebang$uri ...` 提供根路径服务。
- **预期效果**：接收端直接兜底拦住缺 `rebang/`、空新闻、fixture 样例或过期 v11 发布包，也为后续正式移除旧站树（条目 06）提供前提条件。
- **改动大小**：小（在 `deploy/news-sync.sh` 增加 `rebang/index.html`、`rebang/data/meta.json`、`rebang/data/search-index.json` 的结构与新鲜度校验；在 `tools/publish_pages.sh` 当 `REBANG_PUBLISH!=0` 且缺 `site-v11` 时明确退出 1）。
- **风险**：低～中；需同步更新 `tests/test_news_server_sync.py` 与 `tests/test_publish_pages.py` 中的测试夹具，并按规矩审批同步服务器脚本。

---

### 14. 【可靠性 / 阅读体验】`web-v11` 脚本与样式缺少内容哈希或版本参数，换版后易出现旧代码配新数据

- **问题**：`web-v11/index.html` 对图标和 manifest 都加了 `?v=20261201` 版本参数，旧站 `shiguang/site/build.py` 也给 `style.css`/`app.js` 生成了内容哈希文件名；但 v11 现行的 `app.css`、`lib.js`、`health.js`、`app.js` 及注入的 `features/*.js` 全部使用裸文件名无版本参数。由于 `meta.json` 和数据文件按 `no-store` 或版本参数强刷，在浏览器或 iOS 主屏幕 PWA 强缓存静态资源时，换版后极易出现“旧版 JS 解析新版 JSON 结构”的兼容问题。
- **证据**：
  - `web-v11/index.html:17-23, 50, 146-149`：图标带 `?v=20261201`，而 `app.css`、`lib.js`、`health.js`、`app.js` 无任何版本串。
  - `rebang/site/builder.py:450-458`（`_inject_features`）：注入 `<script src="features/{n}"></script>` 无版本参数。
  - `shiguang/site/build.py:70-90`（`publish_assets`）：旧站已有成熟的内容哈希方案。
  - `docs/rebang-v1/CHINESE-NEWS-PUBLICATION.md:8`：明确记录“已经加载的旧站代码须刷新切到新版本”。
- **预期效果**：每次前端 CSS/JS 变更后自动产生新查询参数（如 `?v=<sha256前10位>`）或内容哈希文件名，确保 `index.html` 与其加载的脚本、样式及数据契约始终同版一致。
- **改动大小**：小（在 `rebang/site/builder.py` 复制 `web-v11/` 后按文件内容计算短哈希，重写 `index.html` 中的 `app.css`/`*.js`/`features/*.js` 引用）。
- **风险**：极低；保持源文件原名不变仅追加 `?v=<hash>` 时，对现有服务器路径与多数测试几乎零破坏。

---

### 15. 【可靠性】`tools/rebang_refresh.sh` 单步容错承诺与退出码不一致，且 `hotsearch.json` 非原子写入

- **问题**：除条目 07 提到的退出码冲突外，`rebang.hotsearch` 写出 `var/rebang/in/hotsearch.json` 直接调用 `out.write_text(...)`，未像 `rebang.bloggers` 和 `rebang.ingest` 那样写临时文件再 `os.replace`，进程被中断时可能留下半写损坏的 JSON；此外 `rebang_refresh.sh:29-31` 遇到锁被占用时返回退出码 0（`skipped`），在单独调用场景下容易与正常成功混淆（目前全靠 `mac_publish.py:337` 事后用 `samestat(meta)` 补拦）。
- **证据**：
  - `rebang/hotsearch/__main__.py:34`（`out.write_text(...)` 非原子写），对比 `rebang/bloggers/run.py:499-504`（`write_atomic`）与 `rebang/ingest/core.py:403-407`（`_write_json`）。
  - `tools/rebang_refresh.sh:28-32`（`flock -n 9` 抢锁失败返回 `exit 0`）与 `36-40, 78-80`。
  - `tools/mac_publish.py:337`（额外用 `samestat` 兜底检测刷新未发生）。
- **预期效果**：消除中断导致半写 `hotsearch.json` 的风险，并让锁冲突与采集成功有清晰可区分的状态信号。
- **改动大小**：极小（`rebang/hotsearch/__main__.py` 改用临时文件 + 原子替换；整理 `rebang_refresh.sh` 锁冲突与分步失败退出码约定）。
- **风险**：低；需核对 `tests/test_rebang_refresh_entry.py` 与 `tests/test_rebang_hotsearch.py` 对退出码的既有断言。

---

### 16. 【性能 / 省带宽】`search-index.json` 使用 `indent=1` 缩进且每条冗余复制 2–3 份标题与摘要字段

- **问题**：公开的 `data/search-index.json` 由 `rebang/archive/build.py` 的 `_write_json` 以 `indent=1` 美化输出（而站点其他数据文件在 `builder.py:_write` 均采用紧凑 `separators=(',', ':')`）；同时 `_search_entry` 为每条记录重复存了 `title` / `original_title` / `display_title` / `translation_title` 与 `summary` / `original_summary` / `summary_source` / `display_summary` / `translation_summary`，未翻译条目也固定携带 4 个空字符串字段。该文件既被浏览器拉取，也被 `mac_publish.py` 每轮经公网 HTTPS 下载核对。
- **证据**：
  - `rebang/archive/build.py:77, 417`（`_write_json` 固定 `indent=1`），对比 `rebang/site/builder.py:447`（`separators=(',', ':')`）。
  - `rebang/archive/build.py:190-229`（`_search_entry` 字段 2–3 倍重复）。
  - `tools/mac_publish.py:302-313`（每轮通过 HTTPS 下载全量 `data/search-index.json` 比对）。
- **预期效果**：明显减小 `data/search-index.json` 文件体积，降低移动网络加载耗时、减少 `gh-pages` 仓库提交体积增量并加快 `mac_publish.py` 基线拉取。
- **改动大小**：小～中（公开 `search-index.json` 改为紧凑序列化，并精简等价重复字段，同步更新 `web-v11/features/search.js` 读取逻辑）。
- **风险**：低；须保留 `web-v11/features/search.js:44-47` 校验中文发布门禁所需的 `summary_source` 与原文/译文区分，并更新相关契约单测。

---

### 17. 【性能 / 省带宽】`bloggers.json` 打包全量预览条目但前端建流未复用，打开博主页触发双份加载

- **问题**：建站时 `build_bloggers` 把每个平台和每个账号最新 10 条完整帖子（包含公众号/博客长 `blocks` 正文块和评论列表）全部塞进 `data/bloggers.json`；但前端 `ensureBloggers()` 拉下整个 `bloggers.json` 后，`bloggerFeed()` 初始化流时直接把 `streams` 设为 `page: 0, queue: []`、`rows: []`，完全没用 `bloggers.items` 渲染首屏，紧接着 `loadSeg()` 立刻并发请求所有有内容平台的 `blogger/<plat>/all/page-1.json`，把相同帖子完整再下载一遍。`bloggers.items` 实际只被用来预热内存 `items` 和查找个人页头像。
- **证据**：
  - `rebang/site/builder.py:260-288, 586-595`（`build_bloggers` 将 6 平台 57 账号的 preview 完整帖子全部写入 `bloggers.json` 并同时写入 `blogger/<plat>/<key>/page-N.json`）。
  - `web-v11/app.js:581-593, 603-608, 640, 675-683, 729-735`（`bloggerFeed`、`updateBlFoot`、`loadSeg`、`ensureBloggers`）。
- **预期效果**：将 `bloggers.json` 瘦身为轻量元数据索引（平台、账号列表、头像、状态），把 `id-index.json` 统一指向 `blogger/<plat>/all/page-N.json`（或反过来让前端直接消费 `bloggers.json` 渲染首屏不重复拉 `page-1.json`），大幅减少博主页首开流量与渲染延迟。
- **改动大小**：中（需同步调整 `rebang/site/builder.py`、`rebang/archive/build.py:111` 索引路径与 `web-v11/app.js`）。
- **风险**：中；涉及 `bloggers.json` 契约和博主版本一致性校验（`blogger_revision`），需全量跑完博主分页与深链浏览器测试。

---

### 18. 【性能 / 阅读体验】首屏冷启动阻塞等待全部 5 个频道与热搜并立即预拉 `search-index.json`，无变更刷新仍重拉索引

- **问题**：
  1. `boot()` 拿到 `meta.json` 后，`loadAll()` 通过 `Promise.all` 阻塞等待全部 5 个频道的 `page-1.json` 以及 `hotsearch.json` 全部返回，才执行 `renderChannels()` 并解除 `aria-busy="true"`；然而 `gateChannels()` 渲染后立刻将第 2–5 频道全部设为 `hidden`，意味着首屏用户被迫为 4 个当前不可见的频道和热搜买单。
  2. `boot()` 随即挂载搜索模块，`search.js` 立刻以 `cache: 'no-store'` 下载全站 `search-index.json`，即便用户本次根本不搜索。
  3. 手动刷新（`doRefresh`）检查到 `meta.json` 版本完全未变（`changed === false`）时，仍无条件重拉 `search-index.json`、清空 `idIndex` 并重新触发收藏全量校验。
- **证据**：
  - `web-v11/app.js:307-319`（`loadAll` 一次性 `Promise.all` 拉 5 频道 + 热搜）、`471-475`（`gateChannels` 隐藏 2–5 频道）、`1913-1928`（`boot` 等 `loadAll` 完成后才首绘并立刻 `mountFeature('search')`）。
  - `web-v11/features/search.js:96, 212`（挂载即 `refresh()` 拉 `search-index.json`）。
  - `web-v11/app.js:1359-1368`（`changed === false` 分支仍调 `mounted.search?.refresh?.()`、`idIndex = null`、`mounted.favorites?.refresh?.()`）。
- **预期效果**：首屏仅等待第 1 频道 `page-1.json`（宽屏再并行拉热搜卡）即可渲染，其余频道后台预取或切换时加载；`search-index.json` 改为首次打开搜索面板时按需加载；版本未变刷新不再发冗余请求，显著提升移动端/弱网首屏速度。
- **改动大小**：中（拆分 `loadAll` 首频道渲染与后台预取，改造 `search.js` 懒加载并跳过无变更重拉）。
- **风险**：低～中；需确认深链启动、下拉刷新与离线浏览器用例对 `boot()` 后状态就绪的时序假设。

---

### 19. 【性能 / 可靠性】打开正文因隐藏收藏槽静默触发收藏列表校验，`findItem` 缺请求去重且对失效收藏反复重拉 `id-index.json`

- **问题**：
  1. v16/v17 已把正文收藏操作移到底部浮条 `#dFav`，并通过 `.article-body .fav-slot{display:none}` 隐藏了正文内旧槽位；但每次打开任意正文时 `openItem()` 仍调用 `attachFav()` → `mountFeature('favorites')` → `favorites.js:mount()` → `refresh()` → `checkRows()`，导致用户从未点开收藏页却在首次看正文时静默发起最多 30 个并发的 `findItem()` 请求。
  2. `findItem()` 没有按目标 JSON 文件做在途请求去重，同一分页中的多条收藏会并发拉取同一文件多次；更严重的是，对已滑出 14 天窗口、不在 `id-index.json` 中的失效收藏，每条在第 1 次查不到后会执行 `idIndex = null` 并以 `cache: 'no-store'` 重拉一次 `id-index.json`，多条旧收藏并发校验时会造成 `id-index.json` 请求风暴。
- **证据**：
  - `web-v11/app.css:773`（`.article-body .fav-slot{display:none}`）、`web-v11/app.js:1021-1025`（`attachFav` 触发 `mountFeature('favorites')`）、`1158-1159`（`openItem` 调用 `attachFav`）。
  - `web-v11/features/favorites.js:214-226, 266`（挂载即对最多 30 条收藏并发调 `resolveFavorite`）。
  - `web-v11/app.js:321-365`（`findItem` 无按文件去重，第 362 行查不到即清 `idIndex = null` 重试）。
- **预期效果**：打开正文不再误触发收藏页挂载与网络突发请求；打开收藏页时同文件只发一次请求、失效收藏不再反复击穿重拉 `id-index.json`。
- **改动大小**：小（`attachFav` 直接使用 `RebangFavorites.attachButton` 或清理已隐藏槽位；在 `findItem` 增加按 epoch+path 的请求去重，且同轮已新拉过的 `id-index.json` 不再清空重试）。
- **风险**：低；需核对收藏按钮在正文页与收藏页之间的状态同步测试（`tests/rebang_features.test.js`、`tests/test_rebang_archive_browser.py`）。

---

### 20. 【阅读体验 / 代码质量】前端搜索交互与桌面看图存在明确体验缺陷，`app.css` 存在选择器写错与三代样式层叠冗余

- **问题**：
  1. **搜索交互与渲染性能**：`search.js` 在每次 `input` 事件同步全量扫描并渲染全部命中结果（无防抖、无条数上限、图片缺 `loading="lazy" decoding="async"`），输入常见单字即可瞬间插入数百上千个 DOM 节点并触发大量图片请求；且搜索和收藏条目 `<article role="button" tabindex="0">` 只有点击监听，缺桌面键盘 Enter/Space 触发。
  2. **桌面端全屏看图无法点空白关闭**：`app.js:1718` 的 `#zoomView` `click` 监听体是空注释 `{ /* tap handled in touchend */ }`，导致无触摸事件的桌面浏览器点击暗色遮罩或未缩放图片毫无反应。
  3. **样式错配与三代层叠债务**：`app.js:627` 渲染博主平台筛选按钮使用类名 `bl-chip`，但 `app.css:1018-1020` 的 v17 规则错写为 `#platChips .chip` / `#platChips .chip.on`，导致新视觉完全未命中、回退到旧 v16 黑白胶囊；此外 `app.css` 完整堆叠了 v10–v13、v16、v17 三代样式（如 `.tabbar` 定义 4 次）并残留已下线功能的死选择器（`.carousel`、`.rebang-history-*` 等），同时 `lib.js:16-21` 的 `parts()` 每次时间格式化都重建 `Intl.DateTimeFormat` 实例。
- **证据**：
  - `web-v11/features/search.js:52-56, 129-140, 176-190` 与 `web-v11/features/favorites.js:143-144, 253-265`。
  - `web-v11/app.js:1718, 1752-1766`（`bindZoom` 空 `click` 回调）与 `web-v11/app.css:417`。
  - `web-v11/app.js:627`（`class="bl-chip"`）对比 `web-v11/app.css:561-563, 1017-1020`；三代覆盖与死样式见 `web-v11/app.css:82-83, 103, 325-333, 500, 897, 1041`。
  - `web-v11/lib.js:16-21, 36-39, 65-70`（`parts` 每次 `new Intl.DateTimeFormat`）。
- **预期效果**：搜索输入跟手不卡顿且支持键盘打开，桌面端点击遮罩可自然关闭大图，博主平台筛选视觉与全站 v17 晨光蓝金风格对齐，并减少 CSS 维护冲突与时间格式化开销。
- **改动大小**：小～中（修 `#zoomView` 点击、`.bl-chip` 选择器、`Intl.DateTimeFormat` 缓存与搜索限流/懒加载/键盘均为小改动；清理 `app.css` 三代历史覆盖为中等改动）。
- **风险**：低；搜索防抖需兼容直接触发 `input` 后立刻断言 DOM 的自动化测试，`#zoomView` 的 `click` 需避免移动端 `touchend` 后双触发，清理旧 CSS 须配合全量浏览器截图测试核验无视觉回退。
