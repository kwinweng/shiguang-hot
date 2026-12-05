// Executed by tests.rebang_b2_preview with synthetic local site URLs only.
const {strict: assert} = await import('node:assert');
const task = await taskSpace('呼吸卡片 B2 · 合成验收');
console.log('TaskSpace:', task.spaceId);
const page = task.page('p1');
const failures = [];
const row = id => `#blRows [data-id="${id}"]`;
const detail = '#articleView.on #articleBody';
const visible = selector => page.waitForSelector(selector, {state: 'visible', timeout: 5000});
const size = (width, height) => page.cdp('Emulation.setDeviceMetricsOverride', {
  width, height, deviceScaleFactor: 1, mobile: true,
});
const insets = values => page.cdp('Emulation.setSafeAreaInsetsOverride', {insets: values});
const shot = name => page.screenshot({path: `${config.evidence}/${name}.png`});
async function click(sel) {
  await visible(sel);
  // Use DOM activation: the host pointer and CDP-emulated phone have different coordinates.
  await page.evaluate(s => document.querySelector(s).click(), sel);
}
const attr = (sel, attr) => page.evaluate(([s, a]) => document.querySelector(s)?.getAttribute(a), [sel, attr]);
const text = sel => page.evaluate(s => document.querySelector(s)?.textContent.trim(), sel);
const markup = sel => page.evaluate(s => document.querySelector(s)?.outerHTML, sel);
async function open(id) {
  await click(`${row(id)} [data-bl-item]`);
  await visible(`${detail} [data-id="${id}"]`);
}
async function back() {
  await click('#btnBack');
  await page.waitForSelector('#articleView.on', {state: 'detached', timeout: 5000});
}
async function load(version) {
  await page.goto(`${config.url}/${version}/index.html`);
  await visible('#app:not([aria-busy])');
  await click('.tabbar [data-view=blogger]');
  await visible(row('weibo:1'));
}
async function check(name, fn) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures.push(`${name}: ${err.message}`); console.error(`FAIL ${name}: ${err.message}`); }
}
await size(440, 956);
await page.cdp('Emulation.setEmulatedMedia', {features: [
  {name: 'prefers-reduced-motion', value: 'reduce'}, {name: 'prefers-color-scheme', value: 'light'},
]});

async function protectedBehavior() {
  await page.evaluate(() => { window.open = url => { window.__opened = url; }; });
  const result = {};
  for (const id of ['weibo:1', 'x:5', 'x:6']) {
    const li = row(id);
    const item = result[id] = {
      href: await attr(`${li} [data-bl-item]`, 'href'),
      quote: await markup(`${li} .quote`), metrics: await markup(`${li} .metrics`),
    };
    await click(`${li} [data-bl-menu]`);
    item.menu = await text('#cardMenu [data-menu=open]');
    await click('#cardMenu [data-menu=open]');
    item.menuOpened = await page.evaluate(() => window.__opened);
    await open(id);
    item.detail = await markup(`${detail} article.tweet`);
    item.src = await attr(`${detail} .d-src`, 'href');
    item.commentCount = await text('#dCmtN');
    await click('#btnArtMore');
    item.detailsMenu = await text('#actSheet [data-act=open]');
    await click('#actSheet [data-act=open]');
    item.detailsMenuOpened = await page.evaluate(() => window.__opened);
    if (id === 'x:5') {
      await click(`${detail} [data-orig]`);
      assert.equal(await attr(`${detail} [data-orig]`, 'aria-expanded'), 'true');
      item.originalBody = await text(`${detail} .orig.on`);
      await click('#dCmt');
      item.commentsSheet = await markup('#actSheet .comments');
      await click('#actSheet');
      await click(`${detail} .media-grid .cell`);
      await visible('#zoomView.on video[controls]');
      // Main waits for an explicit Play. Muting the synthetic clip avoids Chromium's autoplay policy.
      await page.evaluate(async () => {
        const v = document.querySelector('#zoomStage video');
        v.muted = true;
        await v.play();
      });
      await page.waitForFunction(() => document.querySelector('#zoomStage video')?.currentTime > 0, undefined, {timeout: 5000});
      item.playable = [await attr('#zoomStage video', 'src'), await text('#zoomCount')];
      await click('#zoomClose');
    }
    await back();
  }
  result.profiles = [];
  for (const id of ['weibo:1', 'weibo:7']) {
    // First prove both authors are in the same platform, then test each in isolation.
    await visible(row('weibo:1'));
    await visible(row('weibo:7'));
    await click(`${row(id)} .bl-name`);
    await visible('#blProfile:not([hidden])');
    await visible(row(id));
    const rows = await page.evaluate(() => Array.from(document.querySelectorAll('#blRows [data-id]'), el => el.dataset.id));
    assert.deepEqual(rows, [id]);
    result.profiles.push([await text('#blProfile'), await attr('#platChips .on', 'data-plat'), rows]);
    await click('#blProfile [data-bl-back]');
  }
  await click(`${row('x:3')} .media-grid .cell`);
  await visible('#zoomView.on #zoomStage img');
  result.cover = [await attr('#zoomStage img', 'src'), await markup('#zoomStage video'), await text('#zoomCount')];
  await click('#zoomClose');
  assert.match(result['x:5'].detail, /已保存的热评译文/);
  assert.match(result['x:5'].detail, /浏览 64/);
  assert.equal(result['x:5'].originalBody, '合成样例正文。');
  assert.equal(result['weibo:1'].menuOpened, 'https://example.invalid/post/1');
  return result;
}

