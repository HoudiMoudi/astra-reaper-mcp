"""Blind listening test for audio models, over OpenRouter or the OpenAI API.

Answers one question before anything is built on it: can this model hear the
kind of difference a mix change makes? It sends only sounds generated here,
never a recording, and scores the answers against what was really changed.

    python listen_probe.py --dry-run --save clips     # no network, no key
    OPENROUTER_API_KEY=... python listen_probe.py --save clips
    OPENAI_API_KEY=... python listen_probe.py --provider openai

Needs numpy, scipy and pyloudnorm (pip install -e ".[analysis]").
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import secrets
import threading
import urllib.error
import urllib.request
import wave

import numpy as np
import pyloudnorm
from scipy import ndimage, signal

RATE = 48000
SECONDS = 6
TARGET_LUFS = -23.0

PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1/responses", "OPENROUTER_API_KEY", "openai/gpt-6.3-astra"),
    "openai": ("https://api.openai.com/v1/responses", "OPENAI_API_KEY", "gpt-6.3-astra"),
}

# What B sounds like next to A, and the answer when the clips are swapped.
OPPOSITE = {
    "brighter": "duller",
    "more_bass": "less_bass",
    "more_reverb": "less_reverb",
    "more_compressed": "less_compressed",
    "wider": "narrower",
    "identical": "identical",
}
COMPARE_ANSWERS = sorted(set(OPPOSITE) | set(OPPOSITE.values()))
STRENGTHS = ("strong", "subtle")


@dataclass
class Trial:
    kind: str
    clips: list
    question: str
    answers: list
    expected: str


def make_loop(rng) -> np.ndarray:
    """A short stereo drum, bass and chord loop, different for every seed."""
    n = RATE * SECONDS
    mix = np.zeros((n, 2))
    beat = 60 / rng.uniform(88, 126)

    def add(start, sound, left, right):
        at = int(start * RATE)
        length = min(len(sound), n - at)
        if length > 0:
            mix[at:at + length, 0] += sound[:length] * left
            mix[at:at + length, 1] += sound[:length] * right

    t = np.arange(int(0.35 * RATE)) / RATE
    kick = np.sin(2 * np.pi * (48 * t + 6 * (1 - np.exp(-t * 30)))) * np.exp(-t * 11)
    snare = (0.5 * np.sin(2 * np.pi * 190 * t) + 0.5 * rng.standard_normal(len(t))) * np.exp(-t * 17)
    high_pass = signal.butter(2, 6000, "highpass", fs=RATE, output="sos")
    hat = signal.sosfilt(high_pass, rng.standard_normal(len(t))) * np.exp(-t * 55)
    for i in range(int(SECONDS / (beat / 2)) + 1):
        add(i * beat / 2, hat, 0.16, 0.28)
        if i % 4 == 0:
            add(i * beat / 2, kick, 0.9, 0.9)
        if i % 4 == 2:
            add(i * beat / 2, snare, 0.55, 0.55)

    root = 55 * 2 ** (rng.integers(0, 8) / 12)
    hold = np.arange(int(beat * 4 * RATE)) / RATE
    fade = np.minimum(1, hold / 0.02) * np.exp(-hold * 2.5)  # gaps let a reverb tail show
    for bar, step in enumerate((0, 5, 7, 3)):
        base = root * 2 ** (step / 12)
        add(bar * beat * 4, signal.sawtooth(2 * np.pi * base * hold) * fade, 0.13, 0.13)
        for note, left, right in ((0, 0.09, 0.05), (4, 0.06, 0.06), (7, 0.05, 0.09)):
            tone = signal.sawtooth(2 * np.pi * base * 4 * 2 ** (note / 12) * hold) * fade
            add(bar * beat * 4, tone, left, right)
    return mix


def _band_gain(x, kind, frequency, db):
    """Raise everything above or below `frequency` by `db`."""
    band = signal.sosfiltfilt(signal.butter(1, frequency, kind, fs=RATE, output="sos"), x, axis=0)
    return x + band * (10 ** (db / 20) - 1)


def _compress(x, threshold_db, ratio):
    """Look-ahead compressor: peaks are turned down before they arrive.

    Without look-ahead the drum attacks slip through and the result is
    spikier than the original, so "more compressed" would be wrong.
    """
    window = int(0.01 * RATE)
    level = ndimage.maximum_filter1d(np.abs(x).max(axis=1), 2 * window + 1)
    over = np.maximum(0, 20 * np.log10(level + 1e-9) - threshold_db)
    gain_db = ndimage.uniform_filter1d(-over * (1 - 1 / ratio), window)
    return x * (10 ** (gain_db / 20))[:, None]


def _reverb(x, wet, rng):
    t = np.arange(int(1.4 * RATE)) / RATE
    tail = rng.standard_normal((len(t), 2)) * np.exp(-t * 4.5)[:, None]
    tail /= np.sqrt((tail ** 2).sum(axis=0))
    return x + wet * signal.fftconvolve(x, tail, axes=0)[:len(x)]


def _widen(x, amount):
    middle, side = x.mean(axis=1), (x[:, 0] - x[:, 1]) / 2
    # A delayed copy gives the centred parts some width as well.
    side = side * (1 + amount) + 0.35 * amount * np.concatenate([np.zeros(600), middle[:-600]])
    return np.stack([middle + side, middle - side], axis=1)


def process(x, change, strength, rng):
    strong = strength == "strong"
    if change == "brighter":
        return _band_gain(x, "highpass", 4000, 7 if strong else 2.5)
    if change == "more_bass":
        return _band_gain(x, "lowpass", 150, 7 if strong else 2.5)
    if change == "more_reverb":
        return _reverb(x, 0.6 if strong else 0.2, rng)
    if change == "more_compressed":
        x = x / np.abs(x).max()
        return _compress(x, -28, 10) if strong else _compress(x, -14, 2.5)
    if change == "wider":
        return _widen(x, 1.0 if strong else 0.35)
    return x


def level_match(x):
    """Same loudness for every clip, so the louder one can't win."""
    loudness = pyloudnorm.Meter(RATE).integrated_loudness(x)
    return x * 10 ** ((TARGET_LUFS - loudness) / 20)


