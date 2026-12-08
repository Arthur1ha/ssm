/* Exercise every directly served HTML entry with local assets only.
 * NODE_PATH exposes puppeteer and sucrase. SSM_CHECK_REACT and
 * SSM_CHECK_REACT_DOM point to local UMD files; optional SSM_CHECK_FONT,
 * PUPPETEER_EXECUTABLE_PATH and SCREENSHOT_DIR. No live APIs or devices. */
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const puppeteer = require('puppeteer'), {transform} = require('sucrase');
const app = path.resolve('app');
const htmlEntries = directory => fs.readdirSync(directory,{withFileTypes:true}).flatMap(item => {
  const file=path.join(directory,item.name);return item.isDirectory()?htmlEntries(file):file.endsWith('.html')?[path.relative(app,file).split(path.sep).join('/')]:[];
});
const entries = htmlEntries(app);
const babelSources = new Set();
const compileHtml = (html,file) => {
  const base=/<base\b[^>]*href=['"]\/['"]/.test(html)?app:path.dirname(file);
  return html.replace(/<script\b([^>]*)type=['"]text\/babel['"]([^>]*)>([\s\S]*?)<\/script>/g,
    (_,before,after,code)=>{
      const src=/\bsrc=['"]([^'"]+)['"]/.exec(before+after)?.[1];
      if(src)babelSources.add(path.resolve(src.startsWith('/')?app:base,src.replace(/^\//,'')));
      return '<script'+before+after+'>'+transform(code,{transforms:['jsx'],production:true}).code+'</script>';
    });
};
const cdn = new Map([
  ['react.production.min.js',process.env.SSM_CHECK_REACT],
  ['react-dom.production.min.js',process.env.SSM_CHECK_REACT_DOM],
]);
const mime = file => ({'.html':'text/html','.css':'text/css','.js':'application/javascript',
  '.jsx':'application/javascript','.json':'application/json','.webp':'image/webp','.otf':'font/otf'}[path.extname(file)] || 'application/octet-stream');
(async () => {
  const browser = await puppeteer.launch({headless:true,pipe:true,
    executablePath:process.env.PUPPETEER_EXECUTABLE_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const foundationPage = await browser.newPage();
    await foundationPage.setContent('<html><body></body></html>');
    await foundationPage.addStyleTag({path:path.join(app,'styles/tokens.css')});
    const foundation = await foundationPage.evaluate(() => {
      const resolve = name => {const sample=document.createElement('span');sample.style.background=`var(${name})`;document.body.appendChild(sample);const color=getComputedStyle(sample).backgroundColor;sample.remove();return color;};
      return {scheme:getComputedStyle(document.documentElement).colorScheme,canvas:resolve('--color-bg'),surface:resolve('--color-surface-1')};
    });
    await foundationPage.close();
    for (const entry of entries) {
      const page = await browser.newPage(), errors = [], external = [], writes = [];
      page.setDefaultTimeout(20000);
      page.on('pageerror', error => errors.push(error.message));
      await page.setViewport({width:1440,height:1000});
      await page.emulateMediaFeatures([{name:'prefers-reduced-motion',value:'reduce'}]);
      await page.setRequestInterception(true);
      page.on('request', request => {
        const url = new URL(request.url());
        const respond = (file, type = mime(file)) => {
          let body=fs.readFileSync(file);
          if (file.endsWith('.html')) body=compileHtml(body.toString('utf8'),file);
          else if (file.endsWith('.jsx') || babelSources.has(file)) body=transform(body.toString('utf8'),{transforms:['jsx'],production:true}).code;
          return request.respond({status:200,contentType:type,headers:{'Access-Control-Allow-Origin':'*'},body});
        };
        if (url.protocol === 'data:' || url.protocol === 'blob:') return request.continue();
        if (url.origin !== 'http://entry.test') {
          if (url.hostname==='unpkg.com' && url.pathname.includes('@babel/') && path.basename(url.pathname)==='babel.min.js')
            return request.respond({status:200,contentType:'application/javascript',headers:{'Access-Control-Allow-Origin':'*'},body:''});
          const file = cdn.get(path.basename(url.pathname));
          if (file && fs.existsSync(file)) return respond(file,'application/javascript');
          external.push(request.url()); return request.abort();
        }
        if (url.pathname === '/api/me') return request.respond({status:401,contentType:'application/json',body:'{"error":"fixture session required"}'});
        if (url.pathname.startsWith('/api/')) {
          writes.push({method:request.method(),path:url.pathname});
          return request.respond({status:503,contentType:'application/json',body:'{"error":"offline entry check"}'});
        }
        if (url.pathname === '/favicon.ico') return request.respond({status:204,body:''});
        if (url.pathname === '/__review-font' && process.env.SSM_CHECK_FONT) return respond(process.env.SSM_CHECK_FONT,'font/otf');
        const file = path.resolve(app,'.'+decodeURIComponent(url.pathname));
        if (!file.startsWith(app+path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
          errors.push('Missing local asset: '+url.pathname);return request.respond({status:404,body:''});
        }
        return respond(file);
      });
      try {
        await page.goto('http://entry.test/'+entry,{waitUntil:'load',timeout:30000});
        await page.waitForFunction(() => {
          const root=document.getElementById('root');
          return document.querySelector('button,input,textarea,h1,h2') && !document.getElementById('prototype-loading')
            && (!root || root.children.length>0);
        });
        if (process.env.SSM_CHECK_FONT) {
          await page.addStyleTag({content:'@font-face{font-family:EntryCheckCJK;src:url(/__review-font)}:root{--font-sans:EntryCheckCJK,system-ui,sans-serif}'});
          await page.evaluate(() => document.fonts.ready);
        }
        const visual = await page.evaluate(() => {
          const root = getComputedStyle(document.documentElement), body = getComputedStyle(document.body);
          const sample = document.createElement('span');sample.style.background='var(--color-bg)';document.body.appendChild(sample);
          const expected = getComputedStyle(sample).backgroundColor;
          sample.style.background='var(--color-surface-1)';const resolvedSurface=getComputedStyle(sample).backgroundColor;sample.remove();
          return {scheme:root.colorScheme,bg:root.getPropertyValue('--color-bg').trim(),
            surface:root.getPropertyValue('--color-surface-1').trim(),resolvedSurface,body:body.backgroundColor,expected,
            text:document.body.innerText.length,scrollWidth:document.documentElement.scrollWidth};
        });
        assert.equal(visual.scheme,foundation.scheme,entry+' appearance differs from current tokens.css');
        assert.equal(visual.expected,foundation.canvas,entry+' canvas differs from current tokens.css');
        assert.equal(visual.resolvedSurface,foundation.surface,entry+' surface differs from current tokens.css');
        assert(visual.bg && visual.surface,entry+' lacks shared foundations');
        assert.equal(visual.body,visual.expected,entry+' overrides the shared canvas background');
        assert.deepEqual(errors,[],entry+' has browser errors');
        assert.deepEqual(external,[],entry+' requests an unexpected external asset');
        assert.deepEqual(writes,[],entry+' must not contact business APIs on entry');
        for (const width of [1440,390]) {
          await page.setViewport({width,height:1000});
          await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
          assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),entry+' overflows at '+width+'px');
          if (process.env.SCREENSHOT_DIR) {
            fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});
            await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,entry.replaceAll('/','-')+'-'+width+'.png')});
          }
        }
        console.log('PASS entry:',entry,`(${foundation.scheme})`);
      } catch (error) {
        console.error('Entry failed:',entry,JSON.stringify({errors,external,writes})); throw error;
      } finally { await page.close(); }
    }
    console.log(`PASS: ${entries.length} HTML entries boot at 1440/390px with shared theme, rendered content, no overflow and no live API/device access.`);
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
