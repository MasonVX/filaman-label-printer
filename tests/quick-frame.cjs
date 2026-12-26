// Exercise the standalone quick-print view in a sandboxed FilaMan iframe.
// No live server, printer, bundler or FilaMan checkout is required.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const spools = Array.from({length:12}, (_, i) => ({
      id:112-i, filament_id:200-i, remaining_weight_g:750,
      filament:{id:200-i, designation:'PLA '+(i === 9 ? 'Orange' : 'Blue '+i),
        material_type:'PLA', manufacturer:{name:'Example'}}
    }));
    const page = await browser.newPage({viewport:{width:560,height:800}});
    page.setDefaultTimeout(6000);
    const requests = [], jobs = [], errors = [];
    let releasePrint, printStarted, failId = null, holdId = null;
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      if (path === '/') return route.fulfill({contentType:'text/html', body:`<!doctype html>
        <style>body{margin:0}iframe{width:100%;height:100vh;border:0}</style>
        <iframe sandbox="allow-same-origin allow-scripts allow-forms allow-popups"
          src="/plugin-page/label-printer"></iframe>`});
      if (path === '/plugin-page/label-printer') return route.fulfill({path:'label_printer/page.html',contentType:'text/html'});
      if (path === '/logo.png' || path.endsWith('.svg')) return route.fulfill({
        contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'});
      requests.push({path, query:url.searchParams, method:req.method()});
      if (path === '/api/v1/me') return route.fulfill({json:{language:'de'}});
      if (path === '/api/v1/label-printer/config') return route.fulfill({json:{
        model:'ql720nw',ip:'192.168.10.8',port:9100,roll:'DK-22205',snmp:true,raw_only:false}});
      if (path === '/api/v1/labels/presets') return route.fulfill({json:[
        {id:12,name:'Small',selected:true,width_mm:60,height_mm:40},
        {id:13,name:'Large',selected:false,width_mm:80,height_mm:50}]});
      if (path === '/api/v1/spools') {
        const q = url.searchParams, search = (q.get('search') || '').toLowerCase().replace(/^#/, '');
        const filtered = spools.filter(s => !search || String(s.id).includes(search)
          || s.filament.designation.toLowerCase().includes(search));
        const size = Number(q.get('page_size') || 10), start = (Number(q.get('page') || 1)-1)*size;
        return route.fulfill({json:{items:filtered.slice(start,start+size),total:filtered.length}});
      }
      const preview = path.match(/^\/api\/v1\/label-printer\/spool\/(\d+)\/preview$/);
      if (preview) return route.fulfill({contentType:'image/svg+xml',
        headers:{'X-Preview-Id':'preview-'+preview[1]+'-'+(url.searchParams.get('preset_id') || 'selected')},
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100"><rect width="300" height="100" fill="white"/></svg>'});
      const print = path.match(/^\/api\/v1\/label-printer\/spool\/(\d+)\/print$/);
      if (print && req.method() === 'POST') {
        const id = Number(print[1]);
        jobs.push({id, config:req.postDataJSON(), preview:req.headers()['x-preview-id'],
          preset:url.searchParams.get('preset_id')});
        if (id === holdId) {
          printStarted();
          await new Promise(resolve => { releasePrint = resolve; });
        }
        if (id === failId) return route.fulfill({status:502,json:{detail:{code:'timeout',uncertain:true}}});
        return route.fulfill({json:{confirmed:false,counter_before:10,counter_after:11}});
      }
      if (path === '/api/v1/label-printer/access') return route.fulfill({json:{identities:[],templates:[],grants:[]}});
      if (path.startsWith('/api/v1/label-printer/preview/')) return route.fulfill({
        contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100"/>'});
      throw Error('Unexpected request '+req.method()+' '+path);
    });
    const first = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/spools');
    await page.goto('http://test.local/');
    const initial = new URL((await first).url()).searchParams;
    assert.equal(initial.get('page'),'1');
    assert.equal(initial.get('page_size'),'10');
    assert.equal(initial.get('sort_by'),'created_at');
    assert.equal(initial.get('sort_order'),'desc');
    assert.equal(initial.get('include_archived'),'false');
    const frame = page.frameLocator('iframe'), el = id => frame.locator('#'+id);
    const checks = el('quickList').locator('input[type=checkbox]');
    await checks.last().waitFor({state:'visible'});
    assert.equal(await checks.count(),10);
    assert.equal(await checks.first().isChecked(),false);
    assert.equal(await el('quickPrint').isDisabled(),true);
    assert.equal(await el('quickPreviews').locator('img').count(),0);
    assert.equal(await el('setup').isVisible(),false);
    assert.deepEqual(jobs,[]);

    await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/spools' && new URL(r.url()).searchParams.get('page') === '2'),
      el('quickMore').click(),
    ]);
    await checks.nth(11).waitFor({state:'visible'});
    assert.equal(await checks.count(),12);

    async function search(term) {
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/spools'
        && new URL(r.url()).searchParams.get('search')?.toLowerCase().replace(/^#/, '') === term.toLowerCase().replace(/^#/, ''));
      await el('quickSearch').fill(term);
      await response;
    }
    await checks.first().check();
    await el('quickPreviews').locator('img').first().waitFor({state:'visible'});
    assert.equal(await el('quickPreviews').locator('img').count(),1);
    await search('#103');
    await frame.getByText('#103', {exact:false}).first().waitFor();
    await checks.first().waitFor({state:'visible'});
    assert.equal(await checks.first().isChecked(),false);
    assert.equal(await el('quickPreviews').locator('img').count(),0);
    assert.equal(await el('quickPrint').isDisabled(),true);
    await search('Orange');
    await frame.getByText('Orange', {exact:false}).first().waitFor();
    await search('nothing-matches');
    await el('quickResult').waitFor({state:'visible'});
    await checks.first().waitFor({state:'detached'});
    assert.equal(await checks.count(),0);
    assert.deepEqual(jobs,[]);

    await search('Blue');
    await checks.nth(1).waitFor({state:'visible'});
    const preview1 = page.waitForResponse(r => r.url().includes('/spool/112/preview'));
    await checks.nth(0).check();
    await preview1;
    await el('quickPreviews').locator('img').first().waitFor({state:'visible'});
    await Promise.all([
      page.waitForResponse(r => r.url().includes('/spool/111/preview')),
      checks.nth(1).check(),
    ]);
    await el('quickPreviews').locator('img').nth(1).waitFor({state:'visible'});
    await Promise.all([
      ...[112,111].map(id => page.waitForResponse(r => r.url().includes('/spool/'+id+'/preview')
        && new URL(r.url()).searchParams.get('preset_id') === '13')),
      el('quickPreset').selectOption('13'),
    ]);
    assert.deepEqual(jobs,[]);
    await checks.nth(2).check();
    await el('quickPreviews').locator('img').nth(2).waitFor({state:'visible'});
    holdId = 112;
    failId = 111;
    const started = new Promise(resolve => { printStarted = resolve; });
    await el('quickPrint').click();
    await started;
    assert.equal(await el('quickPrint').isDisabled(),true);
    await Promise.all([
      page.waitForResponse(r => r.url().includes('/spool/111/print') && r.request().method() === 'POST'),
      Promise.resolve().then(() => releasePrint()),
    ]);
    await frame.locator('#quickResult.error').waitFor();
    assert.equal(await checks.first().isChecked(), false);
    assert.equal(await checks.nth(1).isChecked(), false);
    assert.equal(await checks.nth(2).isChecked(), true);
    assert.deepEqual(jobs.map(j => j.id),[112,111]);
    for (const job of jobs) {
      assert.equal(job.preset,'13');
      assert.equal(job.preview,'preview-'+job.id+'-13');
      assert.equal(job.config.roll,'DK-22205');
    }
    await el('openSettings').click();
    await el('setup').waitFor({state:'visible'});
    await el('openQuick').click();
    await checks.first().waitFor({state:'visible'});
    assert.equal(await el('quickSearch').inputValue(), '');
    assert.equal(await el('quickPreset').inputValue(), '12');
    assert.equal(await el('quickPrint').isDisabled(), true);
    for (const width of [375,1200]) {
      await page.setViewportSize({width,height:800});
      assert(await el('quick').evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    }
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('Quick printer iframe passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
