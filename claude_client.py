"""
Shared Claude API helper.

Every Claude call in the app goes through ask_claude() so the model is set in
exactly one place. To change model (e.g. when one is retired), set the
CLAUDE_MODEL environment variable on Railway - no code change needed.
"""

import os
import logging
from typing import Optional

import anthropic

logger = logging.getLogger(__name__)

DEFAULT_MODEL = 'claude-opus-5-5'

# Per-token pricing for the default model ($4 / $20 per million tokens).
# Used only for the admin cost estimate.
COST_PER_INPUT_TOKEN = 4.0 / 1_000_000
COST_PER_OUTPUT_TOKEN = 20.0 / 1_000_000

_client = None


def get_model() -> str:
    return os.environ.get('CLAUDE_MODEL') or DEFAULT_MODEL


def is_configured() -> bool:
    return bool(os.environ.get('ANTHROPIC_API_KEY'))


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # SDK retries 429/5xx/timeouts itself (max_retries).
        _client = anthropic.Anthropic(timeout=60.0, max_retries=3)
    return _client


class ClaudeResult:
    def __init__(self, text: str, input_tokens: int, output_tokens: int, model: str):
        self.text = text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.model = model


def ask_claude(prompt: str, max_tokens: int = 16000, effort: str = 'low') -> Optional[ClaudeResult]:
    """Send a single-turn prompt to Claude and return its text reply.

    Returns None on any failure (logged), so callers can fall back gracefully.
    """
    if not is_configured():
        logger.warning("Claude API: ANTHROPIC_API_KEY not set")
        return None

    model = get_model()
    try:
        response = _get_client().beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            output_config={'effort': effort},
            # If a safety classifier declines, let the API retry on a fallback model.
            betas=['server-side-fallback-2026-07-01'],
            fallbacks='default',
            messages=[{'role': 'user', 'content': prompt}],
        )
    except anthropic.NotFoundError as e:
        logger.error(f"Claude API: model '{model}' not found - it may have been retired. "
                     f"Set CLAUDE_MODEL to a current model. ({e.message})")
        return None
    except anthropic.AuthenticationError:
        logger.error("Claude API: invalid ANTHROPIC_API_KEY")
        return None
    except anthropic.APIStatusError as e:
        logger.error(f"Claude API error {e.status_code}: {e.message}")
        return None
    except anthropic.APIConnectionError as e:
        logger.error(f"Claude API connection error: {e}")
        return None

    if response.stop_reason == 'refusal':
        logger.warning("Claude API: request was declined")
        return None
    if response.stop_reason == 'max_tokens':
        logger.warning("Claude API: response hit max_tokens and was cut off")

    # Responses can include thinking blocks; only text blocks hold the answer.
    text = ''.join(b.text for b in response.content if b.type == 'text')
    return ClaudeResult(
        text=text,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        model=response.model,
    )
