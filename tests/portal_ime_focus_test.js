'use strict';
// Run with: node tests/portal_ime_focus_test.js
// Offline regression checks: portal delegates all text input to in-screen Sogou IME.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../deploy/portal.html'), 'utf8');
const start = source.indexOf('<script>');
const end = source.lastIndexOf('</script>');
assert.ok(start >= 0 && end > start, 'missing portal inline script');
const script = source.slice(start + 8, end);

test('portal script parses', () => assert.doesNotThrow(() => new Function(script)));

test('external host input bar, IME pill, and keyboard passthrough are removed', () => {
  assert.ok(!/id="kbar"/.test(source), 'kbar should be removed');
  assert.ok(!/id="kinp"/.test(source), 'kinp should be removed');
  assert.ok(!/id="imePill"/.test(source), 'imePill should be removed');
  assert.ok(!/id="fsKb"/.test(source), 'fsKb should be removed');
  assert.ok(!/\/api\/text/.test(script), 'portal should not post to /api/text');
  assert.ok(!/virtualKeyboard/.test(script), 'portal should not raise host virtual keyboard');
});

test('touch and nav keys remain wired', () => {
  assert.match(script, /bindTouch\(scrv\)/);
  assert.match(script, /sendNavKey\(4\)/);
  assert.match(script, /sendNavKey\(3\)/);
});
