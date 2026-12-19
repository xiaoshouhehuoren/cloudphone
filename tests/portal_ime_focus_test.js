'use strict';
// Run with: node tests/portal_ime_focus_test.js
// Offline regression checks for portal IME state vs. the host input field.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../deploy/portal.html'), 'utf8');
const start = source.indexOf('<script>');
const end = source.lastIndexOf('</script>');
assert.ok(start >= 0 && end > start, 'missing portal inline script');
const script = source.slice(start + 8, end);

function extractFunction(name) {
  const signature = `function ${name}(`;
  const start = script.indexOf(signature);
  assert.ok(start >= 0, `missing function ${name}`);
  const open = script.indexOf('{', start + signature.length);
  let depth = 0, quote = '', lineComment = false, blockComment = false;
  for (let i = open; i < script.length; i++) {
    const c = script[i], next = script[i + 1];
    if (lineComment) { if (c === '\n') lineComment = false; continue; }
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

function classListMock() {
  const classes = new Set();
  return {
    classes,
    add(n) { classes.add(n); },
    remove(n) { classes.delete(n); },
    toggle(n, on) {
      if (on === undefined) on = !classes.has(n);
      if (on) classes.add(n); else classes.delete(n);
      return on;
    },
    contains(n) { return classes.has(n); }
  };
}

function makePortal() {
  const events = {focus: 0, blur: 0, show: 0};
  const body = {classList: classListMock()};
  const kbar = {classList: classListMock()};
  const kinp = {value: '', inputMode: '', placeholder: '', focus() { events.focus++; }, blur() { events.blur++; }};
  const imePill = {classList: classListMock(), onclick: null};
  const window = {innerHeight: 800, visualViewport: {height: 800, offsetTop: 0, addEventListener() {}}};
  const navigator = {virtualKeyboard: {show() { events.show++; }}};
  const rootStyle = new Map();
  const document = {body, documentElement: {style: {setProperty(name, value) { rootStyle.set(name, value); }}}, activeElement: null};
  const build = new Function('document', 'window', 'navigator', 'imePill', 'kbar', 'kinp', 'clearTimeout', 'setTimeout', 'requestAnimationFrame', 'clampCamPos', `
    let isFull = false;
    let baseViewportH = 800;
    ${extractFunction('inputModeFromAndroid')}
    ${extractFunction('focusRealKeyboard')}
    ${extractFunction('handleCloudIme')}
    ${extractFunction('syncKeyboardInset')}
    return {focusRealKeyboard, handleCloudIme, inputModeFromAndroid, syncKeyboardInset};
  `);
  const api = build(document, window, navigator, imePill, kbar, kinp, () => {}, () => 0, fn => fn(), () => {});
  return {api, events, body, kbar, kinp, imePill, document, window, rootStyle};
}

test('portal script parses', () => assert.doesNotThrow(() => new Function(script)));

test('cloud IME notifications never focus, blur or raise the host keyboard', () => {
  const p = makePortal();
  p.api.handleCloudIme({editing: true, input_type: 3});
  assert.equal(p.events.focus, 0);
  assert.equal(p.events.blur, 0);
  assert.equal(p.events.show, 0);
  assert.equal(p.kinp.inputMode, '');
  assert.ok(p.kbar.classList.contains('ime-active'));
  assert.equal(p.kinp.placeholder, '云手机输入框已聚焦，直接打字…');
  p.api.handleCloudIme({editing: false, input_type: 0});
  assert.equal(p.events.focus, 0);
  assert.equal(p.events.blur, 0);
  assert.equal(p.events.show, 0);
  assert.ok(!p.kbar.classList.contains('ime-active'));
});

test('an explicit host keyboard button still maps input mode and focuses', () => {
  const p = makePortal();
  p.api.handleCloudIme({editing: true, input_type: 2});
  p.api.focusRealKeyboard();
  assert.equal(p.events.focus, 1);
  assert.equal(p.events.show, 1);
  assert.equal(p.kinp.inputMode, 'numeric');
  assert.equal(p.events.blur, 0);
});

test('IME status CSS does not imply focus: only kinp:focus colors the field', () => {
  assert.match(source, /#kinp:focus\{border-color:#2a9d5c\}/);
  assert.ok(!/#kinp:focus,#kbar\.ime-active #kinp/.test(source));
  assert.ok(/<button id="imePill" type="button">⌨ 需要本机输入法？点此唤起<\/button>/.test(source));
});

test('keyboard inset follows viewport height without jumping on pan offset', () => {
  const p = makePortal();
  p.window.innerHeight = 800;
  p.window.visualViewport.height = 500;
  p.window.visualViewport.offsetTop = 0;
  p.api.syncKeyboardInset();
  assert.equal(p.rootStyle.get('--kb'), '300px');

  // Safari may pan the visual viewport when focusing the host input; this is
  // not extra keyboard height and must not change the stage size.
  p.window.visualViewport.offsetTop = 120;
  p.api.syncKeyboardInset();
  assert.equal(p.rootStyle.get('--kb'), '300px');

  // Some browsers shrink innerHeight together with vv.height. The pre-keyboard
  // baseline must still control the inset instead of collapsing --kb.
  p.window.innerHeight = 600;
  p.api.syncKeyboardInset();
  assert.equal(p.rootStyle.get('--kb'), '300px');

  // A real rotation to a taller viewport updates the baseline.
  p.window.innerHeight = 900;
  p.window.visualViewport.height = 900;
  p.api.syncKeyboardInset();
  assert.equal(p.rootStyle.get('--kb'), '0px');
});