def to_wav(x) -> bytes:
    if np.abs(x).max() > 1:
        raise ValueError("clip would be distorted by clipping")
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((x.shape[1], 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(np.round(x * 32767).astype("<i2").tobytes())
    return out.getvalue()


def _beeps(count, frequency, left, right):
    t = np.arange(int(0.18 * RATE)) / RATE
    envelope = np.clip(np.minimum(t, 0.18 - t) / 0.01, 0, 1)
    beep = 0.25 * np.sin(2 * np.pi * frequency * t) * envelope
    x = np.zeros((RATE * 2, 2))
    for i in range(count):
        at = int((0.1 + i * 0.4) * RATE)
        x[at:at + len(beep)] = np.stack([beep * left, beep * right], axis=1)
    return x


def beep_trial(rng) -> Trial:
    count, high = int(rng.integers(1, 5)), bool(rng.integers(2))
    clip = _beeps(count, 880 if high else 220, 1, 1)
    answers = [f"{n}_{pitch}" for n in range(1, 5) for pitch in ("low", "high")]
    return Trial("beeps", [clip], "How many beeps are there, and are they low (about 220 Hz) or high (about 880 Hz)?",
                 answers, f"{count}_{'high' if high else 'low'}")


def side_trial(rng) -> Trial:
    side = ("left", "right", "centre")[rng.integers(3)]
    clip = _beeps(3, 440, side != "right", side != "left")
    return Trial("stereo side", [clip], "This is a stereo file. Where do the beeps come from?",
                 ["left", "right", "centre"], side)


def compare_trial(rng, change, strength) -> Trial:
    dry = make_loop(rng)
    wet = process(dry, change, strength, rng)
    clips, expected = [dry, wet], change
    if rng.integers(2):
        clips, expected = [wet, dry], OPPOSITE[change]
    kind = change if change == "identical" else f"{change.replace('_', ' ')} ({strength})"
    return Trial(kind, [level_match(c) for c in clips],
                 "These are two versions of the same loop, matched in loudness. At most one thing was "
                 "changed. How does clip B sound compared with clip A? Answer identical if you hear no "
                 "difference.", COMPARE_ANSWERS, expected)


def which_trial(rng, change, strength) -> Trial:
    """Ask about one named quality, instead of leaving open what changed."""
    trial = compare_trial(rng, change, strength)
    trial.question = (f"These are two versions of the same loop, matched in loudness. "
                      f"Which clip is or has {change.replace('_', ' ')}? One of them is.")
    trial.answers, trial.expected = ["a", "b"], "b" if trial.expected == change else "a"
    return trial


def build_trials(rng, rounds, which=False) -> list:
    trials = []
    if which:
        trials = [which_trial(rng, change, strength) for _ in range(rounds)
                  for change in OPPOSITE if change != "identical" for strength in STRENGTHS]
        rounds = 0
    for _ in range(rounds):
        trials += [beep_trial(rng), side_trial(rng)]
        for change in OPPOSITE:
            trials += [compare_trial(rng, change, strength) for strength in STRENGTHS]
    return [trials[i] for i in rng.permutation(len(trials))]


def build_request(trial, model, route=None, effort=None) -> dict:
    content = []
    for label, clip in zip("AB", trial.clips):
        if len(trial.clips) > 1:
            content.append({"type": "input_text", "text": f"Clip {label}:"})
        data = base64.b64encode(to_wav(clip)).decode("ascii")
        content.append({"type": "input_audio", "audio_url": f"data:audio/wav;base64,{data}"})
    content.append({"type": "input_text", "text": (
        f"{trial.question} Judge only by listening. Reply with JSON only: "
        f'{{"answer": "..."}}, where answer is one of: {", ".join(trial.answers)}.')})
    body = {"model": model, "input": [{"role": "user", "content": content}],
            "max_output_tokens": 2000, "store": False}
    if effort:
        body["reasoning"] = {"effort": effort}
    if route:
        body["provider"] = {"only": [route]}
    return body


def read_answer(response, answers):
    """The model's choice, or None if it gave no usable one."""
    text = "".join(part.get("text", "") for item in response.get("output", [])
                   if item.get("type") == "message" for part in item.get("content", []))
    for match in reversed(re.findall(r'"answer"\s*:\s*"([^"]*)"', text)):
        if match.strip().lower() in answers:
            return match.strip().lower()
    return None


def send(url, key, body) -> dict:
    request = urllib.request.Request(  # noqa: S310 - url comes from PROVIDERS
        url, json.dumps(body).encode(), {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    for last_try in (False, True):
        try:
            with urllib.request.urlopen(request, timeout=180) as reply:  # noqa: S310
                return json.load(reply)
        except urllib.error.HTTPError as e:
            # OpenRouter answers 502 when the upstream model returned nothing.
            if e.code != 502 or last_try:
                raise RuntimeError(f"HTTP {e.code}: {e.read(600).decode(errors='replace')}") from None


def cost_of(response) -> float:
    usage = response.get("usage") or {}
    if usage.get("cost") is not None:
        return float(usage["cost"])
    # OpenAI sends no price. Astra's list price, which already fits its audio tokens.
    return usage.get("input_tokens", 0) * 8e-6 + usage.get("output_tokens", 0) * 40e-6


def run(trials, ask, max_cost) -> list:
    """Ask about every trial, four at a time, until `max_cost` is reached."""
    spent, lock = 0.0, threading.Lock()

    def one(trial):
        nonlocal spent
        result = {"kind": trial.kind, "expected": trial.expected, "options": len(trial.answers)}
        with lock:
            if spent >= max_cost:
                return {**result, "error": "skipped: cost limit reached"}
        try:
            response = ask(trial)
        except (RuntimeError, OSError, ValueError) as e:
            return {**result, "error": str(e)}
        cost = cost_of(response)
        with lock:
            spent += cost
        return {**result, "answer": read_answer(response, trial.answers), "cost": cost}

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, trials))


def report(results) -> str:
    lines = [f"{'test':<26}{'right':>8}{'guessing':>10}   answers (expected > given)"]
    for kind in sorted({r["kind"] for r in results}):
        rows = [r for r in results if r["kind"] == kind and "error" not in r]
        if rows:
            right = sum(r["answer"] == r["expected"] for r in rows)
            detail = ", ".join(f"{r['expected']} > {r['answer'] or 'unreadable'}" for r in rows)
            lines.append(f"{kind:<26}{f'{right}/{len(rows)}':>8}{1 / rows[0]['options']:>10.0%}   {detail}")
    errors = [r["error"] for r in results if "error" in r]
    if errors:
        lines.append(f"\n{len(errors)} of {len(results)} requests gave no result. First error: {errors[0]}")
    lines.append(f"\nCost: ${sum(r.get('cost', 0) for r in results):.3f}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", choices=PROVIDERS, default="openrouter")
    parser.add_argument("--model", help="default: GPT-6.3 Astra")
    parser.add_argument("--route", help="OpenRouter only: use just this upstream provider, e.g. openai")
    parser.add_argument("--effort", help="reasoning effort, e.g. low or high (default: the model's own)")
    parser.add_argument("--rounds", type=int, default=1, help="14 requests each; use 3 or more for a real verdict")
    parser.add_argument("--which", action="store_true",
                        help="ask 'which clip is brighter, A or B?' instead of 'what changed?' (10 requests a round)")
    parser.add_argument("--max-cost", type=float, default=2.0, help="stop sending after this many dollars")
    parser.add_argument("--seed", type=int, help="repeat an earlier set of clips")
    parser.add_argument("--save", type=Path, help="write the clips and results to this folder")
    parser.add_argument("--dry-run", action="store_true", help="make the clips, send nothing")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")
    if args.route and args.provider != "openrouter":
        parser.error("--route works with OpenRouter only")
    url, key_name, default_model = PROVIDERS[args.provider]
    model = args.model or default_model
    key = os.environ.get(key_name, "")
    if not key and not args.dry_run:
        parser.error(f"set the {key_name} environment variable")

    seed = secrets.randbits(32) if args.seed is None else args.seed
    trials = build_trials(np.random.default_rng(seed), args.rounds, args.which)
    print(f"{len(trials)} requests, seed {seed}")
    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        for i, trial in enumerate(trials):
            for label, clip in zip("AB", trial.clips):
                (args.save / f"{i:02d}_{label}.wav").write_bytes(to_wav(clip))
        key_file = [{"clip": f"{i:02d}", "kind": t.kind, "expected": t.expected} for i, t in enumerate(trials)]
        (args.save / "expected.json").write_text(json.dumps(key_file, indent=1), encoding="utf-8")
    if args.dry_run:
        return
    results = run(trials, lambda t: send(url, key, build_request(t, model, args.route, args.effort)), args.max_cost)
    print(f"{model} via {args.provider}\n\n{report(results)}")
    if args.save:
        summary = {"model": model, "provider": args.provider, "route": args.route,
                   "effort": args.effort, "which": args.which, "seed": seed, "results": results}
        (args.save / "results.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
