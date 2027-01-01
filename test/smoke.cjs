// Smoke-test a built Topo map in headless Chromium: console errors, frame rate, screenshots.
// usage: node test/smoke.cjs maps/<name>/dist/index.html out/ [--d3 path/to/d3.min.js]
//   --d3 serves a local copy of d3 in place of the CDN (for machines without internet access).
//   TOPO_FPS_FLOOR (default 30) is the lowest desktop frame rate that passes; 0 logs the rate only, as
//   continuous integration does, since a headless run with no screen is throttled.
// needs: npm i -D playwright  (or a global Playwright install with NODE_PATH set), and Playwright's
//   Chromium, or else Chrome or Edge installed on the machine
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const args = process.argv.slice(2);
const FPS_FLOOR = (v => (Number.isFinite(v) ? v : 30))(Number(process.env.TOPO_FPS_FLOOR ?? 30));
const page_ = args[0], out = args[1] || 'topo-smoke';
const d3i = args.indexOf('--d3');
const D3 = d3i > -1 ? fs.readFileSync(args[d3i + 1]) : null;
if (!page_) { console.error('usage: node test/smoke.cjs PAGE.html OUTDIR [--d3 d3.min.js]'); process.exit(2); }
if (!fs.existsSync(page_)) { console.error(`smoke: no page at ${path.resolve(page_)}`); process.exit(2); }
fs.mkdirSync(out, { recursive: true });

const LAUNCH_SKIP_CODE = 77;
// how long to wait for the browser to load, paint or answer before giving up. A busy computer, or a job in
// the background, can need more than Playwright's 30 seconds; a fast one never waits this long.
const LIMIT = 120000;

