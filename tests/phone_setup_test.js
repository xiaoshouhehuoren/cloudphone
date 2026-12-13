'use strict';
// Run with node tests/phone_setup_test.js. No network or browser required.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../host/phone_setup.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const keys = ["model","display","network","region","apps","agent","image","persona","carrier","resolution","density","font","brightness","timeout","rotation","clock","animation","dns",
  'wifi_band','wifi_signal','location','location_access','permissions','launch','theme','auto_time','lock_notifications','app_version'];

class Field {
  options = [];
  selectedIndex = -1;
  text = '';
  classList = {toggle() {}};
  get value() { return this.options.length ? this.options[this.selectedIndex]?.value ?? '' : this.text; }
  set value(value) {
    if (this.options.length) this.selectedIndex = this.options.findIndex(o => o.value === value);
    else this.text = value;
  }
  add(option) { this.options.push(option); }
  replaceChildren() { this.options = []; this.selectedIndex = -1; }
  addEventListener(event, callback) { this[event] = callback; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function fixture() {
  const ids = Array.from(html.matchAll(/\bid="([^"]+)"/g), m => m[1]);
  const fields = Object.fromEntries([...ids,'phone-create','factory-reset','phone-templates'].map(id => [id,new Field()]));
  const ui = key => fields['ps-' + key];
  ui('form').reset = () => { ui('mode').value = 'simple'; };
  const selected = {name:'wx1',container_id:'ab0123456789'};
  const data = {
    board:'G98-001',builtin:'k50模板-v1',baseline:'内置模板说明',
    templates:{'商务':{wifi_band:'second',model:'second',label:'不得继承'},'k50模板-v1':{}},
    slots:[
      {name:'wx1',status:'occupied',profile:{label:'客服'},persona:{generation:3,city:'杭州',model:'K50',operator:'移动',runtime:'运行型号',created:'创建时间',wifi:'无线网络',radio:'通信状态',apps:'应用版本',check:'存在差异'}},
      {name:'wx2',status:'blocked',reason:'维护中'},
      {name:'wx3',status:'empty'}
    ],
    choices:Object.fromEntries(keys.map(k => [k,{first:'默认',second:'其他'}]))
  };
  const calls = [], refreshes = [];
  const confirmations=[];
  const window = {confirm:text=>{confirmations.push(text);return data.approve;},phoneSelection:()=>selected, phoneRefresh:()=>refreshes.push(true)};
  const fetch = async (url, options) => {
    calls.push({url,options});
    if(url==='/api/phone-templates'){
      if(data.failure) return {ok:false,json:async()=>({error:data.failure})};
      const payload=JSON.parse(options.body), templates={...data.templates};
      if(payload.action==='save') templates[payload.title]=payload.profile;
      else delete templates[payload.title];
      return {ok:true,json:async()=>({ok:true,templates})};
    }
    return {ok:true, json:async()=>options.method ? {ok:true} : data};
  };
  class Option { constructor(text,value) { Object.assign(this,{text,value}); } }
  new Function('document','window','fetch','Option',script)(
    {getElementById:id=>fields[id]},window,fetch,Option);
  const submit = value => {
    ui('confirm').value = value;
    ui('confirm').oninput();
    return ui('form').onsubmit({preventDefault(){}});
  };
  return {ui,selected,data,calls,refreshes,submit,confirmations,
    open:mode=>fields[mode==='templates'?'phone-templates':mode==='create'?'phone-create':'factory-reset'].click()};
}

for (const mode of ['create','simple','deep']) {
  test(mode + ' sends exactly one confirmed request with the expected profile', async () => {
    const {ui,calls,open,submit,selected,refreshes} = fixture();
    await open(mode);
    assert.equal(calls[0].url,'/api/phone-setup');
    const name = mode==='create' ? 'wx3' : selected.name;
    assert.equal(ui('slot').value,name);
    assert.equal(ui('slot-wrap').hidden,mode!=='create');
    if(mode!=='create') assert.match(ui('locked').textContent,/wx1.*ab0123456789/);
    if (mode!=='create') assert.match(ui('summary').textContent,/第 3 代.*K50.*杭州.*移动/);
    if (mode==='deep') {
      ui('mode').value = 'deep';
      ui('mode').onchange();
    }
    assert.equal(ui('templates').hidden,mode==='simple');
    const profile = {};
    if (mode!=='simple') {
      for (const key of keys) {
        if(ui(key)) assert.equal(ui(key).value,'first');
        profile[key]='first';
      }
      ui('label').value='  测试  ';
      profile.label='测试';
      ui('model').value=profile.model='second';
    }
    await submit('wrong');
    assert.equal(calls.length,1);
    await Promise.all([submit(name),submit(name)]);
    assert.equal(calls.length,2);
    const {url,options} = calls[1];
    assert.equal(url,'/api/reset');
    assert.equal(options.method,'POST');
    assert.equal(options.headers['X-G98-Reset'],'confirm');
    assert.equal(options.headers['Content-Type'],'application/json');
    assert.deepEqual(JSON.parse(options.body),{mode,name,confirm:name,code:mode==='create'?'':selected.container_id,profile});
    assert.equal(refreshes.length,1);
    assert.equal(ui('dialog').open,false);
  });
}

test('template-only mode can edit with no slots and a blocked gateway, never submit an operation',async()=>{
  const {ui,data,calls,submit,open,refreshes}=fixture();
  data.blocked='网关不可用'; data.slots=[];
  data.templates[data.builtin].theme='second';
  await open('templates');
  for(const key of ['targets','slot-wrap','locked','mode-label','label-wrap','profile','summary','confirm-wrap','submit','note']) assert.equal(ui(key).hidden,true,key);
  assert.equal(ui('note').textContent,'');
  assert.equal(ui('template').value,data.builtin);
  assert.equal(ui('theme').value,'second');
  assert.equal(ui('baseline').textContent,data.baseline);
  assert.equal(ui('advanced').open,true);
  await submit('');
  await ui('delete').onclick();
  assert.equal(calls.length,1);
  ui('template-title').value='  护眼  ';
  ui('lock_notifications').value='second';
  await Promise.all([ui('save').onclick(),ui('save').onclick()]);
  assert.equal(calls.length,2);
  const {url,options}=calls[1];
  assert.equal(url,'/api/phone-templates');
  assert.equal(options.method,'POST');
  assert.deepEqual(options.headers,{'X-G98-Reset':'confirm','Content-Type':'application/json'});
  const profile=Object.fromEntries(keys.map(k=>[k,['theme','lock_notifications'].includes(k)?'second':'first']));
  assert.deepEqual(JSON.parse(options.body),{action:'save',title:'护眼',profile});
  assert.equal(ui('template').value,'护眼');
  assert.equal(ui('dialog').open,true);
  assert.equal(refreshes.length,0);
});

for(const mode of ['create','deep']){
  test(mode+' loads, edits and saves a template without name or slot changes',async()=>{
    const {ui,calls,open,submit,data}=fixture();
    await open(mode);
    if(mode==='deep'){
      const p=data.slots[0].persona;
      for(const key of ['runtime','created','wifi','radio','apps','check']) assert.equal(ui(key==='apps'?'apps-summary':key).textContent,p[key]);
      ui('mode').value='deep';ui('mode').onchange();
    }
    const name=ui('slot').value, locked=ui('locked').textContent;
    ui('label').value='本机名称';
    ui('template').value='商务';ui('template').onchange();
    assert.equal(ui('wifi_band').value,'second');
    ui('wifi_band').value='first';ui('load').onclick();
    assert.equal(ui('wifi_band').value,'second');
    for(const key of keys.slice(-10)) ui(key).value='second';
    ui('template-title').value='另存测试';
    await ui('save').onclick();
    assert.equal(ui('slot').value,name);assert.equal(ui('locked').textContent,locked);
    assert.equal(ui('label').value,'本机名称');
    const saved=JSON.parse(calls[1].options.body).profile;
    assert.ok(!('label' in saved));
    for(const key of keys.slice(-10)) assert.equal(saved[key],'second');
    await submit(name);
    assert.equal(calls[2].url,'/api/reset');
    assert.deepEqual(JSON.parse(calls[2].options.body).profile,{...saved,label:'本机名称'});
  });
}

test('protected builtin and custom deletion confirmation, cancel and delete',async()=>{
  const {ui,open,data,calls,confirmations}=fixture();
  await open('templates');
  for(const title of ['',data.builtin,'商务']){ui('template-title').value=title;await ui('save').onclick();}
  assert.equal(ui('delete').hidden,true);
  await ui('delete').onclick();assert.equal(confirmations.length,0);
  ui('template').value='商务';ui('template').onchange();
  assert.equal(ui('delete').hidden,false);
  await ui('delete').onclick();assert.equal(calls.length,1);
  assert.match(confirmations[0],/商务/);
  data.approve=true;
  await ui('delete').onclick();
  assert.deepEqual(JSON.parse(calls[1].options.body),{action:'delete',title:'商务'});
  assert.equal(calls[1].options.headers['X-G98-Reset'],'confirm');
  assert.equal(ui('template').value,data.builtin);
  assert.equal(ui('template').options.length,1);
});

test('blocked reset still allows saving and server rejection keeps edits',async()=>{
  const {ui,open,data,calls,submit}=fixture();
  data.blocked='网关不可用'; data.failure='模板数量已达上限';
  await open('deep');ui('mode').value='deep';ui('mode').onchange();
  ui('location_access').value='second';ui('template-title').value='保存测试';
  await ui('save').onclick();
  assert.equal(ui('status').textContent,data.failure);
  assert.equal(ui('location_access').value,'second');
  data.failure='';await ui('save').onclick();
  await submit('wx1');assert.equal(calls.length,3);
  assert.ok(calls.slice(1).every(c=>c.url==='/api/phone-templates'));
});

test('a reset cannot be redirected via the hidden slot control', async () => {
  const {data,ui,calls,submit,open} = fixture();
  data.slots[1].status='occupied';
  await open('simple');
  ui('slot').value='wx2';
  await submit('wx2');
  assert.equal(calls.length,1);
});

test('all occupied allows browsing but never creating', async () => {
  const {data,ui,calls,submit,open} = fixture();
  data.slots.forEach(slot => slot.status='occupied');
  await open('create');
  assert.equal(ui('templates').hidden,false);
  assert.equal(ui('body').hidden,false);
  assert.equal(ui('submit').disabled,true);
  await submit('wx1');
  assert.equal(calls.length,1);
});

test('blocked slot and missing template choices prevent submission', async () => {
  const {data,ui,calls,submit,open} = fixture();
  await open('create');
  ui('slot').value='wx2';
  ui('slot').onchange();
  await submit('wx2');
  assert.equal(calls.length,1);
  ui('close').onclick();
  data.choices.apps={};
  await open('create');
  await submit('wx3');
  assert.equal(calls.length,2);
});

test('a replacement container in the same slot cannot receive the old request', async () => {
  const {selected,calls,submit,open} = fixture();
  await open('simple');
  selected.container_id='cc1234567890';
  await submit('wx1');
  assert.equal(calls.length,1);
});
