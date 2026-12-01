const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.textContent = ''; this.value = ''; }
  appendChild(node) { this.children.push(node); return node; }
  setAttribute(key, value) { this.attrs[key] = value; }
  addEventListener() {}
}
const judged = new Element("p");
const document = {getElementById: id => id === "judged" ? judged : null, querySelector: () => null, createElement: tag => new Element(tag), createTextNode: text => ({textContent: text})};
const context = {document, setTimeout, clearTimeout, console};
const src = fs.readFileSync('media_review/web/app.js', 'utf8').replace(/  init\(\);\s*\}\)\(\);\s*$/,  '  globalThis.hooks = {summaryOf, detailNode, renderMarkdown, renderJudged, state};\n})();');
vm.runInNewContext(src, context);
const row = {id:'aaaaaaaaaaaa', severity:'minor', evidence_kind:'omission', claim:'Finding [p.4]', evidence_quote:'Checked [p.4]', searched_sections:[{section:'Methods',pages:[4,8]},{section:'Results',pages:[9]}], user_reaction:{}};
const flatten = n => [n, ...((n.children || []).flatMap(flatten))];
assert.strictEqual(context.hooks.summaryOf('obs', row).page, '\uB204\uB77D \uC9C0\uC801');
const nodes = flatten(context.hooks.detailNode('obs', row, 1, 29));
assert(nodes.some(n => n.textContent === 'Methods \u00b7 pp.4, 8'));
assert(nodes.some(n => n.textContent === 'Results \u00b7 p.9'));
assert(nodes.some(n => n.className === 'cite' && n.textContent === '[p.4]'));
assert(nodes.some(n => n.tagName === 'textarea'));
assert.strictEqual(context.hooks.summaryOf('obs', {pages:[4]}).page, 'p.4');

if (process.env.UICHECK_RESULT) {
  const result = JSON.parse(fs.readFileSync(process.env.UICHECK_RESULT, 'utf8'));
  assert(result.observations.length >= 20);
  for (const observation of result.observations) {
    const rendered = flatten(context.hooks.detailNode('obs', observation, 1, result.observations.length));
    assert(rendered.some(n => n.tagName === 'textarea'));
    if (observation.evidence_kind === 'omission') assert(rendered.some(n => n.className === 'searched-sections'));
  }
  const report = fs.readFileSync(process.env.UICHECK_REPORT, 'utf8');
  assert(context.hooks.renderMarkdown(report, 0).length > 0);
}

const repeated = {...row, evidence_quote:'\uCC3E\uC544\uBCF8 \uC808: Methods (p.4); Results (p.9). \uC6D0\uBB38 \uC804\uCCB4\uC5D0\uC11C keyword \uBBF8\uBC1C\uACAC'};
const repeatedNodes = flatten(context.hooks.detailNode('obs', repeated, 1, 1));
assert(!repeatedNodes.some(n => (n.textContent || '').includes('Methods (p.4)')));
assert(repeatedNodes.some(n => (n.textContent || '').includes('keyword')));
const noScope = flatten(context.hooks.detailNode('obs', {...repeated, searched_sections:[]}, 1, 1));
assert(noScope.some(n => (n.textContent || '').includes('Methods (p.4)')));
context.hooks.state.result = {observations:[{id:'a',user_reaction:{status:'accepted'}},{id:'b'},{}], revisions:[{id:'c'}]};
context.hooks.renderJudged();
assert.strictEqual(judged.textContent, '\uD310\uB2E8 1 / 3 (\uC9C0\uC801 2 + \uC218\uC815\uC548 1)');