(async () => {
  // Playwright's own Chromium first; when it is missing (never installed, or a cache cleanup removed it),
  // the Chrome or Edge installed on the machine, so the check still runs without a download
  let browser;
  const errors = [];
  for (const channel of [undefined, 'chrome', 'msedge']) {
    try {
      browser = await chromium.launch(channel ? { channel } : {});
      if (channel) console.log(`smoke: Playwright's Chromium is missing; using the installed ${channel === 'chrome' ? 'Chrome' : 'Edge'}`);
      break;
    } catch (e) {
      const line = String((e && e.message) || e || '').split(/\r?\n/).find(l => l.trim()) || 'unknown error';
      errors.push(`${channel || "Playwright's Chromium"}: ${line}`);
    }
  }
  if (!browser) {
    const cmd = `node test/smoke.cjs ${page_} ${out}${d3i > -1 ? ` --d3 ${args[d3i + 1]}` : ''}`;
    console.error(`smoke: could not start headless Chromium, nor an installed Chrome or Edge (${errors.join('; ')}); run outside the sandbox: ${cmd}`);
    process.exit(LAUNCH_SKIP_CODE);
  }
  const newContext = async options => {
    const ctx = await browser.newContext(options);
    ctx.setDefaultTimeout(LIMIT);
    return ctx;
  };
  let failed = false;
  const views = [
    ['desktop-light', { width: 1440, height: 860 }, 'light'],
    ['desktop-dark', { width: 1440, height: 860 }, 'dark'],
    ['phone', { width: 390, height: 780 }, 'light'],
  ];
  for (const [name, viewport, scheme] of views) {
    // the phone view emulates a real device, so the page's viewport tag is honoured as on a phone
    const phone = name === 'phone' ? { deviceScaleFactor: 2, isMobile: true, hasTouch: true } : { deviceScaleFactor: 1 };
    const ctx = await newContext({ viewport, colorScheme: scheme, ...phone });
    const page = await ctx.newPage();
    const problems = [];
    page.on('console', m => { if (['error', 'warning'].includes(m.type())) problems.push(m.text()); });
    page.on('pageerror', e => problems.push('page error: ' + e.message));
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    // wait for the first painted frame: on a cold browser the first load can take longer than the pause below
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    await page.evaluate(() => document.fonts && document.fonts.ready);
    await page.waitForTimeout(400);
    const shot = async f => page.screenshot({ path: path.join(out, `${name}-${f}.png`) });
    await shot('overview');
    const desktop = name !== 'phone';
    if (desktop) await page.screenshot({ path: path.join(out, `${name}-bar.png`), clip: { x: 0, y: 0, width: viewport.width, height: 56 } });
    // the stat strip says what the page data says (counted here independently), and only for what it shows
    const stats = await page.evaluate(() => {
      const { NODES, EDGES } = window.__topo, got = window.__topo.stats();
      const want = { apps: NODES.filter(n => !n.p && n.kind === 'app').length, boxes: NODES.length, conn: EDGES.filter(e => !e.idea).length,
        unfinished: NODES.filter(n => ['partial', 'stub', 'planned'].includes(n.status)).length,
        docs: NODES.filter(n => n.source === 'docs').length, ext: NODES.filter(n => n.kind === 'external').length };
      const shown = [...document.querySelectorAll('#stats [data-stat]')].map(b => [b.dataset.stat, Number(b.querySelector('b').textContent.replace(/,/g, ''))]);
      const bad = Object.keys(want).filter(k => got[k] !== want[k]).concat(shown.filter(([k, v]) => v !== want[k]).map(([k]) => k + ' (shown)'));
      return { bad, particles: window.__topo.particles() };
    });
    if (stats.bad.length) problems.push('stat strip disagrees with the page data: ' + stats.bad.join(', '));
    if (stats.particles > 24 * 8) problems.push(`${stats.particles} particles: more than the cap of 24 lines x 8`);
    // biggest app, then its biggest subsystem, then a deep card with code
    const ids = await page.evaluate(() => {
      const N = window.__topo.NODES;
      const app = N.filter(n => !n.p).sort((a, b) => b.desc - a.desc)[0];
      const sub = app.kids.slice().sort((a, b) => b.desc - a.desc)[0];
      const leaf = N.find(n => !n.kids.length && n.code) || N.find(n => !n.kids.length && n.depth >= 3);
      // a mid-zoom card: inside a box whose parts carry badges, chips and their connections in and out
      const conn = n => n.cIn + n.cOut;
      const card = N.filter(n => n.depth === 2 && n.kids.length >= 4).sort((a, b) => conn(b) - conn(a))[0];
      const busy = N.filter(n => n.depth >= 2 && n.p).sort((a, b) => conn(b) - conn(a))[0];
      return { app: app.id, sub: sub && sub.id, card: card && card.id, leaf: leaf && leaf.id, busy: busy && busy.id, flow: window.__topo.FLOWS[0] && window.__topo.FLOWS[0].id };
    });
    for (const [label, id] of [['app', ids.app], ['subsystem', ids.sub], ['card', ids.card], ['code', ids.leaf]]) {
      if (!id) continue;
      await page.evaluate(i => window.__topo.zoomTo(i), id);
      await page.waitForTimeout(400);
      await shot(label);
    }
    // a focused box: its lines lit, with particles where motion is allowed
    if (ids.busy) {
      await page.evaluate(i => { window.__topo.zoomTo(window.__topo.byId.get(i).p.id); window.__topo.select(i); }, ids.busy);
      await page.waitForTimeout(600);
      await shot('focus');
      const n = await page.evaluate(() => window.__topo.particles());
      if (n > 24 * 8) problems.push(`${n} particles on a focused box: more than the cap`);
      await page.evaluate(() => window.__topo.select(null));
    }
    if (ids.flow) { await page.evaluate(f => window.__topo.startFlow(f), ids.flow); await page.waitForTimeout(1200); await shot('flow'); }
    // the Features view, where the map has a feature tree: every feature drawn, no sideways scroll,
    // Escape closes it, and a feature lights up its boxes on the map
    if (await page.evaluate(() => !document.querySelector('#btn-features').hidden)) {
      if (ids.flow) await page.keyboard.press('Escape');
      await page.click('#btn-features');
      await page.waitForTimeout(400);
      await shot('features');
      const fv = await page.evaluate(() => {
        const data = JSON.parse(document.getElementById('topo-data').textContent), f = document.getElementById('fview');
        return { want: data.features.length - data.features.filter(x => !x.parent && data.features.some(k => k.parent === x.id)).length,
          got: document.querySelectorAll('.fv-leaf[data-feat]').length, overflow: f.scrollWidth > f.clientWidth + 1,
          lines: document.querySelectorAll('#fv-lines path').length, areas: document.querySelectorAll('.fv-area').length };
      });
      if (fv.got !== fv.want) problems.push(`the Features view draws ${fv.got} features of ${fv.want}`);
      if (fv.overflow) problems.push('the Features view scrolls sideways');
      if (desktop && fv.lines < fv.areas) problems.push(`the Features view draws ${fv.lines} lines for ${fv.areas} areas`);
      await page.keyboard.press('Escape');
      if (!(await page.evaluate(() => document.getElementById('fview').hidden))) problems.push('Escape leaves the Features view open');
      await page.click('#btn-features');
      await page.click('.fv-leaf[data-feat]');
      await page.waitForTimeout(800);
      const lit = await page.evaluate(() => !document.getElementById('capbar').hidden && /Feature/.test(document.getElementById('capbar').textContent));
      if (!lit) problems.push('a feature does not light up its boxes on the map');
      await shot('feature-on-map');
      await page.keyboard.press('Escape');
    }
    const fps = await page.evaluate(async () => {
      const t0 = performance.now(); let frames = 0;
      await new Promise(res => { const tick = () => { frames++; window.dispatchEvent(new Event('resize')); performance.now() - t0 < 1000 ? requestAnimationFrame(tick) : res(); }; requestAnimationFrame(tick); });
      return frames;
    });
    // the view switch, where the map has sibling views: every link there, exactly one marked current
    const views = await page.evaluate(() => { const a = [...document.querySelectorAll('#views a')]; return { n: a.length, current: a.filter(x => x.getAttribute('aria-current') === 'page').length, hidden: document.querySelector('#views').hidden, overflow: document.querySelector('.bar').scrollWidth > document.querySelector('.bar').clientWidth }; });
    if (!views.hidden && (views.n < 2 || views.current !== 1)) problems.push(`view switch: ${views.n} links, ${views.current} current`);
    if (views.overflow) problems.push('the header overflows its width');
    if (desktop && FPS_FLOOR && fps < FPS_FLOOR) problems.push(`${fps} frames/s while re-rendering, under the floor of ${FPS_FLOOR}`);
    console.log(`${name}: ${problems.length ? problems.length + ' problem(s): ' + problems.join(' | ') : 'no console errors'}; ~${fps} frames/s while re-rendering${FPS_FLOOR ? '' : ' (no floor)'}${views.hidden ? '' : `; view switch with ${views.n} views`}`);
    if (problems.length) failed = true;
    await ctx.close();
  }
  // P1: the Boundaries rail, a replay with its log, a command, the location line and a PNG of the view
  {
    const ctx = await newContext({ viewport: { width: 1440, height: 860 } });
    const page = await ctx.newPage();
    const problems = [];
    page.on('pageerror', e => problems.push('page error: ' + e.message));
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    await page.evaluate(() => document.fonts && document.fonts.ready);
    await page.click('#btn-bounds'); await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(out, 'boundaries.png') });
    const dock = await page.evaluate(() => document.querySelector('#dock-body').innerText);
    // only the map's own facts: no repository addresses, no rules
    if (!/Scope/.test(dock) || !/Evidence/.test(dock)) problems.push('the Boundaries rail is missing its scope or evidence');
    if (/https?:\/\/|rules\.json|generalized\.json/.test(dock)) problems.push('the Boundaries rail shows an address or a rules file');
    await page.keyboard.press('Escape');
    if (!(await page.evaluate(() => document.querySelector('#dock').hidden))) problems.push('Escape leaves the Boundaries rail open');
    // the level rail has one level per tier the map has, each named
    const rail = await page.evaluate(() => {
      let deepest = 0;
      for (const n of window.__topo.NODES) deepest = Math.max(deepest, n.depth);
      return { levels: [...document.querySelectorAll('#rail button .name')].map(x => x.textContent), want: deepest + 2 };
    });
    if (rail.levels.length !== rail.want || rail.levels.some(l => !l || /undefined/.test(l)))
      problems.push(`the level rail shows ${JSON.stringify(rail.levels)} for a map ${rail.want} levels deep`);
    if (rail.levels.some((l, i) => i && l === rail.levels[i - 1])) problems.push(`the level rail repeats a name: ${JSON.stringify(rail.levels)}`);
    const loc = await page.evaluate(() => window.__topo.location());
    if (!/^topo · (.+ · )?Ecosystem · \S/.test(loc)) problems.push(`location line reads ${JSON.stringify(loc)}`);
    const featured = await page.evaluate(() => window.__topo.FLOWS.some(f => f.featured));
    if (featured) {
      await page.evaluate(() => window.__topo.replay());
      const moved = await page.waitForFunction(() => window.__topo.flowState().step > 0).then(() => true, () => false);
      // pause it in the same breath as reading its step: left running, it can move on by itself while a slow
      // machine takes the screenshot, and Space then looks as if it had skipped a step
      const on = await page.evaluate(() => {
        const play = document.querySelector('#fc-play');
        if (play.textContent === 'Pause') play.click();
        return { ...window.__topo.flowState(), button: play.textContent };
      });
      await page.waitForTimeout(900); // the flight to the step
      await page.screenshot({ path: path.join(out, 'replay.png') });
      if (!moved || !on.replay || on.log < 2) problems.push(`replay did not move on by itself: ${JSON.stringify(on)}`);
      if (!/^Play/.test(on.button)) problems.push(`the replay did not pause: ${JSON.stringify(on)}`);
      await page.keyboard.press(' '); await page.waitForTimeout(200);
      const spaced = await page.evaluate(() => window.__topo.flowState());
      if (spaced.step !== on.step + 1 && spaced.on) problems.push(`Space did not move the replay on: ${JSON.stringify(spaced)}`);
      await page.keyboard.press('Escape');
      if ((await page.evaluate(() => window.__topo.flowState())).on) problems.push('Escape did not end the replay');
      const manual = await page.evaluate(() => { window.__topo.startFlow(window.__topo.FLOWS[0].id); return window.__topo.flowState(); });
      await page.waitForTimeout(4300);
      const still = await page.evaluate(() => window.__topo.flowState());
      if (!manual.on || manual.replay || still.step !== 0) problems.push(`a manual flow moved by itself: ${JSON.stringify(still)}`);
      await page.keyboard.press('Escape');
    }
    await page.keyboard.press('/'); await page.keyboard.type('theme dark'); await page.keyboard.press('Enter');
    if ((await page.evaluate(() => document.documentElement.dataset.theme)) !== 'dark') problems.push('the command "theme dark" did not set the theme');
    await page.evaluate(() => window.__topo.select(null));
    const png = await page.evaluate(() => window.__topo.exportBlob());
    if (!png || png.type !== 'image/png' || png.size < 5000) problems.push(`PNG export: ${JSON.stringify(png)}`);
    // the SVG export: the command saves a .svg, which parses, has the view's size, names the boxes in view
    // and opens as an image
    const download = page.waitForEvent('download').catch(() => null);
    await page.keyboard.press('/'); await page.keyboard.type('export svg'); await page.keyboard.press('Enter');
    const saved = await download;
    if (!saved || !saved.suggestedFilename().endsWith('.svg')) problems.push(`the command "export svg" saved ${saved ? saved.suggestedFilename() : 'nothing'}`);
    const svg = await page.evaluate(async () => {
      const text = window.__topo.exportSvg(), doc = new DOMParser().parseFromString(text, 'image/svg+xml'), root = doc.documentElement;
      const words = [...doc.querySelectorAll('text')].map(t => t.textContent.toLowerCase()).join('\n');
      const roots = window.__topo.NODES.filter(n => !n.parent || n.depth === 0).map(n => n.name);
      const img = new Image(), loaded = new Promise(res => { img.onload = () => res(img.naturalWidth); img.onerror = () => res(0); });
      img.src = URL.createObjectURL(new Blob([text], { type: 'image/svg+xml' }));
      const st = window.__topo.state();
      return { size: text.length, ok: root.nodeName === 'svg' && !doc.querySelector('parsererror'), w: +root.getAttribute('width'), h: +root.getAttribute('height'),
               view: [st.w, st.h], texts: doc.querySelectorAll('text').length, named: roots.filter(r => words.includes(r.toLowerCase())).length, width: await loaded };
    });
    if (!svg.ok || svg.w !== svg.view[0] || svg.h !== svg.view[1] || svg.texts < 10 || !svg.named || !svg.width) problems.push(`SVG export: ${JSON.stringify(svg)}`);
    // the recorder draws what the canvas draws: the same shapes both ways, compared pixel by pixel (text is
    // left out, since its anti-aliasing differs)
    const px = await page.evaluate(async () => {
      const T = window.__topo, W = 400, H = 220, D = devicePixelRatio;
      const draw = c => {
        c.setTransform(D, 0, 0, D, 0, 0); c.fillStyle = '#fff'; c.fillRect(0, 0, W, H);
        c.fillStyle = 'hsl(200 60% 50%)'; c.beginPath(); c.roundRect(20, 20, 120, 70, 14); c.fill();
        c.strokeStyle = 'rgba(200,0,0,.8)'; c.lineWidth = 3; c.beginPath(); c.moveTo(170, 30); c.arcTo(260, 30, 260, 100, 25); c.lineTo(260, 100); c.stroke();
        c.fillStyle = '#2a2'; c.beginPath(); c.arc(330, 60, 30, 0.3, 2.5); c.lineTo(330, 60); c.closePath(); c.fill();
        c.beginPath(); c.arc(330, 60, 12, 0, Math.PI * 2, true); c.fillStyle = '#222'; c.fill();
        c.save(); c.beginPath(); c.rect(20, 120, 60, 60); c.clip(); c.fillStyle = '#e80'; c.beginPath(); c.arc(80, 180, 45, 0, 7); c.fill(); c.restore();
        const g = c.createLinearGradient(100, 150, 260, 150); g.addColorStop(0, 'rgba(0,0,200,1)'); g.addColorStop(1, 'rgba(0,0,200,0)');
        c.strokeStyle = g; c.lineWidth = 8; c.beginPath(); c.moveTo(100, 150); c.quadraticCurveTo(180, 110, 260, 150); c.stroke();
        c.setLineDash([6, 4]); c.strokeStyle = '#555'; c.lineWidth = 2; c.beginPath(); c.moveTo(100, 190); c.lineTo(260, 190); c.stroke(); c.setLineDash([]);
        c.save(); c.translate(300, 160); c.rotate(0.4); c.fillStyle = T.hatchPattern(); c.fillRect(0, 0, 70, 40); c.restore();
        c.globalAlpha = 0.5; c.fillStyle = '#000'; c.fillRect(290, 200, 90, 15); c.globalAlpha = 1;
      };
      const canvas = () => { const c = document.createElement('canvas'); c.width = W * D; c.height = H * D; return c.getContext('2d'); };
      const real = canvas(); draw(real);
      const rec = new T.SvgContext(real); draw(rec);
      const text = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}"><defs>${rec.defs.join('')}</defs>${rec.out.join('')}</svg>`;
      const img = new Image(); await new Promise(res => { img.onload = res; img.onerror = res; img.src = URL.createObjectURL(new Blob([text], { type: 'image/svg+xml' })); });
      const back = canvas(); back.drawImage(img, 0, 0, W * D, H * D);
      const a = real.getImageData(0, 0, W * D, H * D).data, b = back.getImageData(0, 0, W * D, H * D).data;
      let off = 0; for (let i = 0; i < a.length; i += 4) if (Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]) > 90) off++;
      return off / (a.length / 4);
    });
    if (!(px < 0.005)) problems.push(`the SVG recorder draws differently from the canvas: ${(px * 100).toFixed(2)}% of pixels`);
    console.log(`boundaries, replay, commands, export: ${problems.length ? 'FAILED ' + problems.join(' | ') : `ok (${png.name}, ${Math.round(png.size / 1024)} KB; svg ${svg.texts} labels, ${Math.round(svg.size / 1024)} KB)`}`);
    if (problems.length) failed = true;
    await ctx.close();
  }
  // the theme control: light, dark, then back to the system's, kept across a reload
  {
    const ctx = await newContext({ viewport: { width: 1440, height: 860 }, colorScheme: 'dark' });
    const page = await ctx.newPage();
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    const state = () => page.evaluate(() => ({ attr: document.documentElement.getAttribute('data-theme'), paper: getComputedStyle(document.documentElement).getPropertyValue('--paper').trim(), kept: localStorage.getItem('topo:theme') }));
    const seen = [];
    seen.push(await state());                                   // system, emulated dark
    await page.click('#theme-btn'); seen.push(await state());   // light
    await page.click('#theme-btn'); seen.push(await state());   // dark
    await page.reload(); await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0); seen.push(await state());
    await page.click('#theme-btn'); seen.push(await state());   // system again
    await page.reload(); await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0); seen.push(await state());
    const [sys, light, dark, reloaded, back, after] = seen;
    // the system's theme is emulated dark, so its paper is the dark theme's, whatever the palette's values
    const ok = sys.attr === null && sys.paper === dark.paper && light.attr === 'light' && light.paper !== dark.paper && dark.attr === 'dark' &&
      reloaded.attr === 'dark' && reloaded.kept === '"dark"' && back.attr === null && back.kept === null && after.attr === null && after.paper === dark.paper;
    console.log(`theme: ${ok ? 'system, light, dark, kept across a reload, back to the system' : 'FAILED ' + JSON.stringify(seen)}`);
    if (!ok) failed = true;
    await ctx.close();
  }
  // reduced motion: no particles, no frames once the view is still, and a fly-to that lands at once
  {
    const ctx = await newContext({ viewport: { width: 1440, height: 860 }, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    await page.waitForTimeout(600);
    const still = await page.evaluate(async () => {
      const f0 = window.__topo.frames(); await new Promise(r => setTimeout(r, 1000));
      const idle = window.__topo.frames() - f0, p0 = window.__topo.particles();
      const N = window.__topo.NODES, busy = N.filter(n => n.depth >= 2 && n.p).sort((a, b) => (b.cIn + b.cOut) - (a.cIn + a.cOut))[0];
      const k0 = window.__topo.state().k; window.__topo.flyTo(busy.p.id); const k1 = window.__topo.state().k;
      window.__topo.select(busy.id);
      await new Promise(r => setTimeout(r, 800));
      const f1 = window.__topo.frames(); await new Promise(r => setTimeout(r, 1000));
      return { idle, p0, landed: k1 !== k0 && window.__topo.state().k === k1, p1: window.__topo.particles(), idle2: window.__topo.frames() - f1 };
    });
    const ok = still.p0 === 0 && still.p1 === 0 && still.idle <= 2 && still.idle2 <= 2 && still.landed;
    console.log(`reduced motion: ${ok ? 'no particles, no frames while still, fly-to lands at once' : 'FAILED ' + JSON.stringify(still)}`);
    if (!ok) failed = true;
    await ctx.close();
  }
  // engagement view: steps in process order and lined up across rows, the capability
  // highlight and the comparison in Insights (maps without a process skip this)
  {
    const ctx = await newContext({ viewport: { width: 1440, height: 860 } });
    const page = await ctx.newPage();
    const problems = [];
    page.on('pageerror', e => problems.push('page error: ' + e.message));
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    const eng = await page.evaluate(() => {
      const N = window.__topo.NODES, rows = N.filter(n => n.stepRow);
      if (rows.length < 2) return null;
      const cols = new Map();
      for (const r of rows) for (const k of r.kids) { if (!cols.has(k.stepIx)) cols.set(k.stepIx, []); cols.get(k.stepIx).push([k.x0, k.x1]); }
      const aligned = [...cols.values()].every(xs => xs.every(([a, b]) => Math.abs(a - xs[0][0]) < 0.5 && Math.abs(b - xs[0][1]) < 0.5));
      const ordered = rows.every(r => r.kids.every(k => r.kids.every(o => (o.stepIx < k.stepIx) === (o.x0 < k.x0) || o === k)));
      // engagement actions get the comparison in Insights; any box with capabilities can be highlighted
      const action = N.find(n => n.phase && n.kind !== 'group' && n.capabilities && n.capabilities.length);
      const tagged = action || N.find(n => n.capabilities && n.capabilities.length);
      const lit = tagged ? window.__topo.highlight(tagged.capabilities[0]) : 1;
      window.__topo.highlight(null);
      document.querySelector('#btn-insights').click();
      const ins = document.querySelector('#insights-body').innerText;
      document.querySelector('#insights-close').click();
      return { rows: rows.length, aligned, ordered, lit, actions: !!action, insights: !action || (/Steps covered/i.test(ins) && /Across engagements/i.test(ins)) };
    });
    if (eng) {
      const matrix = await page.evaluate(() => { const r = window.__topo.NODES.find(n => n.matrix); return r && r.id; });
      if (matrix) { await page.evaluate(i => window.__topo.zoomTo(i), matrix); await page.waitForTimeout(400); await page.screenshot({ path: path.join(out, 'engagements.png') }); }
      const ok = eng.aligned && eng.ordered && eng.lit > 0 && eng.insights && !problems.length;
      console.log(`step rows: ${ok ? `${eng.rows} in process order and lined up, highlight lights ${eng.lit} boxes${eng.actions ? ', comparison in Insights' : ''}` : `FAILED ${JSON.stringify(eng)} ${problems.join(' | ')}`}`);
      if (!ok) failed = true;
    }
    await ctx.close();
  }
  // a page that opens small (a pane still growing) fits the whole map once it grows,
  // and a view someone has moved keeps its zoom through a resize
  {
    const ctx = await newContext({ viewport: { width: 320, height: 240 } });
    const page = await ctx.newPage();
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    await page.setViewportSize({ width: 1440, height: 860 });
    await page.waitForTimeout(300);
    const grown = await page.evaluate(() => { const k = window.__topo.state().k; window.__topo.goHome(); return k / window.__topo.state().k; });
    const app = await page.evaluate(() => window.__topo.NODES.filter(n => !n.p).sort((a, b) => b.desc - a.desc)[0].id);
    await page.evaluate(i => window.__topo.zoomTo(i), app);
    // a moved view stays on its box through a resize (a re-flow may change the zoom, not what is in view)
    const seen = i => { const n = window.__topo.byId.get(i), s = window.__topo.state(), cx = (s.w / 2 - s.x) / s.k, cy = (s.h / 2 - s.y) / s.k;
      return { inside: cx >= n.x0 && cx <= n.x1 && cy >= n.y0 && cy <= n.y1, width: (n.x1 - n.x0) * s.k, home: s.k <= s.kFit * 1.1 }; };
    const before = await page.evaluate(seen, app);
    await page.setViewportSize({ width: 1200, height: 800 });
    await page.waitForTimeout(300);
    const after = await page.evaluate(seen, app);
    const kept = after.width / before.width;
    const ok = Math.abs(grown - 1) < 0.02 && after.inside && !after.home && kept > 0.75 && kept < 1.33;
    console.log(`opened small: ${ok ? 'fits the whole map once grown, keeps a moved view' : `FAILED (fit ratio ${grown.toFixed(2)}, moved view: ${JSON.stringify(after)}, width ratio ${kept.toFixed(2)})`}`);
    if (!ok) failed = true;
    await ctx.close();
  }
  // the top bar keeps every tool inside the window at any desktop width, and the level rail follows the view
  // down to a box with nothing inside (a function being read)
  {
    const ctx = await newContext({ viewport: { width: 1440, height: 860 } });
    const page = await ctx.newPage();
    if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
    await page.goto('file://' + path.resolve(page_));
    await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
    const cut = [];
    for (let w = 721; w <= 1761; w += 40) {
      await page.setViewportSize({ width: w, height: 860 });
      await page.waitForTimeout(60);
      const over = await page.evaluate(() => {
        const bar = document.querySelector('header.bar'), shown = e => e.offsetParent && e.getBoundingClientRect().width > 0;
        const out = [...bar.querySelectorAll('button, a, summary')].filter(shown).filter(e => e.getBoundingClientRect().right > innerWidth + 0.5);
        return out.map(e => e.id || e.textContent.trim().slice(0, 12)).concat(bar.scrollWidth > bar.clientWidth + 1 ? ['(the bar scrolls)'] : []);
      });
      if (over.length) cut.push(`${w}px: ${over.join(', ')}`);
    }
    await page.setViewportSize({ width: 1440, height: 860 });
    await page.waitForTimeout(200);
    // the deepest box that has code and nothing inside: fly to it, and the rail's level is the box itself
    const leaf = await page.evaluate(() => {
      const n = window.__topo.NODES.filter(x => !x.kids.length && x.code && x.p && x.p.kids.length > 1 && !x.p.strip && !x.p.lane && !x.p.matrix && !x.p.stepRow).sort((a, b) => b.depth - a.depth)[0];
      return n ? { id: n.id, depth: n.depth } : null;
    });
    let rail = 'no box with code to test the rail on';
    if (leaf) {
      const at = () => page.evaluate(() => ({ level: window.__topo.state().level, here: (document.querySelector('#rail button.is-here .name') || {}).textContent, where: document.getElementById('where-nm').textContent }));
      await page.evaluate(i => window.__topo.zoomTo(i), leaf.id);
      await page.waitForTimeout(400);
      await page.click(`#rail button[data-level="${leaf.depth + 1}"]`);
      await page.waitForTimeout(1100);
      const on = await at();
      await page.click(`#rail button[data-level="${leaf.depth}"]`);
      await page.waitForTimeout(1100);
      const up = await at();
      await page.click(`#rail button[data-level="${leaf.depth + 1}"]`);
      await page.waitForTimeout(1100);
      const back = await at();
      const ok = on.level === leaf.depth + 1 && up.level === leaf.depth && back.level === leaf.depth + 1;
      rail = ok ? `the rail reads "${on.here}" on a box with code, and steps up and back` : `FAILED rail (wanted level ${leaf.depth + 1}: ${JSON.stringify({ on, up, back })})`;
      if (!ok) failed = true;
    }
    console.log(`bar and rail: ${cut.length ? 'FAILED, tools cut off at ' + cut.join(' | ') : 'every tool inside the window from 721 to 1761 px'}; ${rail}`);
    if (cut.length) failed = true;
    await ctx.close();
  }
  // the Changes view, on a page with a made-up change to this map's own boxes (changes.py --page writes the
  // real ones): it opens lit, its list flies to a box, the filter and the close buttons work, and Escape ends it
  {
    const html = fs.readFileSync(page_, 'utf8'), mark = '<script type="application/json" id="topo-data">';
    const at = html.indexOf(mark) + mark.length, end = html.indexOf('</script>', at);
    const data = JSON.parse(html.slice(at, end));
    const name = new Map(data.nodes.map(n => [n.id, n.name])), holds = new Set(data.nodes.map(n => n.parent));
    const into = new Map();
    for (const e of data.edges) if (e.kind !== 'tests' && e.status !== 'idea' && e.from !== e.to) { if (!into.has(e.to)) into.set(e.to, []); into.get(e.to).push(e); }
    const [hit] = data.nodes.filter(n => n.parent && !holds.has(n.id) && into.has(n.id)).sort((a, b) => into.get(b.id).length - into.get(a.id).length);
    if (hit) {
      const dep = new Map();
      let ring = [hit.id];
      for (const hop of [1, 2]) {
        const next = [];
        for (const x of ring) for (const e of into.get(x) || []) if (e.from !== hit.id && !dep.has(e.from)) { dep.set(e.from, { id: e.from, name: name.get(e.from), hop, through: x, kind: e.kind, label: e.label, evidence: e.evidence }); next.push(e.from); }
        ring = next;
      }
      const direct = [...dep.values()].filter(x => x.hop === 1).length;
      data.changes = { map: 'smoke', summary: '', repositories: [{ repository: 'smoke', compared_with: 'main', from: '0123456789ab', to: 'the files on disk' }],
        files: [], touched: [{ id: hit.id, name: hit.name, change: 'removed or renamed', used_by: direct, files: ['src/<a>.py'], still_named_in: ['src/b.py'] }], affected: [...dep.values()],
        new_files: [{ path: 'src/<img src=x onerror=boom()>.py', would_sit_in: { id: hit.parent } }], not_on_map: ['README.md'] };
      const write = (name, d) => { const f = path.resolve(out, name); fs.writeFileSync(f, html.slice(0, at) + JSON.stringify(d).replace(/<\//g, '<\\/') + html.slice(end)); return f; };
      const file = write('changes.html', data);
      // the same page with a view switch, which leaves the bar's tools the least room
      const switched = write('changes-switch.html', { ...data, meta: { ...data.meta, views: [{ label: 'What we did', short: 'Did', href: 'changes-switch.html', current: true }, { label: 'What we should be doing', short: 'Should do', href: 'changes.html' }] } });
      // the breadcrumb clips its own buttons, so where they end says nothing
      const barTrouble = () => { const b = document.querySelector('header.bar'); const r = [...b.querySelectorAll('button, .views a')].filter(e => e.offsetParent && !e.closest('.crumbs')).map(e => e.getBoundingClientRect()).sort((p, q) => p.left - q.left);
        return b.scrollWidth > b.clientWidth + 1 ? 'cut off' : r.some(e => e.right > innerWidth + 0.5) ? 'cut off' : r.some((e, i) => i && r[i - 1].right > e.left + 0.5) ? 'on top of each other' : ''; };
      const problems = [];
      for (const [label, viewport, phone] of [['desktop', { width: 1440, height: 860 }, false], ['phone', { width: 390, height: 780 }, true]]) {
        const ctx = await newContext({ viewport, ...(phone ? { deviceScaleFactor: 2, isMobile: true, hasTouch: true } : {}) });
        const page = await ctx.newPage();
        const bad = s => problems.push(`${label}: ${s}`);
        page.on('console', m => { if (['error', 'warning'].includes(m.type())) bad(m.text()); });
        page.on('pageerror', e => bad('page error: ' + e.message));
        if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
        await page.goto('file://' + file);
        await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
        await page.waitForTimeout(500);
        const look = () => page.evaluate(() => ({ ...window.__topo.changes(), list: !document.getElementById('chg').hidden, bar: !document.getElementById('capbar').hidden && document.getElementById('capbar').innerText.replace(/\s+/g, ' '),
          wide: document.documentElement.scrollWidth > innerWidth || document.getElementById('chg-body').scrollWidth > document.getElementById('chg-body').clientWidth + 1 }));
        const first = await look();
        if (!first.on || first.hit !== 1 || first.dep !== dep.size || !first.edges) bad(`opens with ${JSON.stringify(first)} for ${dep.size} dependents`);
        if (first.list === phone) bad(phone ? 'the list covers the map at first' : 'the list is closed at first');
        if (phone) { if (!/1 changed/.test(first.bar || '')) bad(`the bar reads ${first.bar}`); await page.click('#btn-changes'); await page.waitForTimeout(200); }
        await page.screenshot({ path: path.join(out, `changes-${label}.png`) });
        if ((await look()).wide) bad('the list scrolls sideways');
        if (await page.evaluate(() => document.querySelectorAll('#chg-body img').length)) bad('a file name is read as HTML');
        if (direct < dep.size) {
          await page.click('#chg-near');
          const near = await look();
          if (near.dep !== direct) bad(`${near.dep} direct dependents of ${direct}`);
          await page.click('#chg-near');
        }
        await page.click('#chg-body .ins-row[data-go]');
        await page.waitForTimeout(1000);
        const note = await page.evaluate(() => document.getElementById('p-body').innerText);
        if (!/In this change/i.test(note) || !/Removed or renamed/.test(note)) bad('a changed box does not say so in its details');
        await page.screenshot({ path: path.join(out, `changes-${label}-box.png`) });
        await page.keyboard.press('Escape');
        await page.click('#chg-close');
        const closed = await look();
        if (!closed.on || closed.list || !closed.bar) bad(`closing the list leaves ${JSON.stringify(closed)}`);
        await page.keyboard.press('Escape');
        const ended = await look();
        if (ended.on || ended.lit || ended.bar) bad(`Escape leaves ${JSON.stringify(ended)}`);
        await page.click('#btn-changes');
        if (!(await look()).on) bad('the button does not bring the changes back');
        if (!phone) for (let w = 721; w <= 1761; w += 40) {
          await page.setViewportSize({ width: w, height: 860 });
          await page.waitForTimeout(40);
          const wrong = await page.evaluate(barTrouble);
          if (wrong) bad(`tools ${wrong} at ${w}px`);
        }
        await ctx.close();
      }
      {
        const ctx = await newContext({ viewport: { width: 1440, height: 860 } });
        const page = await ctx.newPage();
        if (D3) await page.route('https://cdnjs.cloudflare.com/**', r => r.fulfill({ body: D3, contentType: 'application/javascript' }));
        await page.goto('file://' + switched);
        await page.waitForFunction(() => window.__topo && window.__topo.state().visible > 0);
        for (const shown of [[], ['btn-features'], ['btn-changes'], ['btn-features', 'btn-changes']]) {
          await page.evaluate(on => { for (const id of ['btn-features', 'btn-changes']) document.getElementById(id).hidden = !on.includes(id); }, shown);
          for (let w = 721; w <= 1761; w += 20) {
            await page.setViewportSize({ width: w, height: 860 });
            await page.waitForTimeout(25);
            const wrong = await page.evaluate(barTrouble);
            if (wrong) problems.push(`beside a view switch (${shown.join(', ') || 'no more buttons'}): tools ${wrong} at ${w}px`);
          }
        }
        await ctx.close();
      }
      console.log(`changes: ${problems.length ? 'FAILED ' + problems.join(' | ') : `one changed box and ${dep.size} that depend on it, listed, lit and put away again`}`);
      if (problems.length) failed = true;
    }
  }
  // Every result is in by now, so closing gets 5 seconds. An installed Chrome can start its updater, which
  // keeps Chrome's error output open for minutes after Chrome has quit, and Playwright waits for that.
  // Exiting ends a browser that is still running and removes its temporary profile.
  await Promise.race([browser.close(), new Promise(done => setTimeout(done, 5000))]);
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