await check('00-main-parity', async () => {
  await load('main');
  const baseline = await protectedBehavior();
  await load('current');
  assert.deepEqual(await protectedBehavior(), baseline);
  await open('x:5');
  await shot('06-repost-video-parity');
  await back();
});
await check('00-landscape-protected-backdrop', async () => {
  await size(956, 440);
  await insets({left: 64, right: 52, top: 0, bottom: 21});
  async function dismissProtected(version) {
    // Keep the existing blogger tab active while rotating from portrait.
    await size(440, 956);
    await load(version);
    await size(956, 440);
    const layouts = [];
    for (const id of ['weibo:1', 'x:3', 'x:5', 'x:6']) {
      await open(id);
      const bounds = await page.evaluate(() => {
        const {left, right, height} = document.querySelector('#articleView').getBoundingClientRect();
        return {left, right, height};
      });
      assert.ok(bounds.left > 0 && bounds.right < 956, `${id} must keep a clickable outside area`);
      const hit = await page.evaluate(x => {
        const target = document.elementFromPoint(x, 220);
        if (!target?.classList.contains('article-backdrop')) return target?.className;
        target.click();
        return 'article-backdrop';
      }, bounds.left - 1);
      assert.equal(hit, 'article-backdrop', `${id} backdrop no longer handles outside taps`);
      await page.waitForSelector('#articleView.on', {state: 'detached', timeout: 5000});
      layouts.push(bounds);
    }
    return layouts;
  }
  try {
    const baseline = await dismissProtected('main');
    assert.deepEqual(await dismissProtected('current'), baseline);
  } finally {
    await insets({left: 0, right: 0, top: 0, bottom: 0});
    await size(440, 956);
  }
});
await load('current');
await check('01-breathing-layout', async () => {
  await visible(`${row('x:2')}.breathing-card`);
  await page.evaluate(s => document.querySelector(s).scrollIntoView({block: 'nearest'}), row('x:2'));
  await shot('01-breathing-list');
  await open('x:2');
  await visible(`${detail} .breathing-detail`);
  await shot('01-breathing-detail');
  await back();
});
await check('02-expand-title', async () => {
  const title = `${row('x:2')} .b-title`;
  const toggle = `${row('x:2')} [data-title-expand]`;
  const clipped = () => page.evaluate(s => document.querySelector(s).scrollHeight > document.querySelector(s).clientHeight, title);
  assert.equal(await clipped(), true);
  await click(toggle);
  assert.equal(await attr(toggle, 'aria-expanded'), 'true');
  assert.equal(await text(title), config.title);
  assert.equal(await clipped(), false);
  assert.equal(await markup('#articleView.on'), null);
  await shot('02-expanded-title');
  await click(toggle);
  assert.equal(await clipped(), true);
});
await check('03-landscape-safe-area', async () => {
  await size(956, 440);
  await insets({left: 64, right: 52, top: 0, bottom: 21});
  let viewport = [956, 440, 64, 52];
  const safe = async (...selectors) => {
    const boxes = await page.evaluate(list => {
      const top = document.querySelector('#app');
      const style = getComputedStyle(top);
      const inset = (prop) => parseFloat(style.getPropertyValue(prop));
      return {width: innerWidth, height: innerHeight, left: inset('--safe-left'), right: inset('--safe-right'),
        boxes: list.map(s => document.querySelector(s)?.getBoundingClientRect().toJSON())};
    }, selectors);
    assert.deepEqual([boxes.width, boxes.height, boxes.left, boxes.right], viewport);
    for (const [i, b] of boxes.boxes.entries()) {
      assert.ok(b && b.width > 0 && b.left >= boxes.left && b.right <= boxes.width - boxes.right,
        `${selectors[i]} crosses safe area: ${JSON.stringify(b)}`);
    }
  };
  try {
    await page.evaluate(sel => {
      const list = document.querySelector('#view-blogger .sub');
      const chipBottom = document.querySelector('#platChips').getBoundingClientRect().bottom;
      list.scrollTop += document.querySelector(sel).getBoundingClientRect().top - chipBottom - 12;
    }, row('x:2'));
    await shot('03-landscape-list');
    await safe('#chBtn', '#btnSearch', '#platChips .bl-chip:first-child', '#platChips .bl-chip:last-child');
    await click('#chBtn');
    await visible('#drop.on [data-drop-plat="all"]');
    await shot('03-landscape-filter');
    await safe('#drop.on', '#drop.on [data-drop-plat="all"]', '#drop.on [data-drop-plat="youtube"]');
    await click('#drop.on [data-drop-plat="weibo"]');
    await visible(row('weibo:7'));
    assert.equal(await attr('#platChips .on', 'data-plat'), 'weibo');
    await click('#platChips [data-plat="all"]');
    await open('x:2');
    await shot('03-landscape-detail');
    await safe('#btnBack', '#btnArtMore', `${detail} article.tweet`, '#artNav button:first-child', '#artNav button:last-child', '#dBar');
    assert.ok(await page.evaluate(() => document.querySelector('#dBar').getBoundingClientRect().bottom <= 419));
    await back();

    // Reverse the larger inset on a phone narrow enough to use the original full-screen detail.
    viewport = [740, 390, 52, 64];
    await size(740, 390);
    await insets({left: 52, right: 64, top: 0, bottom: 21});
    await safe('#chBtn', '#btnSearch', '#platChips .bl-chip:first-child', '#platChips .bl-chip:last-child');
    await click('#chBtn');
    await visible('#drop.on [data-drop-plat="all"]');
    await safe('#drop.on', '#drop.on [data-drop-plat="all"]', '#drop.on [data-drop-plat="youtube"]');
    await click('#drop.on [data-drop-plat="all"]');
    await open('weibo:1');
    await safe('#btnBack', '#btnArtMore', `${detail} article.tweet`, '#artNav button:first-child', '#artNav button:last-child', '#dBar');
    await back();
  } finally {
    await insets({left: 0, right: 0, top: 0, bottom: 0});
    await size(440, 956);
    if (await markup('#articleView.on')) await back();
  }
});
await check('04-chinese-labels', async () => {
  await shot('04-chinese-labels');
  const labels = await page.evaluate(() => Array.from(document.querySelectorAll('#platChips .bl-chip, #blRows .bl-platform'), n => n.textContent));
  assert.ok(labels.includes('推特') && labels.includes('油管'));
  assert.ok(labels.every(l => !/[a-z]/i.test(l)), JSON.stringify(labels));
});
await check('05-no-date', async () => {
  const target = row('x:4');
  await visible(target);
  await page.evaluate(s => document.querySelector(s).scrollIntoView({block: 'center'}), target);
  await shot('05-no-date');
  assert.equal(await markup(`${target} time`), null);
  await open('x:4');
  assert.equal(await text(`${detail} .tweet .hd .meta`), '@fixture');
  await back();
});
await check('07-landscape-clickable-bounds', async () => {
  await size(740, 390);
  await insets({left: 52, right: 64, top: 0, bottom: 21});
  // A-350 keeps the media viewer unchanged; its own controls are a separate B3 task.
  // The backdrop is deliberately not a button: its empty area dismisses the overlay.
  async function scan(scope, witness) {
    const result = await page.evaluate(([scope, witness]) => {
      const root = document.querySelector(scope);
      const safe = getComputedStyle(document.querySelector('#app'));
      const left = parseFloat(safe.getPropertyValue('--safe-left'));
      const right = parseFloat(safe.getPropertyValue('--safe-right'));
      const controls = [...root.querySelectorAll('button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [role="button"], [data-zoom], .media-grid .cell')]
        .filter(el => el.checkVisibility({visibilityProperty: true}));
      const outside = controls.flatMap(el => {
        const {left: x, right: end, width} = el.getBoundingClientRect();
        if (!width || (x >= left && end <= innerWidth - right)) return [];
        return [{control: el.getAttribute('aria-label') || el.textContent.trim() || el.className, left: x, right: end}];
      });
      return {geometry: [innerWidth, innerHeight, left, right], hasWitness: controls.some(el => el.matches(witness)), outside};
    }, [scope, witness]);
    assert.deepEqual(result.geometry, [740, 390, 52, 64]);
    assert.ok(result.hasWitness, `No visible ${witness} within ${scope}`);
    assert.deepEqual(result.outside, [], `${scope} has controls across the safe area: ${JSON.stringify(result.outside)}`);
  }
  try {
    await scan('#navShell', '#btnSearch');
    await scan('#platChips', '[data-plat="all"]');
    for (const id of ['x:2', 'x:5']) {
      await open(id);
      await scan('#articleView.on', '#btnArtMore');
      await click('#btnArtMore');
      await visible('#actSheet.on [data-act="open"]');
      if (id === 'x:5') await shot('07-landscape-more');
      await scan('#actSheet.on', '[data-act="open"]');
      await click('#actSheet.on [data-act="x"]');
      await back();
    }
  } finally {
    if (await markup('#actSheet.on')) await click('#actSheet.on [data-act="x"]');
    await insets({left: 0, right: 0, top: 0, bottom: 0});
    await size(440, 956);
    if (await markup('#articleView.on')) await back();
  }
});
if (failures.length) throw new Error(failures.join('\n'));
