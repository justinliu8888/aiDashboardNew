"""Offline incident replay. Only the model boundary is scripted."""
import json
import os
import re
from pathlib import Path

from app.model_client import ModelTurn


def incident():
    if path := os.getenv('INCIDENT_FIXTURE'):
        row, = json.loads(Path(path).read_text(encoding='utf-8'))
        question = json.loads(row['question'])
        assert question['text'] == row['question_text']
        assert len(row['original_text']) == 1927 and row['base_version'] == 8
        assert row['status'] == 'WAITING_CLARIFICATION' and row['proposal'] is None
        return (row['original_text'], question, json.loads(row['definition_json']),
                row['target_id'], row['base_version'])
    text = '示例表第一列宽约24px，颜色方块尺寸约6px × 6px。边框采用1px半透明浅灰蓝色，参考颜色#7894AA。'
    question = {'questionId': 'q-mixed', 'field': 'tableBorderStyle',
                'text': '边框不能指定颜色，色块不能设置尺寸，是否接受两项限制？',
                'options': [{'value': 'both', 'label': '接受默认边框和固定色块'}]}
    template = {'title': 'Sample', 'grid': {'columns': 4, 'rows': 3}, 'sections': [{
        'id': 'panel', 'title': 'Panel', 'type': 'custom', 'layout': {'x': 0, 'y': 0, 'w': 4, 'h': 2},
        'custom': {'grid': {'columns': 1, 'rows': 1}, 'items': []}}]}
    return text, question, template, 'panel', 1


def claims_for(text):
    def claim(cid, phrase, target, value, unit, mode):
        quote = re.search(phrase, text).group().strip()
        return {'claimId': cid, 'source': {'quote': quote},
                'target': {'componentType': 'table', **target},
                'requestedValue': value, 'unit': unit, 'matchMode': mode}

    return [claim('size', r'[^。\n，]*颜色方块尺寸约[^，。\n]+',
                  {'columnFormat': 'swatch', 'field': 'columns[].swatch.size'}, 6, 'px', 'approximate'),
            claim('border', r'[^。\n]*1px\s*半透明浅灰蓝色[^。]*#7894AA',
                  {'field': 'borderStyle.color'}, '#7894AA', 'color', 'reference')]


class IncidentModel:
    corrected = {'questionId': 'border-preference', 'field': 'tableBorderStyle',
                 'text': '表格不能单独指定边框色，是否先预览主题边框，再判断与参考色的差异？',
                 'options': [{'value': 'preview', 'label': '先预览主题边框'},
                             {'value': 'revise', 'label': '修改边框要求'}]}

    def __init__(self, text, question):
        self.question = question
        self.claims = claims_for(text)
        self.calls = 0
        self.steps = []
        self.context = None

    async def call_turn(self, messages, **kwargs):
        self.calls += 1
        output = {'kind': 'clarification', 'question': self.question}
        if self.calls == 1:
            self.context = json.loads(messages[-1]['content'])
            self.steps.append('legacy')
        else:
            latest = messages[-1]
            assert latest['role'] == 'user' and 'tool_call_id' not in latest
            feedback = json.loads(latest['content'])
            if self.steps == ['legacy'] and feedback['kind'] == 'clarification_evidence_request':
                self.steps.append('claims')
                output.update(reason='capability_limit', claims=self.claims)
            elif self.steps == ['legacy', 'claims'] and feedback['kind'] == 'clarification_feedback':
                size, border = ({x['claimId']: x for x in feedback['facts']}[cid]
                                for cid in ('size', 'border'))
                assert (size['field'], size['status'], size['min'], size['max'], size['unit']) == (
                    'columns[].swatch.size', 'supported', 2, 24, 'px')
                assert (border['field'], border['status']) == ('borderStyle.color', 'supported')
                self.steps.append('corrected')
                # （20261226 交接）borderStyle.color 支持后，参考色要求可直接
                # 实现——不再需要降级澄清，模型如实 reply 完成说明。
                output = {'kind': 'reply',
                          'reply': '边框参考色 #7894AA 可通过表格边框样式直接实现，'
                                   '已保留宽度与色块尺寸设置。'}
            else:
                raise AssertionError('Unexpected clarification feedback; no scripted success')
        return ModelTurn(content=json.dumps(output, ensure_ascii=False))
