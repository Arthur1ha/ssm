/* Design contract checks using the production CSS and local guide. No API/device.
 * NODE_PATH exposes puppeteer. Optional PUPPETEER_EXECUTABLE_PATH,
 * SSM_CHECK_FONT (local CJK font), SCREENSHOT_DIR. Run from the repository root. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const puppeteer = require('puppeteer');
const guide = fs.readFileSync('app/design-system.html', 'utf8');
const styles = [...guide.matchAll(/href="(styles\/[^\"]+\.css)"/g)].map(match => match[1]);
const luminance = rgb => rgb.map(v => {
  v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
}).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
const contrast = (a, b) => {
  const channels = c => {
    const values = c.match(/[\d.]+/g).slice(0, 3).map(Number);
    return c.startsWith('color(srgb ') ? values.map(value => value * 255) : values;
  };
  const l = [a, b].map(c => luminance(channels(c))).sort((a, b) => a - b);
  return (l[1] + .05) / (l[0] + .05);
};
(async () => {
  const browser = await puppeteer.launch({headless:true,pipe:true,
    executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,
    args:['--no-sandbox', '--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage(), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setRequestInterception(true);
    page.on('request', request => {
      if (request.url().startsWith('data:')) return request.continue();
      errors.push('Unexpected request: ' + request.url()); request.abort();
    });
    await page.setContent('<html><body></body></html>');
    await page.addStyleTag({path:'app/styles/tokens.css'});
    const foundationScheme = await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme);
    await page.setContent(guide.replace(/<link[^>]+>/g, ''));
    for (const file of styles) await page.addStyleTag({path:'app/' + file});
    if (process.env.SSM_CHECK_FONT) {
      await page.evaluate(async data => {
        const font = new FontFace('DesignCheckCJK', `url(data:font/otf;base64,${data})`);
        await font.load(); document.fonts.add(font);
      }, fs.readFileSync(process.env.SSM_CHECK_FONT).toString('base64'));
      await page.addStyleTag({content:':root{--font-sans:DesignCheckCJK,system-ui,sans-serif}'});
    }
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme), foundationScheme, 'Guide appearance must follow current tokens.css');
    const pairs = await page.evaluate(() => {
      const pairs = [];
      const sample = (fg, bg) => {
        const node = document.createElement('span');
        node.style.cssText = `color:var(${fg});background:var(${bg})`;
        document.body.appendChild(node); const s = getComputedStyle(node);
        pairs.push({fg, bg, color:s.color, background:s.backgroundColor}); node.remove();
      };
      for (const bg of ['--color-bg','--color-surface-1','--color-surface-2','--color-surface-3']) {
        for (const fg of ['--color-text','--color-text-muted','--color-text-dim','--color-accent','--color-rule','--color-success','--color-danger','--color-warn','--color-info']) sample(fg, bg);
      }
      sample('--color-brand-foreground','--color-brand-primary');
      sample('--color-danger','--button-danger-hover');
      sample('--color-rule','--color-rule-surface');
      sample('--color-monitor-text','--color-monitor-bg');
      sample('--color-monitor-muted','--color-monitor-surface');
      return pairs;
    });
    for (const pair of pairs) {
      assert(!pair.background.endsWith(', 0)'), 'Surface must resolve: ' + pair.bg);
      assert(contrast(pair.color, pair.background) >= 4.5,
        `${pair.fg} on ${pair.bg}: ${contrast(pair.color, pair.background).toFixed(2)}:1 is below 4.5:1`);
    }
    const states = await page.evaluate(() => {
      const style = selector => getComputedStyle(document.querySelector(selector));
      return {
        idle:style('[data-guide-node=idle]').outlineStyle,
        selected:style('[data-guide-node=selected]').outlineStyle,
        runningOutline:style('[data-guide-node=running]').outlineStyle,
        running:getComputedStyle(document.querySelector('[data-guide-node=running]'),'::before').content,
        physical:getComputedStyle(document.querySelector('[data-guide-node=running]'),'::after').content,
        fixed:style('[data-decision-mode=fixed]').backgroundColor,
        ai:style('[data-decision-mode=agent]').backgroundColor,
        primary:style('.btn--accent').backgroundColor,
        brand:getComputedStyle(document.documentElement).getPropertyValue('--color-brand-primary'),
      };
    });
    assert.equal(states.idle, 'none'); assert.equal(states.selected, 'solid');
    assert(states.running.includes('流程位置') && states.physical.includes('实测'), 'Flow position and observed current state remain independently marked');
    assert.notEqual(states.fixed, states.ai, 'AI must be distinguishable from a fixed decision');
    assert.equal(states.runningOutline, 'none', 'Runtime progress must not imply editing selection');
    for (const width of [1440,1920,390,320]) {
      await page.setViewport({width,height:1000});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Guide overflows at ${width}px`);
      assert(await page.$eval('[aria-label="示例名称"]', node => parseFloat(getComputedStyle(node).fontSize) >= 16));
      if (process.env.SCREENSHOT_DIR) {
        fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,`design-system-${width}.png`),fullPage:true});
      }
    }
    await page.setViewport({width:1440,height:1000});
    await page.evaluate(() => document.querySelector('.btn--accent').focus());
    await page.keyboard.press('Tab');
    assert(await page.evaluate(() => document.activeElement.matches('.btn') && getComputedStyle(document.activeElement).outlineStyle === 'solid'), 'Keyboard focus is visible');
    await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'reduce'}]);
    assert(await page.$eval('.btn', node => getComputedStyle(node).transitionDuration.split(',').every(value => parseFloat(value) <= .001)), 'Reduced motion suppresses transitions');
    assert.deepEqual(errors, []);
    console.log(`PASS: ${foundationScheme} theme, ${pairs.length} foreground/surface contrast pairs, independent selected/runtime/AI states, keyboard focus, reduced motion and PC/mobile guide layout.`);
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
