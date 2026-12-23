// item:916 PR-1：博主信息流 P0 全部 4 项纯前端单元测试与 CSS/JS 契约回归。
// 覆盖：P0-1 引用/回复右上角原帖链接 + 原地展开判定 + 去假红框 hover；
//       P0-2 短帖原地展开原位正文槽与脚部拆分（顺序归正）；
//       P0-3 140–279 字统一展开状态机 + 展开态允许划词复制；
//       P0-4 repost/like 纯静态只读计数 + 44px 热区无重叠间距。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const L = require('../web-v11/lib.js');

const WEB = path.join(__dirname, '../web-v11');
const css = fs.readFileSync(path.join(WEB, 'app.css'), 'utf8');
const appJs = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');

const YIHUI_QUOTE_POST = {
  id: 'x-yihui_indie:2135571617451565263',
  kind: 'post',
  channel: null,
  source_id: 'x-yihui_indie',
  source_name: 'yihui_indie',
  title: '',
  summary: '我靠！！！Skillry 制作爆款视频👍👍👍',
  body: '我靠！！！Skillry 制作爆款视频👍👍👍',
  url: 'https://x.com/yihui_indie/status/2135571617451565263',
  published_at: '2026-12-23T11:02:05+08:00',
  lang: 'zh',
  translated: false,
  chinese_release: true,
  blogger: {
    platform: 'x',
    handle: 'yihui_indie',
    display_name: 'yihui_indie',
    avatar: null,
    media: [],
    metrics: {reply: 8, repost: 15, like: 126},
    quote: {
      handle: 'starkljm',
      display_name: 'Mr.鼓先生',
      published_at: '2026-12-23T10:49:27+08:00',
      url: 'https://x.com/starkljm/status/2135568439171575966',
      text: '最近我的 B 站流量有点停滞，最多日播放也就一万多\n\n昨晚尝试让GPT 在@yihui_indie 的Skillry 中选了一个适合我的 skills 直接制作\n\n今天发完三小时就破两万了，有望日播放冲击十万',
    },
  },
};

const YIHUI_REPLY_POST = {
  id: 'x-yihui_indie:2135571380540420280',
  kind: 'post',
  channel: null,
  source_id: 'x-yihui_indie',
  source_name: 'yihui_indie',
  title: '',
  summary: '8T 企业盘现在二手价都涨回来了，刚好拿来搭 NAS 备份素材。',
  body: '8T 企业盘现在二手价都涨回来了，刚好拿来搭 NAS 备份素材。',
  url: 'https://x.com/yihui_indie/status/2135571380540420280',
  published_at: '2026-12-23T11:01:00+08:00',
  lang: 'zh',
  translated: false,
  chinese_release: true,
  blogger: {
    platform: 'x',
    handle: 'yihui_indie',
    display_name: 'yihui_indie',
    avatar: null,
    media: [],
    metrics: {reply: 2, repost: 0, like: 11},
    reply_to: {
      handle: 'lqdsggd',
      text: '我前两年买的几块8t企业盘在吃灰，1000多买的😄',
      url: 'https://x.com/lqdsggd/status/2135568560839889130',
    },
  },
};

test('P0-1：列表态与详情态引用/回复卡右上角均输出「原帖 ↗」(noopener noreferrer)，超长引用可原地展开、极短回复不出假展开、恶意协议零输出', () => {
  const quoteRow = L.postRowHTML(YIHUI_QUOTE_POST, '推特');
  assert.match(
    quoteRow,
    /<a class="q-open q-origin" href="https:\/\/x\.com\/starkljm\/status\/2135568439171575966" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/,
    '列表态引用卡右上角必须输出独立可点的「原帖 ↗」'
  );
  assert.match(quoteRow, /class="quote is-ref-expandable" data-ref="quote" data-ref-expandable="1" aria-expanded="false"/);
  assert.match(quoteRow, /<button type="button" class="q-toggle" data-ref-toggle aria-expanded="false">展开<\/button>/);
  assert.ok(quoteRow.includes('有望日播放冲击十万'), '完整三段原文保留在 DOM 中供原地展开');

  const quoteDetail = L.postDetailHTML(YIHUI_QUOTE_POST);
  assert.match(
    quoteDetail,
    /<a class="q-open q-origin" href="https:\/\/x\.com\/starkljm\/status\/2135568439171575966" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/
  );
  assert.doesNotMatch(quoteDetail, /data-ref-toggle/, '详情态已完整展开，不额外输出列表折叠按钮');

  // 极短单行回复（25 字）：保留右上角「原帖 ↗」，不出假「展开」按钮
  const replyRow = L.postRowHTML(YIHUI_REPLY_POST, '推特');
  assert.match(
    replyRow,
    /<a class="q-open q-origin" href="https:\/\/x\.com\/lqdsggd\/status\/2135568560839889130" target="_blank" rel="noopener noreferrer" data-quote-link>原帖 ↗<\/a>/
  );
  assert.doesNotMatch(replyRow, /data-ref-expandable="1"/);
  assert.doesNotMatch(replyRow, /data-ref-toggle/);

  // 含外链的引用文本在列表态同样安全链接化，恶意 URL 绝不放行
  const linkQuote = L.refCardHTML({
    kind: 'quote',
    name: '测试作者',
    handle: 'tester',
    platform: 'x',
    text: '第一段\n\n第二段见 https://example.test/skillry\n\n第三段收尾',
    url: 'javascript:alert(1)',
    media: [],
  }, true);
  assert.match(linkQuote, /<a class="t-link" href="https:\/\/example\.test\/skillry" target="_blank" rel="noopener noreferrer nofollow">/);
  assert.doesNotMatch(linkQuote, /javascript:/i);
  assert.doesNotMatch(linkQuote, /data-quote-link/);

  // CSS 去掉 .quote:hover{border-color:var(--accent)} 假红框
  assert.doesNotMatch(css, /\.quote:hover\{border-color:var\(--accent\)\}/);
  assert.match(css, /\.brow \.quote\.is-ref-expanded \.t-body,\.brow\.is-inline-expanded \.quote \.t-body\{display:block;-webkit-line-clamp:unset;overflow:visible\}/);
});

