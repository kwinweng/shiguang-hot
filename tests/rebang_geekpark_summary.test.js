const assert = require('node:assert/strict');
const test = require('node:test');
const L = require('../web-v11/lib.js');

test('GeekPark legacy snapshots cannot display old full text, blocks or images', () => {
  const item = {kind: 'news', source_id: 'geekpark', lang: 'zh', title: '合成新闻',
    summary: '这里是摘要。', url: 'https://www.geekpark.net/news/123', author: '旧作者',
    body: '旧正文', blocks: [{type: 'p', text: '旧正文'}], image: {url: 'https://example.org/image.jpg'},
    geekpark_fulltext: {access_clear: true}, translated: true, translation: {body: '旧译文'}};
  const safe = L.geekparkForDisplay(item);
  assert.equal(safe.summary_only, true);
  assert.equal(safe.url, item.url);
  assert.equal(safe.image, null);
  assert.equal(safe.author, '');
  assert.equal(L.display(item).body, '');
  assert.equal(L.articleBlocks(item, L.display(item)), null);
  assert.equal(L.geekparkForDisplay({...item, url: 'https://geekpark.example.org/news/123'}).url, '');
  assert.equal(L.geekparkForDisplay({...item, source_id: 'bbc-world'}).body, '旧正文');
});
