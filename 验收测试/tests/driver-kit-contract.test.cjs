'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const kit = require('../lib/driver-kit.cjs');
const A = require('../lib/assertions.cjs');
const cases = require('./value-equality-cases.json');

test('R31 实际kit导出与共享比较器遵守相同JSON契约', () => {
  for (const c of cases) for (const [x, y] of [[c.a, c.b], [c.b, c.a]]) {
    assert.equal(kit.strictValueEqual(x, y), c.equal, `kit: ${c.name}`);
    assert.equal(A.strictValueEqual(x, y), c.equal, `assertions: ${c.name}`);
  }
  assert.equal(kit.strictValueEqual(null, undefined), false);
});

// 调用真正的applyPending，只替换浏览器/HTTP边界；409时弹窗真实语义为保留。
function applyPage(t, status, { emit = true, receiptRevision = 1, requestRevision = 1, changed = true, afterVersion = changed ? 2 : 1 } = {}) {
  const page = new EventEmitter();
  const pending = { proposalId: 'p-1', proposalRevision: 1, baseVersion: 1 };
  const url = `${kit.BASE()}/api/reports/r-1/component/proposals/p-1/apply`;
  let reads = 0;
  const oldFetch = global.fetch;
  global.fetch = async () => ({ ok: true, json: async () => ({ version: ++reads === 1 || status !== 200 ? 1 : afterVersion }) });
  t.after(() => { global.fetch = oldFetch; });
  page.evaluate = async fn => String(fn).includes('pendingProposal') ? pending : 'r-1';
  page.waitForSelector = async (selector) => {
    if (selector === '#overlay' && status !== 200) throw new Error('失败时弹窗应保持打开');
  };
  page.click = async selector => {
    if (selector.includes('apply-display') && emit) page.emit('response', {
      url: () => url, status: () => status,
      request: () => ({ method: () => 'POST', postDataJSON: () => ({ proposalRevision: requestRevision, baseVersion: 1 }) }),
      json: async () => status === 200
        ? { proposalId: 'p-1', proposalRevision: receiptRevision, appliedVersion: changed ? 2 : 1, changed }
        : { code: 'STALE_REVISION', message: '修订过期' },
    });
  };
  return page;
}

test('R35 409保留弹窗仍返回服务器失败事实并释放监听', async t => {
  const page = applyPage(t, 409);
  const out = await kit.applyPending(page, 30);
  assert.equal(out.httpStatus, 409);
  assert.equal(out.httpOk, false);
  assert.equal(out.responseReceipt.code, 'STALE_REVISION');
  assert.equal(out.reportVersionAfter, 1);
  assert.equal(page.listenerCount('response'), 0);
});
test('R35 无响应结构化返回未知而非假成功', async t => {
  const page = applyPage(t, 409, { emit: false });
  const out = await kit.applyPending(page, 20);
  assert.equal(out.httpOk, false);
  assert.equal(out.httpStatus, null);
  assert.equal(out.responseReceipt, null);
  assert.equal(out.responseTimedOut, true);
  assert.equal(page.listenerCount('response'), 0);
});
test('R35 成功回执关联本次修订及权威版本', async t => {
  const out = await kit.applyPending(applyPage(t, 200), 30);
  assert.equal(out.receiptVerified, true);
  assert.equal(out.reportVersionBefore, 1);
  assert.equal(out.reportVersionAfter, out.responseReceipt.appliedVersion);
});
test('R35 HTTP200但回执属于其他修订不可认证', async t => {
  const out = await kit.applyPending(applyPage(t, 200, { receiptRevision: 2 }), 30);
  assert.equal(out.httpOk, true);
  assert.equal(out.receiptVerified, false);
});
test('R35 相同URL的其他修订POST响应不得串入本次回执', async t => {
  const out = await kit.applyPending(applyPage(t, 200, { requestRevision: 2 }), 20);
  assert.equal(out.responseTimedOut, true); assert.equal(out.receiptVerified, false);
});
test('R35 changed=false不增版可认证，权威GET不一致不可认证', async t => {
  const out = await kit.applyPending(applyPage(t, 200, { changed: false }), 30);
  assert.equal(out.receiptVerified, true);
  assert.equal(out.reportVersionBefore, out.reportVersionAfter);
  const mismatch = await kit.applyPending(applyPage(t, 200, { afterVersion: 99 }), 30);
  assert.equal(mismatch.receiptVerified, false);
});
test('R35 点击异常也必须释放响应监听器', async t => {
  const page = applyPage(t, 200); page.click = async () => { throw new Error('按钮不可用'); };
  await assert.rejects(kit.applyPending(page, 20), /按钮不可用/);
  assert.equal(page.listenerCount('response'), 0);
});
