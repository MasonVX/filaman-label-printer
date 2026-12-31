// Exercise the same iframe policy as FilaMan plugin-view. No printer or live server.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:390,height:800}});
    page.setDefaultTimeout(4000);
    const jobs = [], errors = [], batches = [];
    const accessRequests = [];
    const access = {
      identities:[{id:'device:1',name:'Scanner <one>'},{id:'user:2',name:'User two'}],
      templates:[{id:'default',name:'Default'},{id:'preset:7',name:'Blue'}],
      grants:[{identity:'user:2',template_ids:['default'],default_template_id:'default',editable:false}]
    };
    let blocked = true, dymoIdle = false, saves = 0, rejectSave = false, config = {model:"ql720nw",ip:"192.168.10.8",port:9100,roll:"DK-22205",snmp:true};
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (/confirm|allow-modals/.test(m.text())) errors.push(m.text()); });
    await page.route('**/*', async route => {
      const req = route.request(), path = new URL(req.url()).pathname;
      if (path === '/') return route.fulfill({contentType:'text/html', body:
        '<a href="/host-page">Host page</a><iframe id="plugin-frame" style="width:360px;height:740px" sandbox="allow-same-origin allow-scripts allow-forms allow-popups allow-downloads allow-popups-to-escape-sandbox" src="/plugin-page/label-printer"></iframe>'});
      if (path === '/plugin-fonts.css') return route.fulfill({contentType:'text/css',body:''});
      if (path === '/plugin-page/label-printer') return route.fulfill({path:'label_printer/page.html',contentType:'text/html'});
      if (path === '/api/v1/spools') return route.fulfill({json:{items:[],total:0}});
      if (path.endsWith('/me')) return route.fulfill({json:{language:'de'}});
      if (path.endsWith('/access') && req.method() === 'GET') return route.fulfill({json:access});
      if (path.endsWith('/access') && req.method() === 'PUT') {
        const grant = req.postDataJSON();
        accessRequests.push(['PUT',grant]);
        access.grants.push({...grant,editable:true});
        return route.fulfill({json:{ok:true}});
      }
      if (path.includes('/access/') && req.method() === 'DELETE') {
        const identity = decodeURIComponent(path.split('/').pop());
        accessRequests.push(['DELETE',identity]);
        access.grants = access.grants.filter(g => g.identity !== identity);
        return route.fulfill({json:{ok:true}});
      }
      if (path.endsWith('/ipp/range')) {
        const {start,end,offset} = req.postDataJSON();
        batches.push([start,end,offset]);
        if (offset) await new Promise(resolve => setTimeout(resolve,300));
        return route.fulfill({json:{done:offset+16,printers:offset ? [] : [
          {name:'QL <one>',ip:'192.168.10.11',uri:'ipp://192.168.10.11:631/ipp/print',driver:'ql720nw'}]}});
      }
      if (path.endsWith('/ipp/discover')) return route.fulfill({json:[
        {name:'QL <one>',ip:'192.168.10.11',uri:'ipp://label.local:631/ipp/print'}]});
      if (path.endsWith('/ipp/inspect')) {
        const {address,ip} = req.postDataJSON();
        if (address === '192.168.10.22') return route.fulfill({status:502,json:{detail:{
          code:'ippHttp',uri:'ipp://192.168.10.22:631/ipp/print',reason:'HTTP 404',elapsed_ms:52}}});
        if (address === '192.168.10.21') return route.fulfill({json:{
          ip:address,uri:'ipps://192.168.10.21:631/ipp/print',trust_required:'ippSelfSigned',fingerprint:'ab'.repeat(32)}});
        if (address === 'ipps://192.168.10.21:631/ipp/print') {
          assert.equal(req.postDataJSON().certificate_sha256,'ab'.repeat(32));
          return route.fulfill({json:{ip,uri:address,driver:'ipp',profiles:['A4'],model:'ET-4950',
            attributes:{'printer-state':[3],'printer-resolution-supported':['300 × 300 dpi'],
            'media-ready':[],'media-supported':[],'document-format-supported':['image/pwg-raster']}}});
        }
        if (address === 'ql810.local') return route.fulfill({json:{
          ip:'192.168.10.18',uri:'ipp://ql810.local:631/ipp/print',driver:'ipp',
          profiles:['29x90','38x90','12x12.7','62x100'],roll_range:null,model:'QL-810W',
          loaded_profile:'38x90',loaded_media:['38 × 90 mm'],media_source:'media-col-ready',
          attributes:{'printer-state':[3],'printer-resolution-supported':['300 × 300 dpi'],
            'media-ready':[],'media-supported':[],'document-format-supported':['image/urf']}}});
        if (address === 'continuous.local') return route.fulfill({json:{
          ip:'192.168.10.19',uri:'ipp://continuous.local:631/ipp/print',driver:'ipp',
          profiles:['62x100'],roll_range:{min_width:62,max_width:62,min_length:12,max_length:1000},
          attributes:{'printer-state':[3],'printer-resolution-supported':['300 × 300 dpi'],
            'media-ready':[],'media-supported':[],'document-format-supported':['image/urf']}}});
        if (address === 'laser.local') return route.fulfill({json:{
          ip:'192.168.10.17',uri:'ipp://laser.local:631/ipp/print',driver:'ipp',profiles:['Letter'],ipp_name:'Laser Nord',
          model:'Brother HL-L2350DW',attributes:{'printer-state':[3],
          'printer-resolution-supported':['300 × 300 dpi'],'media-ready':['na_letter_8.5x11in'],
          'media-supported':[],'document-format-supported':['image/pwg-raster']}}});
        return route.fulfill({json:{ip,uri:address,driver:ip ? 'ql720nw' : null,
          model:ip ? 'Brother QL-720NW' : 'Other',attributes:{
            'printer-state':[5],'printer-resolution-supported':['300 × 300 dpi'],
            'media-ready':[],'media-supported':[],'document-format-supported':['application/pdf']}}});
      }
      if (path.endsWith('/config') && req.method() === 'PUT') {
        if (rejectSave) return route.fulfill({status:422,json:{detail:{code:'invalid'}}});
        saves++;
        config = req.postDataJSON();
      }
      if (path.endsWith('/config')) return route.fulfill({json:config});
      if (path.includes('/preview') || path.endsWith('.png')) return route.fulfill({
        contentType:'image/svg+xml', headers:{'X-Preview-Id':'id7'},
        body:'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="62"/>'});
      if (path.endsWith('/status')) {
        const c = req.postDataJSON();
        if (c.roll === 'auto') {
          if (c.ip.endsWith('.17')) return route.fulfill({json:{
            ipp:true, ipp_name:'Laser Nord', model:'Brother HL-L2350DW', ready:true,
            state:3,format:'image/urf',dpi:300,reasons:[],resolved_roll:'Letter',
            diagnostics:{stage:'done',steps:[],target:'test',elapsed_ms:4,print_started:false,
              ipp_identity:{'printer-name':'Laser Nord','printer-make-and-model':'Brother HL-L2350DW'}}}});
          const width = c.ip.endsWith('.19');
          if (width && !c.auto_length) return route.fulfill({status:502,json:{detail:{
            code:'ippAutoLength', status:{width_only:true, loaded_media:['62 mm'],media_source:'SNMP'}}}});
          return route.fulfill({json:{ready:true, resolved_roll: width ? 'roll-62x'+c.auto_length :
            c.ip.endsWith('.18') ? '38x90' : 'Letter'}});
        }
        if (req.postDataJSON().model === '450t') {
          assert.equal(req.postDataJSON().roll,'11354');
          assert.equal(req.postDataJSON().snmp,true);
          assert.equal(req.postDataJSON().raw_only,false);
          const status = {state:dymoIdle ? 3 : 2,
            flags:'',media:'unknown',ready:dymoIdle,
            diagnostics:{stage:'done',steps:[],target:'test',received:148,elapsed_ms:1012,
              snmp_states:dymoIdle ? [2,3] : [2,2,2]}};
          return route.fulfill({json:status});
        }
        return route.fulfill({json:{state:0,head:0,media:'ready',ready:true,sku:'99010',remaining:137}});
      }
      if (path.endsWith('/print')) {
        jobs.push([path, req.postDataJSON().snmp, req.headers()['x-preview-id']]);
        if (req.postDataJSON().model === 'ipp') {
          assert.deepEqual(req.postDataJSON(), {printer_name:'Büro',ipp_name:'Brother HL-L2350DW',ip:'192.168.10.17',model:'ipp',port:631,roll:'auto',preview_roll:'Letter',
            ipp_uri:'ipp://laser.local:631/ipp/print',snmp:false,raw_only:false});
          return route.fulfill({json:{job:117,confirmed:true}});
        }
        if (req.postDataJSON().model === '550t') return route.fulfill({json:{job:112}});
        if (req.postDataJSON().model === '450t') {
          assert.equal(req.postDataJSON().roll,'11354');
          assert.equal(req.postDataJSON().snmp,true);
          assert.equal(req.postDataJSON().raw_only,false);
          return route.fulfill({json:{confirmed:false}});
        }
        if (blocked) return route.fulfill({status:502,json:{detail:{code:'roll_mismatch',diagnostics:{
          stage:'snmp_status',target:'192.168.10.8:161 UDP',steps:[],received:100,stage_ms:8,elapsed_ms:8,print_started:false}}}});
        return route.fulfill({json:{counter_before:398,counter_after:399,confirmed:false}});
      }
      return route.fulfill({json:[]});
    });
    await page.goto('http://192.168.10.5/');
    const f = page.frameLocator('iframe'), el = id => f.locator('#'+id);
    await el('openSettings').click();
    const unloadGuard = () => page.evaluate(() => !window.dispatchEvent(new Event('beforeunload',{cancelable:true})));
    const leave = value => el('leaveDialog').locator('button[value="'+value+'"]').click();
    await el('printerName').fill('Test');
    await el('saveBar').waitFor();
    assert(await unloadGuard());
    await f.locator('nav a.brand').click();
    await leave('cancel');
    await el('printerName').fill('');
    assert.equal(await unloadGuard(),false);
    assert(await el('saveBar').isHidden());
    await el('printerName').fill('Test');
    await page.getByText('Host page').click();
    await leave('cancel');
    assert.equal(await el('printerName').inputValue(),'Test');
    await el('openQuick').click();
    await el('leaveDialog').waitFor();
    await page.keyboard.press('Escape');
    await el('leaveDialog').waitFor({state:'hidden'});
    assert(await el('saveBar').isVisible());
    rejectSave = true;
    await el('openQuick').click();
    await leave('save');
    await el('saveError').getByText(/Eingaben/).waitFor();
    assert.equal(await el('printerName').inputValue(),'Test');
    assert(await el('adminView').isVisible());
    rejectSave = false;
    await el('openQuick').click();
    await leave('discard');
    await el('quick').waitFor();
    await el('openSettings').click();
    assert.equal(await el('printerName').inputValue(),'');
    assert(await el('saveBar').isHidden());
    await el('print').click();
    await el('confirmation').waitFor();
    assert.match(await el('destination').textContent(), /DK-22205/);
    await page.keyboard.press('Escape');
    await el('confirmation').waitFor({state:'hidden'});
    await el('print').click();
    assert.deepEqual(errors, []);
    assert.equal(jobs.length, 0);
    await el('cancelPrint').click();
    assert.equal(jobs.length, 0);
    await el('print').click();
    await el('confirmPrint').click();
    await el('resultTrace').getByText(/Kein Etikett gesendet/).waitFor();
    assert.deepEqual(jobs, [['/api/v1/label-printer/test/print',true,undefined]]);
    blocked = false;
    await el('preview').click();
    await el('print').click();
    await el('confirmPrint').click();
    await f.getByText(/398 → 399/).waitFor();
    assert.equal(jobs.length,2);
    assert(await el('print').isDisabled());
    await el('spool').click();
    await el('spoolId').fill('7');
    await el('preview').click();
    await el('print').click();
    await el('confirmPrint').click();
    await f.getByText(/398 → 399/).waitFor();
    assert.deepEqual(jobs[2], ['/api/v1/label-printer/spool/7/print',true,'id7']);
    assert.equal(jobs.length,3);
    await el('model').selectOption('550t');
    await el('status').click();
    await f.getByText(/SKU 99010.*Restetiketten 137/).waitFor();
    assert(await el('saveBar').isVisible());
    await el('sample').click();
    await el('print').click();
    assert.match(await el('destination').textContent(), /DYMO LabelWriter 550 Turbo/);
    await el('confirmPrint').click();
    await f.getByText(/#112/).waitFor();
    assert.deepEqual(jobs[3], ['/api/v1/label-printer/test/print',false,undefined]);
    await el('spool').click();
    await el('preview').click();
    await el('print').click();
    await el('confirmPrint').click();
    await f.getByText(/#112/).waitFor();
    assert.deepEqual(jobs[4], ['/api/v1/label-printer/spool/7/print',false,'id7']);
    assert.equal(jobs.length,5);
    assert(await el('grantNotice').isHidden());
    await el('accessIdentity').selectOption('device:1');
    await el('accessTemplates').getByLabel('Blue').check();
    await el('accessDefault').selectOption('preset:7');
    await el('saveAccess').click();
    await f.getByText('Freigabe gespeichert.').waitFor();
    assert.deepEqual(accessRequests[0], ['PUT',{
      identity:'device:1',template_ids:['default','preset:7'],default_template_id:'preset:7'
    }]);
    await el('accessIdentity').selectOption('user:2');
    assert(await el('saveAccess').isDisabled());
    await el('accessGrants').locator('.grant').filter({hasText:'Scanner <one>'}).getByRole('button',{name:'Freigabe entziehen'}).click();
    await el('cancelRevoke').click();
    assert.equal(accessRequests.length,1);
    await el('accessGrants').locator('.grant').filter({hasText:'Scanner <one>'}).getByRole('button',{name:'Freigabe entziehen'}).click();
    await el('confirmRevoke').click();
    await f.getByText('Freigabe entzogen.').waitFor();
    assert.deepEqual(accessRequests[1],['DELETE','device:1']);
    access.grants = [];
    await el('refreshAccess').click();
    await el('grantNotice').waitFor();
    await el('saveAccess').click();
    await el('grantNotice').waitFor({state:'hidden'});
    const previousSaves = saves;
    assert(await el('openDiscovery').isHidden());
    await el('model').selectOption('ipp');
    assert.equal(await el('port').inputValue(),'631');
    await el('openDiscovery').click();
    assert.equal(await el('rangeFrom').inputValue(),'192.168.10.1');
    assert.equal(await el('rangeTo').inputValue(),'192.168.10.254');
    assert(await el('ippTools').evaluate(e => e.scrollWidth <= e.clientWidth));
    await el('rangeTo').fill('192.168.11.2');
    await el('discover').click();
    await el('searchStatus').getByText(/256/).waitFor();
    assert.equal(batches.length,0);
    await el('rangeTo').fill('192.168.10.48');
    await el('discover').click();
    await el('searchStatus').getByText(/33 %/).waitFor();
    await el('discover').click();
    await el('searchStatus').getByText(/gestoppt/).waitFor();
    await el('cancelDiscovery').click();
    await el('openDiscovery').click();
    await el('manualIpp').locator('summary').click();
    await el('ippAddress').fill('192.168.10.22');
    await el('inspect').click();
    await el('ippInfo').getByText(/HTTP 404/).waitFor();
    assert.match(await el('ippInfo').textContent(), /192\.168\.10\.22:631\/ipp\/print · HTTP 404 · 52 ms/);
    assert(await el('applyPrinter').isDisabled());
    await el('ippAddress').fill('other.local');
    await el('inspect').click();
    await el('ippInfo').getByText(/Kein passender/).waitFor();
    assert(await el('applyPrinter').isDisabled());
    await el('rangeTo').fill('192.168.10.32');
    await el('discover').click();
    await el('searchStatus').getByText(/auswählen/).waitFor();
    assert.equal(await el('ippResults').locator('button').count(),1);
    assert.deepEqual(batches.map(b => b[2]),[0,16,0,16]);
    await el('ippResults').getByText(/Unterstützt/).click();
    await el('ippInfo').getByText(/Angehalten/).waitFor();
    assert.match(await el('ippInfo').textContent(), /Angehalten/);
    assert.equal(await el('model').inputValue(), 'ipp');
    await el('applyPrinter').click();
    assert.equal(await el('model').inputValue(), 'ql720nw');
    assert.equal(await el('model').locator('option:checked').textContent(),'Brother QL-720NW (RAW)');
    assert.deepEqual(await el('model').locator('option').allTextContents(),
      ['Generisch (IPP/IPPS)','Brother QL-720NW (RAW)','DYMO LabelWriter 550 Turbo (RAW)','DYMO LabelWriter 450 Turbo (RAW + SNMP)']);
    assert.equal(await el('ip').inputValue(), '192.168.10.11');
    assert.equal(await el('port').inputValue(), '9100');
    assert.equal(saves,previousSaves);
    assert.equal(jobs.length,5);
    await el('openDiscovery').click();
    await el('manualIpp').locator('summary').click();
    await el('ippAddress').fill('laser.local');
    await el('inspect').click();
    await el('applyPrinter').click();
    assert.equal(await el('model').inputValue(),'ipp');
    assert.equal(await el('roll').inputValue(),'auto');
    assert.equal(await el('port').inputValue(),'631');
    assert(await el('brotherOptions').isHidden());
    assert.equal(await el('printerName').inputValue(), '');
    assert.equal(await el('printerName').getAttribute('placeholder'), 'Brother HL-L2350DW');
    await el('sample').click();
    await el('print').click();
    await el('destination').getByText(/Brother HL-L2350DW/).waitFor();
    await el('cancelPrint').click();
    await el('status').click();
    await el('connection').getByText(/Brother HL-L2350DW/).waitFor();
    assert.match(await el('connectionTrace').textContent(), /printer-name · Laser Nord/);
    assert.match(await el('connectionTrace').textContent(), /printer-make-and-model · Brother HL-L2350DW/);
    await el('printerName').fill(' Büro ');
    await el('status').click();
    await el('connection').getByText(/Büro/).waitFor();
    await el('sample').click();
    await el('print').click();
    await el('destination').getByText(/Büro/).waitFor();
    await el('confirmPrint').click();
    await f.getByText(/Druck bestätigt #117/).waitFor();
    assert.equal(jobs.length,6);
    await el('openDiscovery').click();
    await el('manualIpp').locator('summary').click();
    await el('ippAddress').fill('192.168.10.21');
    await el('inspect').click();
    await el('trustCertificate').waitFor();
    assert(await el('applyPrinter').isDisabled());
    assert.match(await el('fingerprint').textContent(),/AB:AB:AB/);
    await el('trustCertificate').click();
    await el('applyPrinter').click();
    assert.equal(await el('ippUri').inputValue(),'ipps://192.168.10.21:631/ipp/print');
    await el('pinned').waitFor();
    assert(await el('saveBar').isVisible());
    assert(await el('saveBar').evaluate(e => e.scrollWidth <= e.clientWidth));
    assert.equal(saves,previousSaves);
    const saved = page.waitForRequest(r => r.url().endsWith('/config') && r.method()==='PUT');
    await el('save').click();
    assert.equal((await saved).postDataJSON().certificate_sha256,'ab'.repeat(32));
    assert.equal((await saved).postDataJSON().ipp_name,'ET-4950');
    await el('ip').fill('192.168.10.20');
    assert.equal(await el('printerName').getAttribute('placeholder'),'');
    assert(await el('pinned').isHidden());
    await el('discard').click();
    await el('pinned').waitFor();
    assert.equal(await el('ip').inputValue(),'192.168.10.21');
    await el('printerName').fill('Werkstatt');
    await el('openQuick').click();
    await leave('save');
    await el('quickPrinter').getByText('Werkstatt').waitFor();
    assert(await el('saveBar').isHidden());
    assert.equal(jobs.length,6);
    await el('openSettings').click();
    await el('model').selectOption('450t');
    assert.equal(await el('port').inputValue(),'9100');
    assert(await el('openDiscovery').isHidden());
    assert(await el('brotherOptions').isHidden());
    assert.deepEqual(await el('roll').locator('option').allTextContents(),
      ['11354 · 32 × 57 mm','99010 · 28 × 89 mm','99012 · 36 × 89 mm','99014 · 54 × 101 mm']);
    await el('roll').selectOption('11354');
    await el('status').click();
    await el('connection').getByText(/Unbekannt/).waitFor();
    dymoIdle = true;
    await el('status').click();
    await el('connection').getByText(/Im Leerlauf/).waitFor();
    assert.match(await el('connectionTrace').textContent(),/Unbekannt \(2\) → Im Leerlauf \(3\)/);
    assert.doesNotMatch(await el('connection').textContent(),/Zähler|Restetiketten|SKU/);
    await el('sample').click();
    await el('print').click();
    await el('confirmPrint').click();
    await el('result').getByText(/Ausdruck unbestätigt/).waitFor();
    await el('model').selectOption('ipp');
    await el('openDiscovery').click();
    await el('manualIpp').locator('summary').click();
    await el('ippAddress').fill('ql810.local');
    await el('inspect').click();
    await el('ippInfo').getByText(/image\/urf/).waitFor();
    assert.match(await el('ippInfo').textContent(),/38 × 90 mm · media-col-ready/);
    await el('applyPrinter').click();
    assert.deepEqual(await el('roll').locator('option').allTextContents(),
      ['Automatisch erkennen (empfohlen)','29x90 · 29 × 90 mm','38 × 90 mm','12 × 12.7 mm','62x100 · 62 × 100 mm']);
    assert.equal(await el('roll').inputValue(),'auto');
    await el('autoDetected').getByText(/38 × 90 mm/).waitFor();
    assert(!(await el('ippSnmp').isChecked()));
    await el('ippSnmp').check();
    await el('roll').selectOption('12x12.7');
    assert(await el('saveBar').isVisible());
    await el('openDiscovery').click();
    await el('manualIpp').locator('summary').click();
    await el('ippAddress').fill('continuous.local');
    await el('inspect').click();
    await el('applyPrinter').click();
    await el('autoLength').fill('80.25');
    await el('preview').click();
    await el('autoDetected').getByText(/62 × 80.25 mm/).waitFor();
    await el('roll').selectOption('custom-size');
    await el('rollWidth').fill('62');
    await el('rollLength').fill('80.25');
    await el('rollLength').blur();
    await el('sample').click();
    const dynamicSave = page.waitForRequest(r => r.url().endsWith('/config') && r.method() === 'PUT');
    await el('save').click();
    assert.equal((await dynamicSave).postDataJSON().roll,'roll-62x80.25');
    assert.equal((await dynamicSave).postDataJSON().ipp_snmp,true);
    await el('openQuick').click();
    await el('quickStock').getByText(/62 × 80[.]25 mm/).waitFor();
    await el('openSettings').click();
    await page.reload();
    await el('openSettings').click();
    await el('rollLength').waitFor({state:'visible'});
    assert.equal(await el('roll').inputValue(),'custom-size');
    assert.equal(await el('rollLength').inputValue(),'80.25');
    assert(await el('ippSnmp').isChecked());
    assert.equal(await el('rollWidth').inputValue(),'62');
    assert(await el('saveBar').isHidden());
    await page.route('**/label-printer/config', route => route.fulfill({body:'null',contentType:'application/json'}));
    await page.goto('http://test.local/');
    await el('openSettings').click();
    await el('openDiscovery').click();
    assert.equal(await el('model').inputValue(),'ipp');
    assert.equal(await el('port').inputValue(),'631');
    assert.equal(await el('rangeFrom').inputValue(),'');
    assert.equal(await el('rangeTo').inputValue(),'');
    await el('discover').click();
    await el('ippResults').getByText(/QL <one>/).waitFor();
    assert.equal(batches.length,4);
    await page.keyboard.press('Escape');
    await el('ippTools').waitFor({state:'hidden'});
    assert.deepEqual(errors, []);
    console.log('Plugin frame passed');
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
