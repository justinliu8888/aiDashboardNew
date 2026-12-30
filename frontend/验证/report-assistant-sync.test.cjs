'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../report-assistant.js'), 'utf8');
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const waiting = () => ({ messages: [{ role: 'agent', content: '过期问题' }], pendingProposal: null,
  activeRequest: { status: 'WAITING_CLARIFICATION', requestId: 'req-old', targetId: 'comp-a', baseVersion: 1,
    question: { questionId: 'q-old', text: '过期问题', conditions: {} } } });
function harness() {
  const ctx = { crypto: require('node:crypto').webcrypto, console, setTimeout, clearTimeout,
    state: { activeReportId: 'r-1', version: 1, messages: [] }, sessionEpoch: 1, modalEpoch: 1,
    selected: 'comp-a', inspectorActiveTab: 'component',
    document: { addEventListener() {}, querySelector() { return null; } }, window: {},
    getDesignComponent: () => ({ id: 'comp-a', title: '测试组件' }), save() {},
  };
  vm.createContext(ctx); vm.runInContext(source, ctx);
  ctx.refreshReportAssistant = () => {};
  return ctx;
}
test('R32 同页完成后旧waiting快照不能复活问题或旧消息', async () => {
  const c = harness(), gate = deferred();
  c.fetchAgentSession = () => gate.promise;
  const pending = c.syncAgentSession('r-1');
  c.applyChatResponse('component', c.ensureReportAssistant().component, { status: 'COMPLETED' }, '补答', 'comp-a');
  gate.resolve(waiting()); await pending;
  assert.equal(c.ensureReportAssistant().component.pendingQuestion, null);
  assert.equal(c.state.messages.some(m => m.text === '过期问题'), false);
});
test('A 的 Apply 迟到只清 A 的草案并保留 B 的弹窗', async () => {
  const c = harness(), commit = deferred();
  c.getDesignComponent = id => ({ id, title: id });
  const a = c.componentThread('comp-a'), b = c.componentThread('comp-b');
  a.pending = { id: 'p-a', revision: 1, baseVersion: 1, targetId: 'comp-a', reportId: 'r-1' };
  const bDraft = b.pending = { id: 'p-b', revision: 1, baseVersion: 1, targetId: 'comp-b', reportId: 'r-1' };
  c.window.__assistantApplyContext = { proposalId: 'p-a', revision: 1, baseVersion: 1, verified: true };
  c.applyProposalDraft = () => commit.promise;
  c.fetchReportState = async () => ({ version: 2 });
  c.applyServerReportState = view => { c.state.version = view.version; };
  let closed = false;
  c.close = () => { closed = true; }; c.render = () => {}; c.step = 1;
  const apply = c.applyDisplayAssistantDraft('p-a');
  vm.runInContext("selected='comp-b'; selectionEpoch++; modalEpoch++", c);
  commit.resolve({ changed: true, appliedVersion: 2 }); await apply;
  assert.equal(a.pending, null);
  assert.equal(b.pending, bDraft);
  assert.equal(b.messages.length, 0);
  assert.equal(closed, false);
  assert.equal(c.state.version, 2);
});
test('R32 旧同步不得覆盖先返回的新同步', async () => {
  const c = harness(), old = deferred(), fresh = deferred(); let calls = 0;
  c.fetchAgentSession = () => ++calls === 1 ? old.promise : fresh.promise;
  const p1 = c.syncAgentSession('r-1'), p2 = c.syncAgentSession('r-1');
  fresh.resolve({ messages: [{ role: 'agent', content: '新状态' }], activeRequest: null, pendingProposal: null }); await p2;
  old.resolve(waiting()); await p1;
  assert.equal(c.state.messages[0].text, '新状态');
  assert.equal(c.ensureReportAssistant().component.pendingQuestion || null, null);
});
test('R32 同页旧ctx不得清新执行或发起旧reconcile', async () => {
  const c = harness(), s = c.ensureReportAssistant().component;
  const old = { reportId: 'r-1', sessionEpoch: 1, mode: 'component' };
  const current = { ...old, clientMessageId: 'new' };
  s.activeStream = current; s.status = 'processing';
  c.fetchRequestByMessage = () => { throw new Error('过期ctx不应查询'); };
  assert.equal(c.assistantCtxOwned(old), false);
  assert.equal(c.assistantCtxOwned(current), true);
  await c.reconcileAfterStreamLost('component', s, old);
  assert.equal(s.activeStream, current); assert.equal(s.status, 'processing');
});
test('R32 A到B再回A仍拒绝旧页面同步', async () => {
  const c = harness(), gate = deferred(); c.fetchAgentSession = () => gate.promise;
  const p = c.syncAgentSession('r-1'); c.sessionEpoch += 2;
  gate.resolve(waiting()); await p;
  assert.equal(c.state.messages.length, 0);
});
test('R32 Apply进行中发起的旧同步在提交完成后同样过期', async () => {
  const c = harness(), commit = deferred(), snapshot = deferred();
  const s = c.ensureReportAssistant().component;
  s.pending = { id: 'p-1', revision: 1, baseVersion: 1, targetId: 'comp-a' };
  c.window.__assistantApplyContext = { proposalId: 'p-1', revision: 1, baseVersion: 1, verified: true };
  c.assistantProposalReviewError = () => '';
  c.applyProposalDraft = () => commit.promise;
  c.fetchReportState = async () => ({ version: 2 });
  c.applyServerReportState = view => { c.state.version = view.version; };
  c.close = () => {}; c.render = () => {}; c.step = 1;
  const apply = c.applyDisplayAssistantDraft('p-1');
  c.fetchAgentSession = () => snapshot.promise;
  const sync = c.syncAgentSession('r-1');
  commit.resolve({ changed: true, appliedVersion: 2 }); await apply;
  snapshot.resolve(waiting()); await sync;
  assert.equal(s.pendingQuestion, null);
  assert.equal(c.state.messages.some(m => m.text === '过期问题'), false);
});
