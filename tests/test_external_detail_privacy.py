"""Diagnostic artifacts and errors must not disclose supplier tokens, echoed keys, or content."""
import json

import pytest
import yaml
from pathlib import Path

from judge import external as E

KEY = 'synthetic-provider-credential'
TICKET = 'synthetic-session-ticket'
BODY = '这是纯合成正文，仅供验证诊断输出不包含原文。' * 5


def _provider(raw):
    provider = E.TikHubClient(api_key=KEY, mock=True)
    provider._get = lambda *args: raw
    return provider


def test_successful_details_keep_operational_body_but_only_masked_structure_in_diagnostics():
    raw = {'code': 200, 'data': {'note': {'note_id': 'synthetic-note', 'title': 'synthetic title', 'desc': BODY},
                              'xsec_token': TICKET, 'auth': {'Authorization': 'Bearer ' + KEY},
                              'unknown_echo': 'prefix ' + KEY + ' suffix'}}
    provider = _provider(raw)
    detail, _ = provider.detail('synthetic-note')
    assert detail['desc'] == BODY  # source content remains available to the authorized processing path
    sample = provider.detail_samples[0]['raw']
    encoded = json.dumps(sample, ensure_ascii=False)
    assert all(value not in encoded for value in [KEY, TICKET, BODY, 'synthetic title'])
    assert sample['code'] == 200 and sample['data']['note']['desc'] == {'type': 'str', 'chars': len(BODY)}
    assert sample['data']['xsec_token'] == '***' and sample['data']['auth'] == '***'


@pytest.mark.parametrize('padding', ['', 'x' * 285])
def test_failed_detail_masks_before_error_truncation_and_artifact_serialization(padding):
    # Put the echoed key near the old 300-character cutoff, where truncation-first leaked a prefix.
    raw = {'code': 200, 'data': {'success': False, 'error': padding + KEY,
                               'cookie': TICKET, 'api_key': KEY}}
    provider = _provider(raw)
    with pytest.raises(E.DetailUnparseable) as exc:
        provider.detail('synthetic-note')
    diagnostic_outputs = str(exc.value) + json.dumps(provider.detail_samples, ensure_ascii=False)
    assert KEY not in diagnostic_outputs and TICKET not in diagnostic_outputs
    assert 'synthetic-provider' not in diagnostic_outputs
    assert provider.detail_samples[0]['raw']['data']['success'] is False


def test_recovery_artifacts_have_bounded_retention():
    workflow = yaml.safe_load((Path(__file__).resolve().parent.parent / '.github/workflows/external-corpus.yml').read_text())
    upload = next(step for step in workflow['jobs']['crawl']['steps'] if str(step.get('uses', '')).startswith('actions/upload-artifact@'))
    assert 1 <= upload['with']['retention-days'] <= 7


def test_public_report_and_actions_log_list_no_third_party_ids_or_authors(tmp_path, monkeypatch, capsys):
    """公开仓的 Actions 日志和公开产物（--summary）不列第三方笔记 id（D-234 ROC1.0 审查）：出错列表只留搜索位置和出错原因，
    原因里碰巧带的 id 也换掉；作者昵称、user_id、正文本来就不进报告。完整版（带 id）只写 --out；本机 stdout 照旧打完整版。"""
    import scripts.external_corpus as X

    nid = 'synthetic0note0id0abc'
    real = X.run_once

    def spy(*args, **kwargs):
        rep = real(*args, **kwargs)
        rep.errors.append((nid, f'DetailFailed: 取全文失败：上游说 {nid} 不存在'))
        rep.errors.append(('search 合成词/general/p2', 'RuntimeError: 首页没有返回 search_id / search_session_id，跳过翻页'))
        return rep

    monkeypatch.setattr(X, 'run_once', spy)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    full, summary, raw = tmp_path / 'report.md', tmp_path / 'summary.md', tmp_path / 'kept.json'
    X.main(['--mock', '--state', str(tmp_path / 's.json'), '--out', str(full), '--summary', str(summary), '--raw', str(raw)])
    log = capsys.readouterr().out
    kept = json.loads(raw.read_text(encoding='utf-8'))['kept']
    assert kept, '假供应商要留下几篇，才验得到它们的 id / 作者不进公开版'
    private = {nid} | {n['note_id'] for n in kept} | {n['author'] for n in kept if n.get('author')} \
        | {n['author_id'] for n in kept if n.get('author_id')} | {n['body'] for n in kept if n.get('body')}
    public = summary.read_text(encoding='utf-8')
    for text in (log, public):
        assert '- （一篇笔记）: DetailFailed: 取全文失败：上游说 <note_id> 不存在' in text
        assert '- search 合成词/general/p2: RuntimeError' in text, '搜索位置是 config 里的关键词，公开版照留'
        assert not any(v in text for v in private)
    assert f'- {nid}: DetailFailed' in full.read_text(encoding='utf-8'), '完整版照旧带 id，给本机排查'
    monkeypatch.delenv('GITHUB_ACTIONS')
    X.main(['--mock', '--state', str(tmp_path / 's2.json')])
    assert f'- {nid}: DetailFailed' in capsys.readouterr().out, '本机 stdout 照旧打完整版'
