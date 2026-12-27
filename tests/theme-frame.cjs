// Run with the FilaMan frontend checkout and its installed fonts. No live server.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const frontend = process.env.FILAMAN_FRONTEND || '../filaman-system/frontend';
const source = fs.readFileSync(process.env.FILAMAN_CSS || path.join(frontend,'src/styles/global.css'),'utf8');
const tokens = source.match(/(?:^:root|^html\[data-theme="(?:light|brand|dark)"\])\s*\{[^}]*\}/gm);
assert.equal(tokens.length,4);
const fonts = [400,500,600,700].map(w =>
  '@font-face{font-family:"Space Grotesk";font-weight:'+w+';src:url("/'+w+'.woff2")}').join('\n');

(async () => {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1080,height:840}});
    page.setDefaultTimeout(4500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let standalone = false;
    await page.route('**/*', route => {
      const url = new URL(route.request().url()), p = url.pathname;
      if (p === '/') return route.fulfill({contentType:'text/html',body:
        '<html data-theme="dark"><style>'+tokens.join('\n')+
        'body{margin:0}iframe{display:block;width:100%;height:100vh;border:0}</style>'+
        '<script>localStorage.setItem("theme","light")</script>'+
        '<iframe id="plugin-frame" sandbox="allow-same-origin allow-scripts allow-forms" src="/plugin-page/label-printer"></iframe>'});
      if (p === '/plugin-page/label-printer') return route.fulfill({path:'label_printer/page.html',contentType:'text/html'});
      if (p === '/plugin-fonts.css') return standalone ? route.fulfill({status:404}) :
        route.fulfill({body:fonts,contentType:'text/css'});
      if (p.endsWith('.woff2')) return route.fulfill({contentType:'font/woff2',path:path.join(
        frontend,'node_modules/@fontsource/space-grotesk/files/space-grotesk-latin-'+p.slice(1,4)+'-normal.woff2')});
      if (p.endsWith('/me')) return route.fulfill({json:{language:'de'}});
      if (p.endsWith('/config')) return route.fulfill({json:{model:'ipp',printer_name:'Werkstatt',ip:'192.168.10.8',port:631,roll:'A4'}});
      if (p.endsWith('/access')) return route.fulfill({json:{grants:[],templates:[],identities:[]}});
      if (p.endsWith('/spools')) return route.fulfill({json:{items:[],total:0}});
      if (p === '/logo.png') return route.fulfill({path:path.join(frontend,'public/logo.png'),contentType:'image/png'});
      if (p.endsWith('.png')) return route.fulfill({status:204});
      return route.fulfill({json:[]});
    });
    await page.goto('http://test.local/');
    const frame = page.frames().find(f=>f.url().includes('plugin-page'));
    await frame.locator('#grantNotice').waitFor();
    await frame.evaluate(() => document.fonts.ready);
    assert(await frame.evaluate(() => [...document.fonts].some(f=> f.family.includes('Space Grotesk') && f.status==='loaded')));
    for (const theme of ['dark','brand','light','dark']) {
      const expected = await page.evaluate(theme => {
        document.documentElement.dataset.theme = theme;
        const style = getComputedStyle(document.documentElement);
        return ['--bg','--bg-elevated','--text','--accent','--input-bg'].map(k=>style.getPropertyValue(k).trim());
      },theme);
      await frame.waitForFunction(t=>document.documentElement.dataset.theme===t,theme);
      const actual = await frame.evaluate(() => {
        const color = (selector,prop='backgroundColor')=>getComputedStyle(document.querySelector(selector))[prop];
        return [color('body'),color('.picker'),color('body','color'),color('#quickPrint'),color('#quickSearch')];
      });
      const normalized = await page.evaluate(values => values.map(value => {
        const el = document.createElement('span');
        el.style.color = value;
        document.body.append(el);
        const color = getComputedStyle(el).color;
        el.remove();
        return color;
      }), expected);
      assert.deepEqual(actual, normalized, theme);
      if (process.env.THEME_SHOTS) await page.screenshot({path:path.join(process.env.THEME_SHOTS,theme+'.png')});
    }
    // A stylesheet may finish loading after the plugin, without changing data-theme.
    await page.addStyleTag({url:'data:text/css,'+encodeURIComponent('html:root[data-theme="dark"]{--accent:#226688}')});
    await frame.waitForFunction(()=>getComputedStyle(document.querySelector('#quickPrint')).backgroundColor==='rgb(34, 102, 136)');
    // A nonstandard accent distinguishes host values from a copied fallback palette.
    await page.evaluate(() => {
      document.documentElement.style.setProperty('--accent','#ad39ef');
      document.documentElement.dataset.theme='brand';
    });
    await frame.waitForFunction(()=>getComputedStyle(document.querySelector('#quickPrint')).backgroundColor==='rgb(173, 57, 239)');
    await page.setViewportSize({width:360,height:720});
    assert(await frame.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    standalone = true;
    await page.goto('http://test.local/plugin-page/label-printer');
    await page.locator('#quickPrinter').getByText('Werkstatt').waitFor();
    assert(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor !== 'rgba(0, 0, 0, 0)'));
    assert.deepEqual(errors,[]);
    console.log('Theme sync, host overrides, local fonts and standalone fallback passed');
  } finally { await browser.close(); }
})().catch(err=>{console.error(err); process.exitCode=1;});
