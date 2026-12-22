'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const RoundGuide = require(path.join(ROOT, 'web-v11/features/round_guide.js'));
const CrossMentions = require(path.join(ROOT, 'web-v11/features/cross_mentions.js'));
const F6 = JSON.parse(
  fs.readFileSync(path.join(ROOT, 'tests/fixtures/rebang/v4_synthetic/f6_round_and_literal_mentions.json'), 'utf8'),
);

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    keys: () => [...map.keys()],
  };
}

test('v4 L3: 前端 round_guide.js 与 cross_mentions.js 严禁使用正则 lookbehind（Safari 15 兼容）', () => {
  for (const rel of ['web-v11/features/round_guide.js', 'web-v11/features/cross_mentions.js']) {
    const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
    assert.doesNotMatch(src, /\(\?<[=!]/, `${rel} 不得包含正则 lookbehind`);
  }
});

test('v4 L3: F6 字面实体提取（K3.2 / openai/codex-cli 真命中 vs SpaceX / AI / 宽词 / K3.20 拦截）', () => {
  const byId = new Map(F6.envelope.items.map((it) => [it.id, it]));
  const textOf = (it) => [it.title, it.summary, it.body, it.translation?.title, it.translation?.summary, it.translation?.body]
    .filter(Boolean)
    .join('\n');
  const keysOf = (id) => new Set(CrossMentions.extractLiteralTokens(textOf(byId.get(id))).map((t) => t.key));

  for (const pair of F6.literal_mention_cases.positive_pairs) {
    const left = keysOf(pair.left_id);
    const right = keysOf(pair.right_id);
    const expectedKey = `${pair.token_kind}:${pair.token.toLowerCase()}`;
    assert.ok(left.has(expectedKey), `${pair.left_id} 应命中 ${expectedKey}`);
    assert.ok(right.has(expectedKey), `${pair.right_id} 应命中 ${expectedKey}`);
  }

  for (const pair of F6.literal_mention_cases.negative_pairs) {
    const left = keysOf(pair.left_id);
    const right = keysOf(pair.right_id);
    const shared = [...left].filter((k) => right.has(k));
    assert.deepEqual(shared, [], `${pair.left_id} 与 ${pair.right_id} 不得误关联（${pair.reason}）`);
  }

  // 额外宽词与边界红队样本
  const broadNoise = 'SpaceX 与 OpenAI、Apple、Google、AI、LLM、GPU、Agent、芯片、苹果 在 2026 年持续演进，v1.0 与 http/1.1 以及 ui/ux 不应误报。';
  assert.deepEqual(CrossMentions.extractLiteralTokens(broadNoise), []);
  assert.deepEqual(
    CrossMentions.extractLiteralTokens('测试 vK3.2x 与 K3.20 不得误击目标型号').map((t) => t.token),
    ['K3.20'],
  );
  assert.deepEqual(
    CrossMentions.extractLiteralTokens('评测 Claude 4.5 与 Qwen3-32B 以及 https://github.com/openai/codex-cli').map((t) => t.token),
    ['openai/codex-cli', 'Claude 4.5', 'Qwen3-32B'],
  );
});

test('v4 L3: cross_mentions 渲染默认收起、仅标「同样提到」且绝不宣称共识或印证', () => {
  const html = CrossMentions.renderSectionHTML({
    tokens: ['K3.2'],
    items: [
      {
        id: 'x-karpathy:f6-k32-review',
        kind: 'post',
        title: '实测了刚发布的 K3.2',
        source: 'Andrej Karpathy',
        platform: 'x',
        published_at: '2026-12-22T09:45:00+08:00',
        tokens: ['K3.2'],
      },
    ],
  });
  assert.match(html, /另一侧同样提到（1）/);
  assert.match(html, /aria-expanded="false"/);
  assert.match(html, /data-cm-panel hidden/);
  assert.match(html, /同样提到 · K3\.2/);
  assert.doesNotMatch(html, /共识|印证|证实/);
});

test('v4 L3: round_guide 本轮已读独立隔离、同版不跳序、已读仅淡化、全部看完显「本轮已看完」', () => {
  const store = makeMemoryStorage();
  const roundDoc = {
    schema: 'rebang.round/1',
    publication_id: 'pub-1',
    blogger_revision: 'rev-1',
    built_at: '2026-12-22T10:00:00+08:00',
    done_label: '本轮已看完',
    items: [
      { id: 'n1', kind: 'news', slot: 'channel', title: '频道一', source: 'Kimi Blog', channel: 'tools', channel_name: '工具' },
      { id: 'n2', kind: 'news', slot: 'channel', title: '频道二', source: '华尔街见闻', channel: 'finance', channel_name: '财经' },
      { id: 'p1', kind: 'post', slot: 'blogger', title: '博主一', source: 'Karpathy', platform: 'x' },
    ],
  };

  assert.equal(RoundGuide.isValidRound(roundDoc, { publication_id: 'pub-1', blogger_revision: 'rev-1' }), true);
  assert.equal(RoundGuide.isValidRound(roundDoc, { publication_id: 'pub-2', blogger_revision: 'rev-1' }), false);

  let rSet = RoundGuide.markRoundItemRead(roundDoc, 'n1', store);
  // 绝不写入主长流已读键
  assert.equal(store.getItem('sg_read_ids_v1'), null);
  assert.deepEqual(store.keys(), [RoundGuide.STORAGE_KEY]);

  // 顺序严格不变，仅首条淡化
  const html1 = RoundGuide.desktopListHTML(roundDoc, rSet);
  const order1 = [...html1.matchAll(/data-round-id="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(order1, ['n1', 'n2', 'p1']);
  assert.match(html1, /round-row is-round-read"[^>]*data-guide-id="n1"/);
  assert.doesNotMatch(html1, /本轮已看完/);

  // 全部看完后显示「本轮已看完」与直达全部频道/博主入口，且顺序仍稳定
  RoundGuide.markRoundItemRead(roundDoc, 'n2', store);
  rSet = RoundGuide.markRoundItemRead(roundDoc, 'p1', store);
  const htmlDone = RoundGuide.desktopListHTML(roundDoc, rSet);
  const mobileDone = RoundGuide.mobileBlockHTML(roundDoc, rSet);
  for (const out of [htmlDone, mobileDone]) {
    assert.match(out, /本轮已看完/);
    assert.match(out, /data-round-go="channels"/);
    assert.match(out, /data-round-go="blogger"/);
    assert.deepEqual([...out.matchAll(/data-round-id="([^"]+)"/g)].map((m) => m[1]), ['n1', 'n2', 'p1']);
  }
});
