"""Tests for fetching Guardian puzzles (web page with API fallback)."""
import json
from unittest.mock import MagicMock, patch

from puzzle_scraper import GuardianScraper, BROWSER_HEADERS

ENTRY = {
    'id': '1-across', 'number': 1, 'direction': 'across', 'clue': 'Deity is a dog (3)',
    'solution': 'GOD', 'length': 3, 'separatorLocations': {}, 'position': {'x': 0, 'y': 0},
}


def _resp(status=200, text='', payload=None):
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.content = text.encode()
    r.json.return_value = payload
    if status >= 400:
        r.raise_for_status.side_effect = Exception(f'{status} error')
    return r


def _page_html(data):
    props = json.dumps({'data': data}).replace('"', '&quot;')
    return f'<html><gu-island name="CrosswordComponent" props="{props}"></gu-island></html>'


def test_uses_full_browser_user_agent():
    assert 'Chrome/' in GuardianScraper().session.headers['User-Agent']
    assert 'Chrome/' in BROWSER_HEADERS['User-Agent']


def test_fetches_from_page_when_available():
    g = GuardianScraper()
    data = {'number': 30190, 'creator': {'name': 'Paul'}, 'date': 1765756800000,
            'entries': [dict(ENTRY)]}
    with patch.object(g.session, 'get', return_value=_resp(text=_page_html(data))):
        result = g.fetch_puzzle('30190')
    assert result['setter'] == 'Paul'
    assert result['clues'][0]['answer'] == 'GOD'
    assert result['clues'][0]['enumeration'] == '3'


def test_falls_back_to_api_when_page_blocked(monkeypatch):
    monkeypatch.setenv('GUARDIAN_API_KEY', 'k')
    g = GuardianScraper()
    api_payload = {'response': {'content': {'crossword': {
        'number': 30190, 'creator': {'name': 'Paul'},
        'date': {'dateTime': 1765756800000, 'iso8601': '2025-12-15T00:00:00Z'},
        'entries': [dict(ENTRY, direction='ACROSS')],
    }}}}
    with patch.object(g.session, 'get', return_value=_resp(403)) as page_get, \
         patch('puzzle_scraper.requests.get', return_value=_resp(payload=api_payload)) as api_get:
        result = g.fetch_puzzle('30190')
    assert page_get.call_count == 1  # no pointless retries when blocked
    assert 'content.guardianapis.com/crosswords/cryptic/30190' in api_get.call_args.args[0]
    assert api_get.call_args.kwargs['params']['api-key'] == 'k'
    assert 'error' not in result
    assert result['setter'] == 'Paul'
    assert result['clues'][0]['direction'] == 'across'
    assert result['date'].startswith('2025-12-1')


def test_blocked_without_api_key_gives_clear_error(monkeypatch):
    monkeypatch.delenv('GUARDIAN_API_KEY', raising=False)
    g = GuardianScraper()
    with patch.object(g.session, 'get', return_value=_resp(403)):
        result = g.fetch_puzzle('30190')
    assert 'HTTP 403' in result['error']
    assert 'GUARDIAN_API_KEY' in result['error']


def test_api_without_crossword_data_reports_error(monkeypatch):
    monkeypatch.setenv('GUARDIAN_API_KEY', 'k')
    g = GuardianScraper()
    payload = {'response': {'content': {'id': 'crosswords/cryptic/30190'}}}
    with patch.object(g.session, 'get', return_value=_resp(403)), \
         patch('puzzle_scraper.requests.get', return_value=_resp(payload=payload)):
        result = g.fetch_puzzle('30190')
    assert 'no crossword data' in result['error']


def test_discover_latest_falls_back_to_api(monkeypatch):
    import requests
    from production_app import _discover_latest_puzzle_number
    monkeypatch.setenv('GUARDIAN_API_KEY', 'k')
    api = _resp(text='{"results":[{"id":"crosswords/cryptic/30190"},{"id":"crosswords/cryptic/30189"}]}')
    with patch.object(requests, 'get', side_effect=[_resp(403), api]):
        assert _discover_latest_puzzle_number('cryptic') == '30190'
