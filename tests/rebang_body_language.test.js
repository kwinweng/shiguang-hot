const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');
const cases = require('./fixtures/rebang/body-language-cases.json');

// The backend owns release eligibility; only its publishable fixtures reach normal detail rendering.
for (const c of cases.filter(c => c.release)) {
  test(`published detail: ${c.name}`, () => {
    const item = {kind: 'news', source_id: 'bbc-world', lang: 'zh', web_body_ready: true, title: '合成标题', summary: '合成摘要。', body: c.body, blocks: c.blocks || []};
    const display = L.display(item, {currentPublication: true});
    assert.equal(Boolean(display.bodyPending), false);
    assert.equal(Boolean(display.body.trim() || L.articleBlocks(item, display)?.some(b => b.type !== 'hr')), c.has_body);
    if (c.body.trim()) assert.equal(display.body, c.body);
  });
}

for (const [body, expected] of [['独立正文。', ['原块。', '独立正文。']], ['原块。', ['原块。']]]) {
  test(`current detail renders independent text exactly once: ${body}`, () => {
    const item = {kind: 'news', source_id: 'bbc-world', lang: 'zh', web_body_ready: true, title: '合成标题', body,
      blocks: [{type: 'p', text: '原块。'}]};
    const display = L.display(item, {currentPublication: true});
    assert.deepEqual(L.articleBlocks(item, display).map(b => b.text), expected);
  });
}
