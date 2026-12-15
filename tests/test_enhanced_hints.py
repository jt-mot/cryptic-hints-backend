"""Tests for the EnhancedHintGenerator."""
import json
import os
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import anthropic
import httpx2

import claude_client
from claude_client import ClaudeResult
from enhanced_hints import EnhancedHintGenerator


class TestHintGeneratorInit:
    def test_defaults(self):
        gen = EnhancedHintGenerator(use_claude=False)
        assert gen.total_api_calls == 0
        assert gen.total_input_tokens == 0
        assert gen.total_output_tokens == 0
        assert gen.model_used is None

    def test_usage_stats_empty(self):
        gen = EnhancedHintGenerator(use_claude=False)
        stats = gen.get_usage_stats()
        assert stats['api_calls'] == 0
        assert stats['estimated_cost_usd'] == 0.0

    def test_reset_usage_stats(self):
        gen = EnhancedHintGenerator(use_claude=False)
        gen.total_api_calls = 5
        gen.total_input_tokens = 1000
        gen.total_output_tokens = 500
        gen.model_used = 'test-model'
        gen.reset_usage_stats()
        assert gen.total_api_calls == 0
        assert gen.total_input_tokens == 0
        assert gen.total_output_tokens == 0
        assert gen.model_used is None


class TestHintGeneratorFallback:
    """Tests for regex fallback when Claude is disabled."""

    def test_no_paragraphs_no_context_returns_defaults(self):
        gen = EnhancedHintGenerator(use_claude=False)
        hints = gen.generate_hints([], 'generic')
        assert len(hints) == 4
        assert 'clue structure' in hints[0].lower()

    def test_with_paragraphs_returns_four_hints(self):
        gen = EnhancedHintGenerator(use_claude=False)
        paragraphs = [
            'The definition is "to travel".',
            'This is an anagram of RIDE.',
            'Take the letters of RIDE and rearrange.',
            'DIRE means "to travel" - an anagram of RIDE.'
        ]
        hints = gen.generate_hints(paragraphs, 'generic',
                                   clue_text='Terrible ride to travel (4)',
                                   answer='DIRE')
        assert len(hints) == 4
        # All hints should be non-empty strings
        for h in hints:
            assert isinstance(h, str)
            assert len(h) > 0


