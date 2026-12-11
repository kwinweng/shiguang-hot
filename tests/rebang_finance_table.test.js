const test = require('node:test');
const assert = require('node:assert/strict');
const {blocksHTML} = require('../web-v11/lib.js');

function detail(table, financeTables = true) {
  return blocksHTML([{type: 'p', text: '前文'}, {type: 'pre', text: '原有全文回退', table},
    {type: 'p', text: '后文'}], false, financeTables);
}

const table = {
  caption: '表题',
  columns: ['项目', '金额（新台币）', '说明'],
  rows: [[{text: '现金', header: true}, {text: '1,200 元 < 2,000 元', header: false},
    {text: '', header: false}]],
  note: '注：含税。',
};

test('finance detail binds source headers and keeps every cell and the article order', () => {
  const html = detail(table);
  assert.match(html, /前文.*<caption>表题<\/caption>.*注：含税。.*后文/s);
  assert.match(html, /<th id="([^"]+)" scope="col">金额（新台币）<\/th>.*<th id="([^"]+)" scope="row" headers="[^"]+">现金<\/th>.*<td headers="\1 \2">1,200 元 &lt; 2,000 元<\/td>/s);
  assert.match(html, /<td headers="[^"]+"><\/td>/);
  assert.match(html, /role="region"[^>]*tabindex="0"/);
});

test('malformed or ineligible data renders the original fallback in place', () => {
  for (const html of [
    detail({...table, rows: [[]]}),
    detail(table, false),
  ]) {
    assert.doesNotMatch(html, /<table/);
    assert.match(html, /前文.*原有全文回退.*后文/s);
  }
});
