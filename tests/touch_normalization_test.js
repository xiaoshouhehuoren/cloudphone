'use strict';
// Run with: node tests/touch_normalization_test.js
// Offline regression checks for desktop + /m touch coordinate normalization.
// No browser, board, or network is required.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(
  path.join(__dirname, '../host/console3.board.py'), 'utf8');

function htmlLiteral(name) {
  const marker = `\n${name} = r"""`;
  let start = source.indexOf(marker);
  let prefix = marker.length;
  if (start < 0) {
    const plain = `\n${name} = """`;
    start = source.indexOf(plain);
    prefix = plain.length;
  }
  assert.ok(start >= 0, `missing ${name} literal`);
  const begin = start + prefix;
  const end = source.indexOf('"""', begin);
  assert.ok(end > begin, `unterminated ${name} literal`);
  return source.slice(begin, end);
}

function inlineScript(html) {
  // PAGE and MPAGE each contain one inline <script> block.
  const start = html.indexOf('<script>');
  const end = html.lastIndexOf('</script>');
  assert.ok(start >= 0 && end > start, 'missing inline script');
  return html.slice(start + '<script>'.length, end);
}

// Extract a named top-level function without executing the rest of the page.
// The touched functions contain comments and string literals but no regex
// literals, so a small quote/comment-aware brace matcher is sufficient.
function extractFunction(script, name) {
  const signature = `function ${name}(`;
  const start = script.indexOf(signature);
  assert.ok(start >= 0, `missing function ${name}`);
  const open = script.indexOf('{', start + signature.length);
  assert.ok(open >= 0, `missing body for ${name}`);
  let depth = 0;
  let quote = '';
  let lineComment = false;
  let blockComment = false;
  for (let i = open; i < script.length; i++) {
    const c = script[i], next = script[i + 1];
    if (lineComment) {
      if (c === '\n') lineComment = false;
      continue;
    }
    if (blockComment) {
      if (c === '*' && next === '/') { blockComment = false; i++; }
      continue;
    }
    if (quote) {
      if (c === '\\') { i++; continue; }
      if (c === quote) quote = '';
      continue;
    }
    if (c === '/' && next === '/') { lineComment = true; i++; continue; }
    if (c === '/' && next === '*') { blockComment = true; i++; continue; }
    if (c === '"' || c === "'" || c === '`') { quote = c; continue; }
    if (c === '{') depth++;
    else if (c === '}' && --depth === 0) return script.slice(start, i + 1);
  }
  throw new Error(`unterminated function ${name}`);
}

const mainHtml = htmlLiteral('PAGE');
const mobileHtml = htmlLiteral('MPAGE');
const mainScript = inlineScript(mainHtml);
const mobileScript = inlineScript(mobileHtml);

function makeMain(fetchImpl, S, screen) {
  // Only the pure view/normalization helpers are evaluated; page side effects
  // such as opening WebSockets and timers are deliberately left out.
  const build = new Function('el', 'S', 'getComputedStyle', 'fetch', `
    var G98VIEW = {name:null, rot:0, w:0, h:0};
    var G98VIEW_SEQ = 0;
    ${extractFunction(mainScript, 'g98ViewFor')}
    ${extractFunction(mainScript, 'g98RefreshView')}
    ${extractFunction(mainScript, 'g98ScreenNorm')}
    return {
      norm: g98ScreenNorm,
      viewFor: g98ViewFor,
      refresh: g98RefreshView,
      view: function(){ return G98VIEW; },
      setView: function(v){ G98VIEW = v; }
    };
  `);
  return build(id => {
    assert.equal(id, 'screen');
    return screen;
  }, S, () => screen.style, fetchImpl);
}

function makeMobile(V) {
  const build = new Function('V', 'getComputedStyle', `
    var SCREENVIEW = {w:0, h:0, rot:0};
    ${extractFunction(mobileScript, 'norm')}
    return {
      norm: norm,
      setView: function(v){ SCREENVIEW = v; },
      view: function(){ return SCREENVIEW; }
    };
  `);
  return build(V, () => V.style);
}

function fakeScreen(rect, style, naturalWidth = 0, naturalHeight = 0) {
  return {
    naturalWidth, naturalHeight, style,
    getBoundingClientRect() { return rect; }
  };
}

function plainStyle(border = 0, padding = 0) {
  return {
    borderLeftWidth: `${border}px`, borderRightWidth: `${border}px`,
    borderTopWidth: `${border}px`, borderBottomWidth: `${border}px`,
    paddingLeft: `${padding}px`, paddingRight: `${padding}px`,
    paddingTop: `${padding}px`, paddingBottom: `${padding}px`
  };
}

function near(actual, expected, message) {
  assert.ok(Math.abs(actual - expected) < 1e-9,
    `${message || 'value'}: got ${actual}, want ${expected}`);
}

test('both embedded page scripts parse and carry the touch guards', () => {
  assert.doesNotThrow(() => new Function(mainScript));
  assert.doesNotThrow(() => new Function(mobileScript));
  assert.match(mainHtml, /\.scrinner\{[^}]*touch-action:none/);
  assert.ok(mainScript.includes('/api/display?name='));
  assert.ok(mobileScript.includes('/api/display?name='));
  // Main: do not lose the first down or substitute the start point on cancel.
  assert.ok(mainScript.includes("tch('d', {fx:d.fx, fy:d.fy})"));
  assert.ok(mainScript.includes("tch('u', {fx:st.lx, fy:st.ly})"));
  assert.ok(mainScript.includes('if(!d.sent){'));
  // Mobile: cancel releases at the last sent position.
  assert.ok(mobileScript.includes('sendInput(\'u\',st.lastP.fx,st.lastP.fy)'));
});

