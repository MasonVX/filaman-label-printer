// Exercise FilaMan's same-origin plugin iframe protocol without a live server or printer.
// Run from the plugin root with playwright-core and installed Chrome.
const manifest = require('../label_printer/plugin.json');
const bundle = require('esbuild').buildSync({
  entryPoints:['../filaman-system/frontend/src/lib/filament-plugin-hooks.ts'],
  bundle:true, globalName:'nativeHooks', write:false, outdir:'dist/test-hooks'
}).outputFiles;
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    async function open(mode, spools, failId) {
      const page = await browser.newPage({viewport:{width:1200,height:850}});
      page.setDefaultTimeout(6000);
      const requests = [], jobs = [], errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.route('**/*', async route => {
        const req = route.request(), url = new URL(req.url()), path = url.pathname;
        if (path === '/') {
          return route.fulfill({contentType:'text/html', body:`<!doctype html>
            <style>*{box-sizing:border-box}body{margin:0}</style><link rel="stylesheet" href="/host.css">
            <main class="fm-main"><div id="hooks"><div data-plugin-hook-actions></div>
              <dialog class="fm-plugin-drawer ${mode === 'selection' ? 'filament-plugin-selection' : ''}">
              <div><h2></h2><button>Close</button></div><div data-plugin-hook-content></div></dialog>
            </div></main>
            <script src="/host.js"></script><script>
            const mode = '${mode}';
            const hook = mode === 'edit' ? {mode, filamentId:7, form:{readPluginDraft:()=>({})}}
              : {mode, selectedIds:new Set([7,8])};
            const session = nativeHooks.mountFilamentPluginHooks(document.getElementById('hooks'), hook);
            if (mode === 'edit') session.enterEdit();
            </script>`});
        }
        if (path === '/host.js' || path === '/host.css') return route.fulfill({
          contentType:path.endsWith('js')?'application/javascript':'text/css',
          body:bundle.find(file => file.path.endsWith(path.slice(5))).text});
        if (path === '/api/v1/plugin-ui-launchers') return route.fulfill({json:
          manifest.capabilities.ui_launchers.filter(l => l.surface === url.searchParams.get('surface'))
          .map(l => ({...l, launcher_id:l.id, plugin_name:manifest.name, plugin_key:manifest.plugin_key,
                      page_url:manifest.page_url, legacy:false}))});
        if (path === '/plugin-page/label_printer') return route.fulfill({path:'label_printer/page.html',contentType:'text/html'});
        if (path === '/logo.png' || path.endsWith('.svg')) return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'});
        requests.push({path, query:url.searchParams, method:req.method()});
        if (path === '/api/v1/me') return route.fulfill({json:{language:'de'}});
        if (path === '/api/v1/label-printer/config') return route.fulfill({json:{
          model:'ql720nw',ip:'192.168.10.8',port:9100,roll:'DK-22205',snmp:true,raw_only:false}});
        if (path === '/api/v1/labels/presets') return route.fulfill({json:[
          {id:12,name:'Small',selected:true,width_mm:60,height_mm:40},
          {id:13,name:'Large',selected:false,width_mm:80,height_mm:50}]});
        if (path === '/api/v1/spools') {
          const ids = url.searchParams.getAll('filament_id');
          return route.fulfill({json:{items:spools.filter(s => ids.includes(String(s.filament_id))),total:spools.length}});
        }
        const preview = path.match(/^\/api\/v1\/label-printer\/spool\/(\d+)\/preview$/);
        if (preview) return route.fulfill({contentType:'image/svg+xml',
          headers:{'X-Preview-Id':'preview-'+preview[1]+'-'+(url.searchParams.get('preset_id') || 'selected')},
          body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100"><rect width="300" height="100" fill="white"/></svg>'});
        const print = path.match(/^\/api\/v1\/label-printer\/spool\/(\d+)\/print$/);
        if (print && req.method() === 'POST') {
          jobs.push({id:Number(print[1]), config:req.postDataJSON(), preview:req.headers()['x-preview-id'],
            preset:url.searchParams.get('preset_id')});
          if (Number(print[1]) === failId) return route.fulfill({status:502,json:{
            detail:{code:'timeout', uncertain:true}}});
          return route.fulfill({json:{confirmed:false,counter_before:10,counter_after:11}});
        }
        throw Error('Unexpected request '+req.method()+' '+path);
      });
      await page.goto('http://test.local/');
      await page.locator('[data-launcher-id]').click();
      assert.equal(await page.locator('dialog').evaluate(el => el.hasAttribute('data-docked')), mode === 'edit');
      const frame = page.frameLocator('iframe');
      await frame.locator('#quick').waitFor({state:'visible'});
      return {page, frame, requests, jobs, errors};
    }

    const spool = (id, filament_id) => ({id,filament_id,remaining_weight_g:750});
    {
      const {page,frame,requests,jobs,errors} = await open('edit', [spool(101,7),spool(202,8)]);
      const list = frame.locator('#quickList');
      await list.locator('img').first().waitFor({state:'visible'});
      assert(requests.some(r => r.path === '/api/v1/spools' && r.query.getAll('filament_id').includes('7')));
      assert.equal(await frame.locator('#quickPrinter').isVisible(), true);
      assert.equal(await frame.locator('#quickPreset').isVisible(), true);
      assert.equal(await frame.locator('#setup').isVisible(), false);
      assert.equal(await frame.locator('#quickPreset').inputValue(), '12');
      assert.deepEqual(jobs, []);
      await page.setViewportSize({width:390,height:700});
      await page.locator('dialog:modal').waitFor();
      assert.equal(await frame.locator('#quickPrint').evaluate(el => el.getBoundingClientRect().bottom <= innerHeight),true);
      await Promise.all([
        page.waitForResponse(r => r.url().includes('/spool/101/preview') && r.url().includes('preset_id=13')),
        frame.locator('#quickPreset').selectOption('13'),
      ]);
      await Promise.all([
        page.waitForResponse(r => r.url().includes('/spool/101/print') && r.request().method() === 'POST'),
        frame.locator('#quickPrint').click(),
      ]);
      assert.equal(jobs.length,1);
      assert.equal(jobs[0].id,101);
      assert.equal(jobs[0].preset,'13');
      assert.equal(jobs[0].preview,'preview-101-13');
      assert.equal(jobs[0].config.roll,'DK-22205');
      assert.deepEqual(errors,[]);
      await page.close();
    }
    {
      const {page,frame,jobs,errors} = await open('selection', [spool(101,7),spool(102,7),spool(103,8)]);
      const checks = frame.locator('#quickList input[type=checkbox]');
      await checks.first().waitFor({state:'visible'});
      assert.equal(await checks.count(),3);
      assert.deepEqual(jobs,[]);
      await checks.nth(1).check();
      await checks.nth(2).check();
      await Promise.all([
        ...[102,103].map(id => page.waitForResponse(r =>
          r.url().includes('/spool/'+id+'/print') && r.request().method() === 'POST')),
        frame.locator('#quickPrint').click(),
      ]);
      assert.deepEqual(jobs.map(j => j.id).sort(),[102,103]);
      assert.deepEqual(errors,[]);
      await page.close();
    }
    {
      const {page,frame,jobs,errors} = await open('edit', []);
      await frame.getByText('Keine aktiven Spulen für diese Auswahl.').waitFor();
      assert.equal(await frame.locator('#quickPrint').isDisabled(),true);
      assert.deepEqual(jobs,[]);
      assert.deepEqual(errors,[]);
      await page.close();
    }
    {
      const {page,frame,jobs,errors} = await open('selection',
        Array.from({length:10}, (_,i) => spool(101+i,7)), 102);
      const checks = frame.locator('#quickList input[type=checkbox]');
      await frame.locator('#quickList img').last().waitFor({state:'visible'});
      const list = frame.locator('#quickList');
      assert(await list.evaluate(el => el.scrollHeight > el.clientHeight));
      const button = frame.locator('#quickPrint');
      const y = (await button.boundingBox()).y;
      await checks.last().scrollIntoViewIfNeeded();
      assert.equal((await button.boundingBox()).y, y);
      for (let i=0; i<3; i++) await checks.nth(i).check();
      await button.click();
      await frame.locator('#quickResult.error').waitFor();
      assert.deepEqual(jobs.map(j => j.id), [101,102]);
      assert.equal(await checks.first().isChecked(), false);
      assert.equal(await checks.nth(1).isChecked(), false);
      assert.equal(await checks.nth(2).isChecked(), true);
      assert.deepEqual(errors,[]);
      await page.close();
    }
    console.log('Quick printer iframe passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
