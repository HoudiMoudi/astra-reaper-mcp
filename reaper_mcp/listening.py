"""Client for audio models behind an OpenAI-style Responses API.

Standard library only. Nothing here runs unless a caller uploads on purpose:
see tools/listening_tools.py for the consent and budget rules.
"""

import base64
import json
import re
import urllib.error
import urllib.request

# name -> (endpoint, environment variable with the key, default model)
PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1/responses", "OPENROUTER_API_KEY", "openai/gpt-6.3-astra"),
    "openai": ("https://api.openai.com/v1/responses", "OPENAI_API_KEY", "gpt-6.3-astra"),
}

# GPT-6.3 Astra list prices, for replies that don't state their cost.
_INPUT_USD, _OUTPUT_USD = 8e-6, 40e-6


class ListeningError(RuntimeError):
    """The audio model could not be asked, or gave no reply."""


def build_body(model, clips, question, answers, provider=None, effort=None) -> dict:
    """A request with WAV `clips` (bytes), labelled A and B when there are two."""
    content = []
    for label, clip in zip("AB", clips):
        if len(clips) > 1:
            content.append({"type": "input_text", "text": f"Clip {label}:"})
        data = base64.b64encode(clip).decode("ascii")
        content.append({"type": "input_audio", "audio_url": f"data:audio/wav;base64,{data}"})
    content.append({"type": "input_text", "text": (
        f"{question} Judge only by listening. Reply with JSON only: "
        f'{{"answer": "..."}}, where answer is one of: {", ".join(answers)}.')})
    # OpenRouter reserves credit for the longest allowed reply, so keep it short.
    body = {"model": model, "input": [{"role": "user", "content": content}],
            "max_output_tokens": 2000, "store": False}
    if effort:
        body["reasoning"] = {"effort": effort}
    if provider:
        body["provider"] = provider
    return body


def send(url, key, body, timeout=60) -> dict:
    request = urllib.request.Request(  # noqa: S310 - url comes from PROVIDERS
        url, json.dumps(body).encode(), {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    for last_try in (False, True):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310
                return json.load(reply)
        except urllib.error.HTTPError as e:
            # OpenRouter answers 502 when the upstream model returned nothing.
            if e.code != 502 or last_try:
                raise ListeningError(f"HTTP {e.code}: {_error_text(e)}") from None
        except (OSError, ValueError) as e:
            raise ListeningError(f"No usable reply: {e}") from None


def _error_text(error) -> str:
    """Only the message: the full body can hold account details."""
    try:
        return str(json.load(error)["error"]["message"])[:300]
    except (ValueError, KeyError, TypeError, OSError):
        return "no details given"


def read_answer(response, answers):
    """The model's choice, or None if it gave no usable one."""
    text = "".join(part.get("text", "") for item in response.get("output", [])
                   if item.get("type") == "message" for part in item.get("content", []))
    for match in reversed(re.findall(r'"answer"\s*:\s*"([^"]*)"', text)):
        if match.strip().lower() in answers:
            return match.strip().lower()
    return None


def cost_of(response) -> float:
    usage = response.get("usage") or {}
    if usage.get("cost") is not None:
        return float(usage["cost"])
    return usage.get("input_tokens", 0) * _INPUT_USD + usage.get("output_tokens", 0) * _OUTPUT_USD
