'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const L = require('../web-v11/lib.js');
const handles = ['codingnow', '1q43', 'biaodianfu', 'sean-goedecke'];
const post = (handle = handles[0]) => ({
  id: 'blog-' + handle + ':1', kind: 'post', source_id: 'blog-' + handle,
  blogger: {platform: 'blog', handle, display_name: '合成作者'},
  title: '合成标题', summary: '合成摘要', chinese_release: true,
  url: 'https://example.org/%E4%BA%91?a=1&b=%2F#part'
});
const row = item => L.postRowHTML(item, '博客');
test('四博客公开卡保留作者、标题预览及独立原文入口，详情不加列表标识', () => {
  for (const handle of handles) {
    const item = post(handle), html = row(item);
    assert.match(html, /data-person=.*仅预览.*读原文/);
    assert.ok(html.includes('href="' + L.esc(item.url) + '" target="_blank" rel="noopener noreferrer">读原文</a>'));
    assert.ok(html.includes('href="' + L.esc(L.itemHash(item.id)) + '" data-bl-item'));
    assert.doesNotMatch(L.postDetailHTML(item), /仅预览|读原文/);
  }
});
test('仅认可严格公开标记，非公开卡不新增链接或暴露地址', () => {
  for (const chinese_release of [false, undefined, 'true', 1]) {
    const html = row({...post(), chinese_release, lang: 'en', title: 'Unverified'});
    assert.match(html, /仅预览/);
    assert.doesNotMatch(html, /读原文|example\.org/);
  }
});
test('缺失、相对、危险协议或无效地址均不借用其他字段', () => {
  for (const url of [null, undefined, 1, '', '/path', '//host', 'javascript:alert(1)', 'https://', 'https://[', 'https://x:65536/a', 'https://x:0/a', 'https://x/a\\b', 'https://x/a\x01', 'https://user:pass@x/a']) {
    const html = row({...post(), url, home: 'https://fallback.example/', original_url: 'https://fallback.example/a'});
    assert.match(html, /仅预览/);
    assert.doesNotMatch(html, /读原文|fallback\.example/);
  }
});
test('HTTP 原样转义，缺摘要不补正文，译标保留', () => {
  const html = row({...post(), url: 'http://example.org/"a"', summary: '', translated: true});
  assert.match(html, /http:\/\/example.org\/&quot;a&quot;/);
  assert.match(html, /mt-badge/);
  assert.doesNotMatch(html, /b-sum/);
});
test('旧博客、同名异平台与非帖子无新增标识', () => {
  for (const item of [post('prusa-blog'), post('nasa-apod'), post('codingnow2'),
    {...post(), kind: 'news'}, {...post(), blogger: {...post().blogger, platform: 'x'}}])
    assert.doesNotMatch(row(item), /仅预览|读原文/);
});
