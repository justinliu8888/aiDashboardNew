import json
import subprocess
from copy import deepcopy
from pathlib import Path

from app.services.component_contract import contract_constraints_text, structure_field_issues
from app.services.display_projection import verify_materialized
from app.services.simulated_data import apply_supply_to_component


def test_composed_cell_projection_and_renderer():
    parts = [{'field': 'name'}, {'text': ' / '}, {'field': 'value'}, {'text': ' 台'}]
    col = dict(id='summary', key='summary', title='设备概况', format='text', cellParts=parts)
    before = {'type': 'table', 'table': {'columns': [col], 'rows': []},
              'dataSlots': [{'id': 'devices', 'shape': 'table', 'valueType': 'rows'}],
              'slotReferences': [{'path': [], 'slot': 'table', 'slotId': 'devices'}]}
    rows = [dict(name='冷机 A', value=12), dict(name='冷机 B', value=0), dict(name='<备用>')]
    outputs = {'devices': rows}
    assert not structure_field_issues(before)
    assert any('cellParts' in line for line in contract_constraints_text(before)['constraints'])
    filled = apply_supply_to_component(before, {'devices': {'source': 'displayPlan', 'rows': rows}})
    assert filled['table'] == {'columns': [col], 'rows': rows} and before['table']['rows'] == []
    assert not verify_materialized(before, filled, declared_outputs=outputs)
    assert apply_supply_to_component(before, {'devices': {'rows': rows}})['table'] == filled['table']

    invalid = [dict(cellParts=[]), dict(cellParts=[{'text': 'constant'}]),
               dict(cellParts=[{'field': 'name', 'text': 'literal'}]), dict(cellParts=[{'field': ' '}]),
               dict(cellParts=[{'field': 'name'}] * 33), dict(format='number')]
    for update in invalid:
        bad = deepcopy(before)
        bad['table']['columns'][0].update(update)
        assert any('cellParts' in i['path'] for i in structure_field_issues(bad))

    js = r'''
      const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
      global.document={addEventListener(){}};
      for(const file of ['paper-render','text-components','data-components','data-binding'])
        vm.runInThisContext(fs.readFileSync(file+'.js','utf8'));
      const [c,invalid]=JSON.parse(fs.readFileSync(0,'utf8'));
      const original=JSON.stringify(c.table);
      for(const update of invalid)assert.match(validateTableConfig({...c.table,columns:[{...c.table.columns[0],...update}]}),/cellParts/);
      vm.runInThisContext('function componentAtPath(c,path){return c}');
      applyBindingView(c,{slot:'table',path:[]},{},c.table.rows,{columns:['name','value']});
      assert.equal(JSON.stringify(c.table),original);
      const html=renderTableComponent(c);
      console.log(JSON.stringify([...html.matchAll(/<td [^>]*>(.*?)<\/td>/g)].map(m=>m[1])));
    '''
    proc = subprocess.run(['node', '-e', js], input=json.dumps([filled, invalid]), text=True,
                          cwd=Path(__file__).resolve().parents[2] / 'frontend',
                          capture_output=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ['冷机 A / 12 台', '冷机 B / 0 台', '&lt;备用&gt; / -- 台']

    bad = deepcopy(before)
    bad['table']['columns'][0]['cellParts'][2]['field'] = 'unknown'
    issues = verify_materialized(bad, filled, declared_outputs=outputs)
    assert [(i['code'], i['path'].split('columns[0].')[1]) for i in issues] == [
        ('ROW_FIELD_UNBOUND', 'cellParts[2].field'), ('TABLE_COLUMNS_CHANGED', 'cellParts')]
