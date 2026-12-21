"""与实际JS驱动共用JSON反例，不启动服务或模型。"""
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.model import _value_equal

CASES = json.loads(Path(__file__).with_name('value-equality-cases.json').read_text())

@pytest.mark.parametrize('case', CASES, ids=lambda c: c['name'])
def test_value_equal_json_contract(case):
    assert _value_equal(case['a'], case['b']) is case['equal']
    assert _value_equal(case['b'], case['a']) is case['equal']
