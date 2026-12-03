# ②-F 逐句凭证：验收卡

> 配套需求稿：[SENTENCE-RECEIPTS.md](SENTENCE-RECEIPTS.md)。离线用例只用合成数据和假翻译器，不调用真实翻译、不读密钥、不碰 `tg.db`。线上检查只读。

## 一、阿欢打开 https://news.kwinweng.com/ 能看到什么

**基线（2026-12-04 03:10 的发布）**：时事、科技与 AI、数码、工具与项目四个频道里的 66 篇网页新闻，点进详情都是中文标题 + 中文摘要 +「正文待译」。

**块 3、4 上线后（只登记新文章）**，上线后新抓到的文章，过一到两轮（约 30–60 分钟）：

| 频道 | 来源 | 应看到 |
|---|---|---|
| 时事 | BBC、NPR、DW、CNA、France 24 | 详情显示**中文正文**，标「机器翻译」，点「看原文」能展开英文 |
| 科技与 AI | OpenAI 博客、Google 博客、GitHub 博客 | 同上 |
| 数码 | Apple 新闻稿、Android Authority、MacRumors | 同上 |
| 工具与项目 | It's FOSS、selfh.st | 同上 |

**仍然「正文待译」，属于预期**：

- 还在翻译中的新文章（下一轮例程跑完前）。
- **GitHub 热门**里含代码块的 README，和其它任何含代码块的文章：等 ②-C。
- 有一句译失败、结果未知、单句太长分不开的文章：整篇不上。
- 回填前的旧文章；若 Q2 选 C（不回填），旧文章会一直待译，直到两周内滚出窗口。

**块 5 回填后（若 Q2 选 A）**：基线里的 66 篇，除上面列的例外，约 3 小时内陆续变成中文正文。

**不该变的**：所有标题、摘要、列表、轮播、搜索结果仍是中文；Telegram、博主、热搜页面不变；详情里不会出现整段英文正文（英文只在点「看原文」后出现）。

## 二、验收项（先红后绿）

每项写明对应块、怎么判红/绿。离线命令统一用：

```sh
uv run --python 3.11 --with-requirements requirements-test.txt python -m pytest -q -rs <测试文件>
```

### V1 分句样本（块 1）

- 文件：`tests/test_sentence_segmenter.py`，样本放 `tests/fixtures/sentences/seg1-samples.json`（原文 → 期望句表与类别）。
- 必含样本：普通多句；闭引号/右括号后断句（`said "We will act." Investors sold.`）；无空格断句（`Markets rose.Investors sold.`，按规则不切，整句送译）；缩写 `U.S.`、`Dr.`；小数 `3.5%`；省略号；URL 紧邻引号；列表项；图注；中英混排；纯数字/符号；超过 800 字符的单句（期望：整篇拒绝）；含 `pre` 块（期望：整篇拒绝）。
- 红：分句器模块不存在时全部失败。绿：全部样本按期望切分，同一输入两次结果逐字节相同，规则改动不升版本号的用例失败。

### V2 凭证核对：缺一不可（块 2）

- 文件：`tests/test_sentence_receipts.py`，合成条目 + 手工构造的凭证。
- 每个用例构造一份完整有效凭证，再只破坏一处，期望公开投影仍是 `web_body_pending: true`、无正文、无原文展开：
  - 少一句、多一句、两句互换、同一句重复；
  - 某句请求键对不上当前原文（原文改了一个字）；
  - 换图（同路径、同 `rel`，换文件字节）；改图注；
  - 分句器版本或 `scheme` 不认识；
  - 某句译文为空、等于原文、是英文、只有原文 1/10 长度；
  - 文章含 `pre` 块；
  - 只有普通 `cache.json` 的整段译文、只有 `translations.json` 旧译稿、Grok `fill` 写入的译文（无凭证）。
- 对照：完整有效凭证 → 投影出中文块、中文正文，原文只在展开数据里，`web_body_pending` 不出现。
- 红：块 2 之前「完整有效」对照失败（现在一律待译）。绿：全部通过。
- 另断言：公开 JSON 里搜不到任何请求键、`version`、`body_receipt`、本机路径；`#134` 的 `tests/test_rebang_body_fragments.py` 原有反例在**没有凭证**时仍全部待译。

### V3 入库登记与组装（块 3）

