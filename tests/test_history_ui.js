// Run with node; synthetic DOM and history rows only.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
class Element {
  constructor() { this.children = []; this.events = {}; this.value = ''; this.textContent = ''; }
  replaceChildren() { this.children = []; }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.children.push(node); }
  addEventListener(type, handler) { this.events[type] = handler; }
}
const elements = Object.fromEntries(['history-list', 'history-message', 'history-search', 'history-open'].map(id => [id, new Element()]));
const context = { document: { getElementById: id => elements[id], createElement: () => new Element() } };
vm.runInNewContext(fs.readFileSync('media_review/web/history.js', 'utf8'), context);
const rows = [{title: '논문 제목', source_name: 'Original.PDF', mode: 'precise', backend: 'cross', status: 'done', date: '2026-10-28T19:23:47+09:00', findings: 2, available: true}];
context.History.init(() => Promise.resolve(rows), () => {}, () => {});
elements['history-open'].events.click();
setImmediate(() => {
  const list = elements['history-list'];
  assert.match(list.children[0].children[1].textContent, /\d{4}-\d{2}-\d{2} \d{2}:\d{2} · 정밀 · 두 AI 함께 · 완료/);
  for (const query of ['original.pdf', 'PRECISE', '두 AI 함께', '정밀']) {
    elements['history-search'].value = query;
    elements['history-search'].events.input();
    assert.strictEqual(list.children.length, 1, query);
  }
  elements['history-search'].value = 'missing';
  elements['history-search'].events.input();
  assert.strictEqual(list.children.length, 0);
});
