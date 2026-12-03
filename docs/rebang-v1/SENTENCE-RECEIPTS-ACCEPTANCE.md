# ②-F 逐句凭证：验收卡

> 配套需求稿：[SENTENCE-RECEIPTS.md](SENTENCE-RECEIPTS.md)。离线用例只用合成数据和假翻译器，不调用真实翻译、不读密钥、不碰 `tg.db`。线上检查只读。

## 一、阿欢打开 https://news.kwinweng.com/ 能看到什么

**现在（2026-12-04 03:10 的发布）**：时事、科技与 AI、数码、工具与项目四个频道里的 66 篇官网和博客新闻，点进详情都是中文标题 + 中文摘要 +「正文待译」。

**逐句翻译开通后**，开通之后新抓到的文章，过一到两轮（约 30–60 分钟）：

| 频道 | 来源 | 应看到 |
|---|---|---|
| 时事 | BBC、NPR、DW、CNA、France 24 | 详情显示**中文正文**，标「机器翻译」，点「看原文」能展开英文 |
| 科技与 AI | OpenAI 博客、Google 博客、GitHub 博客 | 同上 |
| 数码 | Apple 新闻稿、Android Authority、MacRumors | 同上 |
| 工具与项目 | It's FOSS、selfh.st、GitHub 热门（只有一两句仓库简介） | 同上 |

**仍然「正文待译」，属于预期**：

- 还在翻译中的新文章（下一轮翻译跑完前）。
- 正文里带代码的技术文章（常见于 OpenAI、Google、GitHub 博客和 It's FOSS、selfh.st）：要等以后专门处理代码的那一步。
- 有一句译失败、结果不明、单句太长分不开的文章：整篇不上。
- 开通前就已经在站上的旧文章：如果选择补旧文章，约 2.5 小时内陆续变成中文；如果不补，会一直显示待译，两周内自然滚出列表。

**不该变的**：所有标题、摘要、列表、轮播、搜索结果仍是中文；Telegram、博主、热搜页面不变；详情里不会出现整段英文正文（英文只在点「看原文」后出现）。

## 二、验收项（先红后绿）

离线命令统一用：

```sh
uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs <测试文件>
```

### V1 分句与译文规则样本（块 1）

- 文件：`tests/test_sentence_segmenter.py`；样本 `tests/fixtures/sentences/seg1-samples.json`（原文 → 期望句表与类别），作为 `seg/1` 的**不可变回归**：任何改动让样本结果变化即失败，要改切分就升版本、另建新样本集。
- 必含样本：普通多句；闭引号/右括号后断句（`said "We will act." Investors sold.`）；无空格断句（`Markets rose.Investors sold.`，按规则不切）；缩写表各项；小数 `3.5%`；省略号；格内 `\n`；列表项；图注；纯数字/符号（`keep`）；纯中文（`native`）；#134 R2 反例 `市场动态：I, agree.`、`参见https://example.test/a"Markets rose"`、`Run. Stop. 中文。`（均须判 `translate`）；日文、韩文、俄文句（均须判 `translate`，不得判 `keep`）；只有网址的句子；超过 800 字符的单句（整篇拒绝）；含 `pre` 块（整篇拒绝）；`blocks` 只有 `hr` 而 `body` 是英文（整篇拒绝）。
- `zh_unit_ok` 样本（同一不可变样本集）：必须判拒——`市场动态：I, agree.`、`中文。\nРоссия победила.`、`投资者 sold 股票。`、含假名或谚文的译文、空串、与原文相同、原文 ≥40 个拉丁字母而译文只有两三个字；必须放行——`OpenAI 发布 GPT-5。`、`苹果推出 iPhone 17 和 macOS 新版。`、带网址的中文句。已知误拒（方向安全，样本里写明期望为拒）：含全小写专名 `npm` 的译文。
- 红：分句器模块不存在时全部失败；另对照现有 `chinese_text()`，跑同一组 `zh_unit_ok` 判拒样本，记录它放过的条数（应 ≥2），证明新规则必要。绿：全部样本按期望，同一输入两次结果逐字节相同。

### V2 凭证核对：缺一不可（块 2）

- 文件：`tests/test_sentence_receipts.py`，合成条目 + 构造的凭证。
- 每个用例先构造完整有效凭证，再只破坏一处，期望公开投影仍是 `web_body_pending: true`、无正文、无原文展开：
  - 少一句、多一句、两句互换、同一句重复；
  - `translate` 句请求键对不上当前原文（原文改了一个字）；
  - **键空间**：私有库里用普通队列的键 `request_key(句子, 'en', 'zh')` 放一条 `completed` 结果（模拟历史整段回包，内容恰好就是这一句），逐句键不存在 → 待译；逐句键 `completed` 但段表里没有对应登记，或登记的 `text`/`source` 不同 → 待译；
  - **只信当场读取**：输入条目自带一份「完整有效」的 `body_receipt`，私有库里却没有对应结果 → 待译，且该字段不出现在公开和归档产物里；私有库里的 `version`、译文在核对后被改动（同快照外）→ 以建站同一快照读到的为准，不混用；
  - **锁冲突回退**：私有库被锁时，`verified-receipts.json` 里同 id 但 `source_digest` 不同、或分句器版本不同 → 待译；`verified-receipts.json` 损坏或权限不是 0600 → 视为空、待译；私有库不可用（非锁冲突）时不使用 `verified-receipts.json`；
  - 换正文图或封面（同路径、同 `rel`，换文件字节）；本地图文件删掉；改图注；改 `h.level`；
  - 分句器版本或 `scheme` 不认识；
  - 某句译文为空、等于原文、是英文、去网址后不足原文 1/10、是 V1 的任一 `zh_unit_ok` 判拒样本；
  - 含 `pre` 块；`body` 与 `blocks` 不一致；
  - 只有普通 `cache.json` 整段译文、只有 `translations.json` 旧译稿、Grok `fill` 写入的译文（无凭证）。