test('P0-2：短帖原地展开将博主正文与脚部解耦，严守「博主正文 → 媒体 → 引用/回复 → 脚部/操作栏」顺序', () => {
  const inlineBody = L.postInlineBodyHTML(YIHUI_QUOTE_POST);
  assert.match(inlineBody, /data-inline-content/);
  assert.match(inlineBody, /bl-inline-body t-body/);
  assert.ok(inlineBody.includes('我靠！！！Skillry 制作爆款视频👍👍👍'));

  const inlineFootOnly = L.postInlineDetailHTML(YIHUI_QUOTE_POST, {includeBody: false});
  assert.match(inlineFootOnly, /data-inline-detail/);
  assert.doesNotMatch(inlineFootOnly, /data-inline-content/, 'includeBody=false 时不在 .quote 下方重复输出博主正文');
  assert.match(inlineFootOnly, /data-inline-collapse[^>]*>收起<\/button>/);
  assert.match(inlineFootOnly, /data-inline-reader[^>]*>在阅读器打开<\/button>/);
  assert.match(
    inlineFootOnly,
    /<a class="bl-inline-origin" href="https:\/\/x\.com\/yihui_indie\/status\/2135571617451565263" target="_blank" rel="noopener noreferrer">打开原帖 ↗<\/a>/
  );

  // app.js 将 postInlineBodyHTML 插入 .bl-content 之后，将 postInlineDetailHTML({includeBody: false}) 插入 .act-bar 之前
  assert.match(appJs, /blContent\.insertAdjacentHTML\('afterend', bodyHtml\)/);
  assert.match(appJs, /L\.postInlineDetailHTML\(it, \{comments: commentsHTML\(it\), includeBody: false\}\)/);
});

test('P0-3：消除 140–279 字区间 data-body-expand 与短帖原地展开双开关冲突，展开态开放划词复制且点空白不误收起', () => {
  const midText = '这是一条介于一百四十到二百七十九字之间的短帖合成正文，用来验证统一展开状态机，彻底消除双开关打架。'.repeat(4);
  const len = Array.from(midText).length;
  assert.ok(len > 140 && len < 280, `夹具长度应在 140-279 区间，实际 ${len}`);
  const midPost = {
    ...YIHUI_QUOTE_POST,
    id: 'x-mid:180',
    summary: midText,
    body: midText,
    blogger: {...YIHUI_QUOTE_POST.blogger, quote: null},
  };
  assert.equal(L.isShortBloggerPost(midPost), true);
  const midRow = L.postRowHTML(midPost, '推特');
  assert.doesNotMatch(midRow, /data-body-expand/, '140-279 字短帖不得再输出 data-body-expand');
  assert.match(midRow, /data-inline-expand[^>]*>展开全文<\/button>/, '140-279 字短帖统一走 data-inline-expand');

  // >= 280 字长帖不是短帖，保留 data-body-expand（点击卡片进阅读器，两者无重叠）
  const longText = midText.repeat(2);
  assert.ok(Array.from(longText).length >= 280);
  const longPost = {...midPost, id: 'x-long:360', summary: longText, body: longText};
  assert.equal(L.isShortBloggerPost(longPost), false);
  const longRow = L.postRowHTML(longPost, '推特');
  assert.match(longRow, /data-body-expand/);
  assert.doesNotMatch(longRow, /data-inline-expand/);

  // 展开态允许划词复制 + 阻止卡片空白误收起 + 放行右键菜单复制
  assert.match(css, /\.tweet\.brow\.is-inline-expanded[^{]*\{[^}]*user-select:text/);
  assert.match(appJs, /if \(card\.classList\.contains\('is-inline-expanded'\)\) return;/);
  assert.match(appJs, /!e\.target\.closest\('\.is-inline-expanded, \.quote\.is-ref-expanded'\)/);
});

test('P0-4：repost/like 还原纯静态只读计数，去假红心动画与假只读 toast，拉大底栏可交互按钮间距防 44px 热区重叠', () => {
  const row = L.postRowHTML(YIHUI_QUOTE_POST, '推特');
  assert.match(row, /<span class="n" data-metric="repost" data-metric-readonly="1" aria-label="转发 15">/);
  assert.match(row, /<span class="n" data-metric="like" data-metric-readonly="1" aria-label="点赞 126">/);
  assert.doesNotMatch(row, /data-metric="(?:repost|like)"[^>]*(?:role="button"|tabindex|aria-pressed)/);
  assert.match(row, /data-metric="reply" role="button" tabindex="0" data-open-comments/);

  // 无假红心样式/动画、无假只读点赞 toast
  assert.doesNotMatch(css, /@keyframes popLike/);
  assert.doesNotMatch(css, /\[data-metric="like"\]:hover/);
  assert.doesNotMatch(css, /\[data-metric="repost"\]:hover/);
  assert.doesNotMatch(appJs, /站内只读，打开原文即可在原平台点赞/);

  // 底栏可交互按钮间距 >= 10px，消除 44px 隐形热区重叠
  assert.match(css, /\.act-group-r\{gap:16px\}/);
  assert.match(css, /\.metrics\{[^}]*gap:12px/);
  assert.match(css, /\.act-bar \.metrics \.n:not\(\[data-open-comments\]\)\{[^}]*cursor:default/);
});