test('desktop portrait contain box: center/quarter points and outside', () => {
  const style = plainStyle();
  const screen = fakeScreen(
    {left:50, top:60, width:300, height:600}, style, 1080, 2400);
  const S = {sel:'wx1'};
  const main = makeMain(null, S, screen);
  assert.deepEqual(main.norm({clientX:200, clientY:360}), {fx:0.5, fy:0.5});
  const p = main.norm({clientX:132.5, clientY:510});
  near(p.fx, 0.25, 'portrait fx');
  near(p.fy, 0.75, 'portrait fy');
  assert.ok(main.norm({clientX:60, clientY:360}).fx < 0);
  assert.ok(main.norm({clientX:200, clientY:55}).fy < 0);
});

test('desktop landscape uses logical display aspect, not portrait video size', () => {
  // Geometry measured on the real 1600x1000 browser during the wx2 rotation
  // test. The computed borders are 1px; the RTC video is still portrait.
  const style = plainStyle(1);
  const rect = {left:639.734375, top:168.390625, width:292.546875, height:667.234375};
  const screen = fakeScreen(rect, style, 2400, 1080);
  const S = {sel:'wx2'};
  const main = makeMain(null, S, screen);
  main.setView({name:'wx2', rot:90, w:2400, h:1080});
  near(main.norm({clientX:640.734375, clientY:436.634765625}).fx, 0, 'left edge');
  const p = main.norm({clientX:698.84375, clientY:541.231640625});
  near(p.fx, 0.2, 'landscape fx');
  near(p.fy, 0.8, 'landscape fy');
  // A point in the big black bands above/below the wide frame is rejected.
  assert.ok(main.norm({clientX:786, clientY:300}).fy < 0);
  assert.ok(main.norm({clientX:786, clientY:650}).fy > 1);
});

test('desktop view fallback: stale name uses natural size, then defaults', () => {
  const style = plainStyle();
  const screen = fakeScreen(
    {left:0, top:0, width:300, height:600}, style, 1080, 2400);
  const S = {sel:'wx3'};
  const main = makeMain(null, S, screen);
  main.setView({name:'wx2', rot:90, w:2400, h:1080});
  const v = main.viewFor('wx3');
  assert.equal(v.w, 1080);
  assert.equal(v.h, 2400);
  const p = main.norm({clientX:150, clientY:300});
  near(p.fx, 0.5, 'fallback fx');
  near(p.fy, 0.5, 'fallback fy');
  const empty = fakeScreen(
    {left:0, top:0, width:300, height:600}, style, 0, 0);
  const fallback = makeMain(null, S, empty);
  const d = fallback.viewFor('wx3');
  assert.equal(d.w, 1080);
  assert.equal(d.h, 2400);
});

test('a late /api/display reply cannot overwrite the newly selected view', async () => {
  const pending = new Map();
  const fetchImpl = url => new Promise(resolve => pending.set(url, resolve));
  const screen = fakeScreen(
    {left:0, top:0, width:430, height:864}, plainStyle(), 1080, 2400);
  const S = {sel:'wx2'};
  const main = makeMain(fetchImpl, S, screen);
  const oldRequest = main.refresh('wx2');
  S.sel = 'wx3';
  const newRequest = main.refresh('wx3');
  pending.get('/api/display?name=wx3')({
    json: async () => ({ok:true, rotation:0, view_w:1080, view_h:2400})
  });
  await newRequest;
  assert.deepEqual(main.viewFor('wx3'), {name:'wx3', rot:0, w:1080, h:2400});
  pending.get('/api/display?name=wx2')({
    json: async () => ({ok:true, rotation:90, view_w:2400, view_h:1080})
  });
  await oldRequest;
  assert.deepEqual(main.viewFor('wx3'), {name:'wx3', rot:0, w:1080, h:2400});
});

test('mobile landscape normalizes the contain box and clamps only drags', () => {
  const rect = {left:0, top:0, width:430, height:864};
  const V = {
    rect, style: plainStyle(), videoWidth: 480, videoHeight: 1066,
    getBoundingClientRect() { return this.rect; }
  };
  const mobile = makeMobile(V);
  mobile.setView({w:2400, h:1080, rot:90});
  near(mobile.norm({clientX:215, clientY:432}, false).fx, 0.5, 'center fx');
  near(mobile.norm({clientX:215, clientY:432}, false).fy, 0.5, 'center fy');
  const p = mobile.norm({clientX:86, clientY:490.05}, false);
  near(p.fx, 0.2, 'landscape fx');
  near(p.fy, 0.8, 'landscape fy');
  // The top/bottom black bands must not start a gesture, but an in-flight drag
  // that leaves the content box is clamped to the nearest edge.
  assert.equal(mobile.norm({clientX:215, clientY:300}, false), null);
  assert.deepEqual(mobile.norm({clientX:215, clientY:300}, true), {fx:0.5, fy:0});
  assert.deepEqual(mobile.norm({clientX:900, clientY:600}, true), {fx:1, fy:1});
});

test('mobile falls back to RTC video dimensions before the first display reply', () => {
  const V = {
    rect: {left:0, top:0, width:430, height:864}, style: plainStyle(),
    videoWidth: 480, videoHeight: 1066,
    getBoundingClientRect() { return this.rect; }
  };
  const mobile = makeMobile(V);
  mobile.setView({w:0, h:0, rot:0});
  const p = mobile.norm({clientX:215, clientY:432}, false);
  near(p.fx, 0.5, 'fallback center fx');
  near(p.fy, 0.5, 'fallback center fy');
});