class TestHintGeneratorClaude:
    """Tests for Claude API integration and token tracking."""

    @staticmethod
    def _result(hints, input_tok=500, output_tok=200, model='claude-opus-5-5'):
        return ClaudeResult(json.dumps(hints), input_tok, output_tok, model)

    def test_successful_api_call_tracks_tokens(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-key')
        gen = EnhancedHintGenerator(use_claude=True)
        result = self._result({
            'hint1': 'Definition hint', 'hint2': 'Wordplay hint',
            'hint3': 'Construction hint', 'hint4': 'Full explanation',
        })
        with patch('enhanced_hints.ask_claude', return_value=result):
            hints = gen.generate_hints(['Some explanation text'], 'generic',
                                       clue_text='Test clue (4)', answer='TEST')

        assert hints == ['Definition hint', 'Wordplay hint',
                         'Construction hint', 'Full explanation']
        assert gen.total_api_calls == 1
        assert gen.total_input_tokens == 500
        assert gen.total_output_tokens == 200
        assert gen.model_used == 'claude-opus-5-5'

    def test_api_failure_falls_back_to_regex(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-key')
        gen = EnhancedHintGenerator(use_claude=True)
        with patch('enhanced_hints.ask_claude', return_value=None):
            hints = gen.generate_hints(['The definition is "a dog". Anagram of GOD.'],
                                       'generic', clue_text='Deity is a dog (3)', answer='GOD')
        assert len(hints) == 4
        assert gen.total_api_calls == 0

    def test_unparseable_reply_retries_then_succeeds(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-key')
        gen = EnhancedHintGenerator(use_claude=True)
        bad = ClaudeResult('not json', 10, 5, 'claude-opus-5-5')
        good = self._result({'hint1': 'a', 'hint2': 'b', 'hint3': 'c', 'hint4': 'd'})
        with patch('enhanced_hints.ask_claude', side_effect=[bad, good]):
            hints = gen.generate_hints(['text'], 'generic', clue_text='C', answer='A')
        assert hints == ['a', 'b', 'c', 'd']
        assert gen.total_api_calls == 2

    def test_cost_calculation(self):
        gen = EnhancedHintGenerator(use_claude=False)
        gen.total_input_tokens = 1_000_000
        gen.total_output_tokens = 100_000
        stats = gen.get_usage_stats()
        # $4 per MTok input + $20 per MTok output * 0.1 = $4 + $2 = $6
        assert abs(stats['estimated_cost_usd'] - 6.0) < 0.001

    def test_multiple_calls_accumulate(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-key')
        gen = EnhancedHintGenerator(use_claude=True)
        h = {'hint1': 'h1', 'hint2': 'h2', 'hint3': 'h3', 'hint4': 'h4'}
        with patch('enhanced_hints.ask_claude',
                   side_effect=[self._result(h, 100, 50), self._result(h, 200, 80)]):
            gen.generate_hints(['text'], 'generic', clue_text='Clue 1', answer='ANS')
            gen.generate_hints(['text'], 'generic', clue_text='Clue 2', answer='ANS')
        assert gen.total_api_calls == 2
        assert gen.total_input_tokens == 300
        assert gen.total_output_tokens == 130


class TestClaudeClient:
    """Tests for the shared claude_client.ask_claude helper."""

    @staticmethod
    def _response(content, stop_reason='end_turn'):
        return SimpleNamespace(
            content=content,
            stop_reason=stop_reason,
            usage=SimpleNamespace(input_tokens=11, output_tokens=22),
            model='claude-opus-5-5',
        )

    def _patch_client(self, **create_kwargs):
        fake = MagicMock()
        fake.beta.messages.create = MagicMock(**create_kwargs)
        return patch('claude_client._get_client', return_value=fake), fake

    def test_skips_thinking_blocks_and_returns_text(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
        resp = self._response([
            SimpleNamespace(type='thinking', thinking=''),
            SimpleNamespace(type='text', text='{"hint1": "x"}'),
        ])
        p, fake = self._patch_client(return_value=resp)
        with p:
            result = claude_client.ask_claude('prompt')
        assert result.text == '{"hint1": "x"}'
        assert (result.input_tokens, result.output_tokens) == (11, 22)
        assert fake.beta.messages.create.call_args.kwargs['model'] == 'claude-opus-5-5'

    def test_model_override_from_env(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
        monkeypatch.setenv('CLAUDE_MODEL', 'claude-sonnet-5-5')
        p, fake = self._patch_client(return_value=self._response([]))
        with p:
            claude_client.ask_claude('prompt')
        assert fake.beta.messages.create.call_args.kwargs['model'] == 'claude-sonnet-5-5'

    def test_retired_model_returns_none(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
        err = anthropic.NotFoundError(
            'model not found',
            response=httpx2.Response(404, request=httpx2.Request('POST', 'https://x')),
            body=None,
        )
        p, _ = self._patch_client(side_effect=err)
        with p:
            assert claude_client.ask_claude('prompt') is None

    def test_refusal_returns_none(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'k')
        p, _ = self._patch_client(return_value=self._response([], stop_reason='refusal'))
        with p:
            assert claude_client.ask_claude('prompt') is None

    def test_no_api_key_returns_none(self, monkeypatch):
        monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
        assert claude_client.ask_claude('prompt') is None


def test_no_retired_or_invalid_model_ids_in_code():
    """Guard against hardcoded model IDs creeping back in."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    for f in root.glob('*.py'):
        text = f.read_text()
        assert 'claude-sonnet-4-' not in text, f'{f.name} hardcodes a retired model'
        assert 'api.anthropic.com' not in text, f'{f.name} calls the API directly; use claude_client'
