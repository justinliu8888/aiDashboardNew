'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const frontend = path.resolve(__dirname, '..');
const browserSource = ['text-components.js', 'data-components.js']
  .map(file => fs.readFileSync(path.join(frontend, file), 'utf8')).join('\n');
const styles = fs.readFileSync(path.join(frontend, 'data-components.css'), 'utf8');

async function main() {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({viewport: {width: 640, height: 360}});
    await page.addStyleTag({content: styles});
    await page.addScriptTag({content: browserSource});
    const actual = await page.evaluate(() => {
      window.esc = v => String(v ?? '');
      const column = id => ({id, key: id, title: id, width: 80});
      const config = {columns: [column('one'), column('two')],
                      rows: [{one: '甲', two: '乙'}, {one: '丙', two: '丁'}]};
      const results = {};
      for (const showHeader of [false, true]) {
        for (const scope of ['all', 'outer', 'inner', 'legacy', 'off']) {
          const borderStyle = scope === 'legacy' ? undefined
            : {color: '#345abc', opacity: 0.5, width: 2, scope: scope === 'off' ? 'outer' : scope};
          const tableConfig = {...config, showHeader, bordered: scope !== 'off', borderStyle};
          document.body.innerHTML = renderTableComponent({type: 'table', table: tableConfig});
          const table = document.querySelector('table');
          const first = getComputedStyle(table.rows[0].cells[0]);
          const last = getComputedStyle(table.rows[table.rows.length - 1].cells[1]);
          const tableStyle = getComputedStyle(table);
          results[[showHeader, scope]] = {
            outside: [first.borderLeftWidth, first.borderTopWidth, last.borderRightWidth, last.borderBottomWidth],
            inside: [first.borderRightWidth, first.borderBottomWidth],
            frame: tableStyle.borderLeftWidth,
            color: scope === 'outer' ? tableStyle.borderLeftColor : first.borderRightColor,
            cellOpacity: first.opacity,
          };
        }
      }
      return results;
    });
    for (const header of [false, true]) {
      const test = scope => actual[[header, scope]];
      assert.deepEqual(test('all').outside, ['2px', '2px', '2px', '2px']);
      assert.deepEqual(test('inner').outside, ['0px', '0px', '0px', '0px']);
      assert.deepEqual(test('inner').inside, ['2px', '2px']);
      assert.equal(test('outer').frame, '2px');
      assert.deepEqual(test('outer').inside, ['0px', '0px']);
      assert.deepEqual(test('off').outside, ['0px', '0px', '0px', '0px']);
      assert.equal(test('off').frame, '0px');
      assert.deepEqual(test('legacy').outside, ['1px', '1px', '1px', '1px']);
      assert.equal(test('legacy').color, 'rgb(53, 77, 139)');
      for (const scope of ['outer', 'all', 'inner']) {
        assert.equal(test(scope).color, 'rgba(52, 90, 188, 0.5)');
        assert.equal(test(scope).cellOpacity, '1');
      }
    }
    console.log(JSON.stringify(actual));
  } finally {
    await browser.close();
  }
}
main().catch(error => {console.error(error);process.exitCode = 1;});