- 对照（有效凭证）三种投影各一例：全 `native`（原样放出、无「机器翻译」标、`lang` 仍中文）；中文标题摘要 + 英文正文（`lang='mul'`）；普通英文文章。另加：带本地图片的有效凭证，公开块与译文块的图片都改写成 `media/…`、都没有 `local`；含纯数字图注的文章，前端仍显示中文块。
- 公开产物检查：递归检查公开 JSON 的**键名**不含 `body_receipt`，**值**里不含测试用的合成请求键和本机临时目录前缀；私有归档文件同样不含 `body_receipt`；输入里带 `body_receipt` 的同一条目两个版本不因此被判为版本冲突（该字段在最早处被剥掉）。
- #134 的 `tests/test_rebang_body_fragments.py` 原有反例在没有凭证时仍全部待译。
- 红：块 2 之前「有效凭证」对照失败（现在一律待译）。绿：全部通过。

### V3 私有库批量接口（块 3a）

- 文件：`tests/test_translation_request_batch.py`，临时私有库。
- 批量登记 N 句只开一个写事务、只做一次封存校验；批量读取返回每键状态、版本、译文且来自同一快照；锁冲突时有界重试后报 `StoreUnavailable`，不部分写入；表结构与现有库逐字节一致（旧库可读）。
- 容量：5 万条已有记录时登记 3,000 句不超时（沿用 1a-ii 的合成规模）。
- 旧结构库（只有 `requests`+`seal`）：批量登记报 `StoreUnavailable`，不建表、不改库。
- 红：块 3a 之前新接口不存在，测试 `ImportError`/`AttributeError` 失败；另用现有单条 `register_segment()` 循环 3,000 次做对照，在同样超时设置下记录耗时或锁超时，证明需要批量。绿：全部通过，旧有 `tests/test_translation_request_state.py` 不变也全过。

### V4 入库登记与组装（块 3b）

- 文件：`tests/test_sentence_producer.py`，临时私有库、合成时钟、假 HTTP。
- 用例：
  - 开关文件缺失、格式错、`enabled` 不是 `true` → 不登记、发布端不认凭证。
  - `register_since` 之后首次出现的文章才登记；GitHub 热门那种每轮刷新时间的条目，按 `first-seen.json` 只算一次。
  - **台账基线**：空台账、开关关闭跑一轮 → 窗口内全部记 `baseline`、段表无新增；再打开开关（不配 `backfill`）→ 这些条目一条都不登记，只有之后新出现的登记。
  - **旧文后就绪**：`baseline` 条目在开关打开后才把标题摘要译好 → 仍不登记。
  - **台账损坏**：`first-seen.json` 写坏 → 当轮全部记 `baseline`，不登记任何条目，内部报告有记录。
  - **回填**：`backfill` 缺 `approved` → 不回填；`backfill.channels` 只写一个频道 → 只有该频道的 `baseline` 条目被登记，其它频道不动。
  - 标题或摘要还没译好的文章不登记。
  - 每个 `translate` 句以 `sentence/1:en` 键空间登记一次，句序表按原文顺序；`keep`/`native` 不登记；原生中文文章不经翻译直接组装出凭证。
  - 句子全部 `completed` → 写出凭证；任一 `in_progress/failed/unknown` → 不写。
  - 私有库缺失或损坏 → 不登记、不出新凭证、建站成功；公开文件与无私有库时逐字节相同。
  - 私有库锁住 → 沿用上一轮凭证，已上架文章不闪回待译；原文变了则上一轮凭证不被采用。
  - 网页新闻正文不再进入 `pending.json`（按 `source_id` 判断）；标题、摘要照旧进入；博主正文照旧进入，**包括博主正文与某篇网页新闻正文逐字相同的情况**；预先放进 `pending.json` 的现有格式存量（种类 `body`/`block`，含同键被标题首先登记的记录）原样保留，不被删改。
  - 内部报告里有登记句数、凭证篇数、各拒绝原因篇数；公开 `health.json` 无这些字段。
  - 守卫：扫描 `rebang/`、`tools/` 源码，除执行器结算外没有任何地方调用 `RequestStore.backfill()`（库里分不出 `backfill()` 写的和执行器结算的，只能挡调用方）。
