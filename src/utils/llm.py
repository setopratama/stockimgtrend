"""Shared parsing for JSON replies from OpenRouter chat models."""

import json
import re
from typing import Any


def parse_llm_json(response) -> Any:
    """Return the JSON value in a chat completion, tolerating code fences and stray prose.

    Raises ValueError naming finish_reason, so truncation ("length") is visible in logs.
    """
    choice = response.choices[0]
    raw = (choice.message.content or "").strip()
    if not raw:
        # Reasoning models can spend the whole max_tokens budget thinking and return no content.
        raise ValueError(f"empty LLM content (finish_reason={choice.finish_reason})")
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        starts = [i for i in (raw.find("{"), raw.find("[")) if i >= 0]
        end = max(raw.rfind("}"), raw.rfind("]"))
        if starts and end > min(starts):
            try:
                return json.loads(raw[min(starts):end + 1])
            except json.JSONDecodeError:
                pass
        raise ValueError(f"{exc} (finish_reason={choice.finish_reason})") from exc