- 文件：`tests/test_sentence_producer.py`，临时私有库（`RequestStore.create()` 建在临时目录）、合成时钟、假 HTTP。
- 用例：
  - 新文章：每个 `translate` 句登记一次，句序表按原文顺序；`keep`/`native` 不登记。
  - 句子全部 `completed` → 下一轮写出凭证；任一 `in_progress/failed/unknown` → 不写。
  - 私有库缺失或损坏 → 不登记、不写凭证、建站成功、公开文件与无私有库时逐字节相同。
  - 开关 `off` → 不登记、发布端不认凭证。开关时间之前发布的文章不登记（回填关闭）。
  - 网页新闻正文不再进入普通 `pending.json`；标题、摘要照旧进入。
  - news-translate `--segments` 按句序表成批：同一篇的句子按原文顺序出现在同一批或相邻批次里。
  - 守卫：扫描 `rebang/`、`tools/` 源码，除执行器结算外没有任何地方调用 `RequestStore.backfill()`（防自填入口；库里分不出 `backfill()` 写的和执行器结算的，所以只能挡调用方）。
- 红：块 3 之前登记数为 0、正文仍进普通队列。绿：全部通过。

### V4 端到端离线（块 3 合并前）

- 用合成输入跑一次「入库 → 假翻译器逐句回填 → 再入库 → 建站」，在临时目录完成，不碰 `var/rebang/` 真实目录。
- 红：建站后详情仍待译。绿：详情为中文块；把假翻译器换成「漏回第 3 句」后，该篇待译、其它篇正常。

### V5 线上只读核对（块 2、3、4、5 每次换版后）

脚本思路（块 2 落成 `tools/check_body_receipts.py`；本稿只给思路，不进本 PR）：

```python
# 只读：取公开 meta 和当前发布的所有频道分页，按来源统计网页新闻的正文状态
import json, urllib.request
BASE = 'https://news.kwinweng.com/data/'
WEB = {'bbc-world', 'guardian-world', 'cna-world', 'france24-en', 'dw-world', 'npr-world',
       'google-blog', 'openai-blog', 'github-blog', 'apple-newsroom', 'android-authority',
       'macrumors', 'github-trending', 'selfhst', 'itsfoss'}  # 实际从 channels.json 读
get = lambda p: json.load(urllib.request.urlopen(BASE + p, timeout=30))
index = get('id-index.json')
seen, withheld, shown = set(), 0, []
for page in sorted({v for v in index.values() if v.startswith('channel')}):
    for it in get(page)['items']:
        if it['id'] in seen or it.get('source_id') not in WEB:
            continue
        seen.add(it['id'])
        if it.get('web_body_pending'):
            withheld += 1
        else:
            shown.append(it)
# 断言：shown 里每篇的 translation.blocks/body 通过 chinese_text()；公开 JSON 无 body_receipt/请求键
print(len(seen), withheld, len(shown))
```

| 时点 | 红（不合格） | 绿（合格） |
|---|---|---|
| 块 2 换版后 | 出现任何 `shown`（没有凭证却放了正文） | `withheld == len(seen)`，与基线一致 |
| 块 3、4 上线后 1–2 轮 | 新文章全部仍待译；或任一 `shown` 的正文有英文段落 | 上线后新抓的、无代码块的文章大部分变 `shown`，且全部通过中文检查 |
| 块 5 回填后约 3 小时 | 基线 66 篇里无代码块的仍大面积待译 | 除代码块、失败句外基本恢复；失败篇数与例程日志一致 |
| 任何时点 | 公开 JSON 里出现 `body_receipt`、请求键、本机路径 | 搜不到 |

每次换版另按 AGENTS.md「上线只读健康检查」核 `build-info.json` 的 `source_commit` 和 `meta.json` 逐字节一致；未核实不报已上线。

### V6 回滚演练（块 3 合并前）

- 离线：同一份带凭证的输入，开关 `off` 建站 → 全部待译；旧代码（块 2 之前的提交）建站 → 全部待译。两者都不报错、不读私有库。
- 线上回退一步：例程去掉 `--segments`，下一轮用量日志里逐句请求数为 0。

## 三、每块合并门槛

- 块 1、6：常规档，最新 `main` 全量 Python + Node 零失败，组 1 独立复核一轮。
- 块 2、3：高风险档，加组 3 跨家族复核，核对 Magpie `served`。
- 块 3、4、5 上线：阿欢点头（绑定提交号），dr eggbot 审，上线后跑 V5。