- 红：块 3b 之前登记模块不存在、入库仍把网页新闻正文写进 `pending.json`，对应用例失败。绿：全部通过，现有入库和翻译测试全过。

### V5 执行器（块 3c）

- 文件：`tests/test_deepseek_segments_order.py`，假 HTTP。
- 按句序表成批：同一篇的句子按原文顺序出现在同一批或相邻批；句序表缺失、损坏、含多余键 → 退回按键排序，不漏译、不报错。
- 普通队列**不**按种类过滤存量：现有格式的 `body`/`block` 存量照常译出（博主正文、同键标题都不受影响）；普通队列遇到 `src_lang` 以 `sentence/` 开头的行拒收、不发送、不结算。
- `--segments` 发给模型的语言是英文，请求里不出现 `sentence/1:` 字样；结算写回的仍是 `sentence/1:en` 键。
- 用量日志每行带 `mode`。
- 每日封顶：合成时钟跨北京时间零点，当天到 5,000 句后本轮不再领取，次日恢复；只计 `--segments` 实际发出的句子；两个进程并发时计数不超额。
- 红：块 3c 之前句序表、`mode`、封顶、`sentence/` 拒收都不存在，对应用例失败。绿：全部通过，现有 `tests/test_deepseek_runner.py` 及截断/重试测试全过。

### V6 端到端离线（块 3b 合并前）

- 在临时目录跑「入库 → 假翻译器逐句回填 → 再入库 → 建站」，不碰真实 `var/rebang/`。
- 红：建站后详情仍待译。绿：详情为中文块；把假翻译器换成「漏回第 3 句」后，该篇待译、其它篇正常。

### V7 线上只读核对（块 2、3b、4、5 每次上线后）

块 2 落成 `tools/check_body_receipts.py`；本稿只给思路，不进本 PR。

```python
# 只读：取公开 meta（含各频道轮播）和当前发布的所有频道分页，统计网页新闻正文状态
import json, urllib.request
BASE = 'https://news.kwinweng.com/data/'
get = lambda p: json.load(urllib.request.urlopen(BASE + p, timeout=30))
meta = get('meta.json')
web = {...}  # 从 rebang/contract/channels.json 取 type 为 feed/page 的来源
index = get('id-index.json')
pages = {'meta.json'} | {v for v in index.values() if v.startswith('channel')}
items = {}
for page in pages:
    data = meta if page == 'meta.json' else get(page)
    # 核对每页的 publication_id 与 meta 一致；meta.json 里取各频道 banner 条目
    for it in iter_items(data):
        if it.get('source_id') in web:
            items[it['id']] = it
withheld = [i for i in items.values() if i.get('web_body_pending')]
shown = [i for i in items.values() if not i.get('web_body_pending') and has_body(i)]  # 有中文正文的
no_body = [i for i in items.values() if not i.get('web_body_pending') and not has_body(i)]
# 断言：shown 每篇按格（段落/列表项/图注的每一行）核对：要么过 zh_unit_ok 的「译文侧」规则，
# 要么是没有任何字母的 keep 内容（纯数字、符号）。不用 chinese_text()。公开 JSON 键名不含 body_receipt
```

| 时点 | 红（不合格） | 绿（合格） |
|---|---|---|
| 块 2 上线后 | `shown` 不为空（没有凭证却放了正文） | `shown` 为空，`withheld` 与上线前一致 |
| 块 3b 上线后 | 同上 | 同上（开关仍关闭） |
| 块 4 上线后 1–2 轮 | 新文章全部仍待译；或任一 `shown` 正文有一格既不是 `keep` 内容、又不过译文规则 | 开通后新抓、无代码块的文章大部分进入 `shown`，每格都通过；开通前已在站上的旧文章仍全部 `withheld` |
| 块 5 回填后约 2.5 小时 | 旧文章里无代码块的仍大面积待译 | 除代码块、失败句外基本恢复；失败篇数与内部报告一致 |
| 任何时点 | 公开 JSON 出现 `body_receipt` 或本机路径 | 搜不到 |

每次上线另按 AGENTS.md「上线只读健康检查」核 `build-info.json` 的 `source_commit` 和 `meta.json` 逐字节一致；未核实不报已上线。

### V8 回滚演练（块 4 上线前）

- 离线：同一份带凭证的输入，开关 `enabled: false` 建站 → 全部待译；旧代码（块 2 之前的提交）建站 → 全部待译。两者都不报错。
- 线上回退一步（演练记录交 dr eggbot）：开关改 `false` 后下一轮 V7 回到 `shown` 为空；例程删掉 `--segments` 那一步后，用量日志 `mode: segments` 的请求数为 0。

## 三、每块合并与上线门槛

- 块 1、6：常规档，最新 `main` 全量 Python + Node 零失败，组 1 独立复核一轮。
- 块 2、3a、3b、3c：高风险档，加组 3 跨家族复核，核对 Magpie `served`。
- 块 2、3b、4、5 上线：阿欢点头（代码块绑定提交号；配置块绑定代码提交号 + 配置变更清单），dr eggbot 审，上线后跑 V7。
