'use strict';
// R4.6：SSE 解析函数的可独立验证测试（浏览器实际使用同一实现）。
// 运行：node --test 验证/report-agent-stream-parser.test.cjs
const test = require('node:test');
const assert = require('node:assert');
const { createSseParser } = require('../report-agent-api.js');

const encoder = new TextEncoder();

function feedBytes(parser, strings) {
  // 把整段文本按给定片段切分（可在多字节字符中间切开），逐片送入解析器。
  const whole = strings.join('');
  const bytes = encoder.encode(whole);
  let offset = 0;
  for (const piece of strings) {
    const size = encoder.encode(piece).length;
    parser.feed(bytes.slice(offset, offset + size));
    offset += size;
  }
}

function collect() {
  const events = [];
  return { events, onEvent: (evt) => events.push(evt) };
}

test('单个完整事件（LF 分帧）', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\ndata: {"seq":1,"data":{"stage":"request_received"}}\n\n');
  parser.flush();
  assert.equal(events.length, 1);
  assert.equal(events[0].event, 'stage');
  assert.equal(events[0].data.seq, 1);
  assert.equal(events[0].data.data.stage, 'request_received');
});

test('中文多字节字符跨 chunk 切分（UTF-8 跨字节）', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  const text = '模型输出：温度趋势候选已生成';
  // 按字节逐片喂入（每片 3 字节，必在多字节字符中间断开）。
  const bytes = encoder.encode(`event: model_output_delta\ndata: ${JSON.stringify({ text })}\n\n`);
  for (let i = 0; i < bytes.length; i += 3) parser.feed(bytes.slice(i, i + 3));
  parser.flush();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.text, text);
});

test('CRLF 分帧', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\r\ndata: {"seq":7}\r\n\r\n');
  parser.flush();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.seq, 7);
});

test('一个 chunk 携带多个事件', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed([
    'event: stage\ndata: {"seq":1}\n\n',
    'event: model_output_delta\ndata: {"text":"abc"}\n\n',
    'event: final\ndata: {"result":{"status":"COMPLETED"}}\n\n',
  ].join(''));
  parser.flush();
  assert.deepEqual(events.map((e) => e.event), ['stage', 'model_output_delta', 'final']);
});

test('多行 data 按换行拼接', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\ndata: {"text":\ndata:"续"}\n\n');
  parser.flush();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.text, '续');
});

test('注释保活被忽略、不产生事件', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed(': keep-alive\n\n');
  parser.feed('event: stage\ndata: {"seq":2}\n\n: keep-alive\n\n');
  parser.flush();
  assert.equal(events.length, 1);
  assert.equal(events[0].data.seq, 2);
});

test('EOF 仍无 final：标记不完整（供结果核对流程）', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\ndata: {"seq":1}\n\n');
  parser.flush();
  const sawFinal = events.some((e) => e.event === 'final' || e.event === 'error');
  assert.equal(sawFinal, false, 'EOF 无 final/error，上层必须进入结果核对');
});

test('错误 JSON：报告 parse_error 且不影响后续事件', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\ndata: {broken json}\n\n');
  parser.feed('event: stage\ndata: {"seq":9}\n\n');
  parser.flush();
  assert.equal(events[0].type, 'parse_error');
  assert.equal(events[1].event, 'stage');
  assert.equal(events[1].data.seq, 9);
});

test('事件 id 使用 traceId:seq 组合', () => {
  const { events, onEvent } = collect();
  const parser = createSseParser(onEvent);
  parser.feed('event: stage\nid: trace-abc:5\ndata: {"seq":5}\n\n');
  parser.flush();
  assert.equal(events[0].id, 'trace-abc:5');
});
