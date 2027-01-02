"""Before/after listening: measured here, heard by an audio model.

Two ways to get ears on a pair of renders:
  - listen_compare measures both, and can ask an audio model over an API.
    For assistants that can't hear, such as Claude.
  - listen_direct hands the clips to the connected model itself. For models
    that take audio input, such as GPT-6.3 Astra. Needs no API key.

What the API questions are limited to comes from a blind test, see
prototypes/astra_listen/README.md.
"""

import asyncio
import io
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Audio

from reaper_mcp import listening
from reaper_mcp.tools import analysis_tools
from reaper_mcp_shared.error_codes import ReaperMCPError, ErrorCode

if analysis_tools._AVAILABLE:
    import numpy as np
    import pyloudnorm as pyln
    import soundfile as sf
    from scipy import signal

MIN_SECONDS, MAX_SECONDS = 1.0, 20.0
MAX_RATE = 48000
TARGET_LUFS = -23.0
MAX_QUESTIONS = 6

# Qualities Astra told apart in the blind test, and how each is asked.
QUALITIES = {
    "compression": "more compressed",
    "reverb": "more reverb",
    "brightness": "brighter",
}
# It did no better than guessing on these, so they are never asked.
MEASURED_ONLY = {"bass": "bass_change_db", "width": "width_change_db", "stereo": "width_change_db",
                 "stereo width": "width_change_db", "loudness": "loudness_change_db",
                 "volume": "loudness_change_db"}

# A rough upper figure: the blind test paid about $0.004 per question.
ESTIMATE_PER_REQUEST_USD = 0.01

_spent_usd = 0.0


def _load_clip(path: str):
    """A render as stereo samples, at most 48 kHz and MAX_SECONDS long."""
    samples, rate = analysis_tools._load_wav(path)
    if samples.ndim == 1:
        samples = np.stack([samples, samples], axis=1)
    if samples.shape[1] != 2:
        raise ReaperMCPError(ErrorCode.INVALID_FORMAT, f"{path} has {samples.shape[1]} channels, expected 1 or 2")
    seconds = len(samples) / rate
    if not MIN_SECONDS <= seconds <= MAX_SECONDS + 0.05:
        raise ReaperMCPError(
            ErrorCode.VALUE_OUT_OF_RANGE,
            f"{path} is {seconds:.1f} s long, expected {MIN_SECONDS:.0f} to {MAX_SECONDS:.0f} s. Render one "
            "section with project_export_audio(start=..., end=..., raw=True).",
        )
    if rate > MAX_RATE:
        samples, rate = signal.resample_poly(samples, MAX_RATE, rate, axis=0), MAX_RATE
    return samples, rate


def _loudness(samples, rate: int, path: str) -> float:
    lufs = pyln.Meter(rate).integrated_loudness(samples)
    if not np.isfinite(lufs):
        raise ReaperMCPError(ErrorCode.COMMAND_FAILED, f"{path} is silent, check the render")
    return lufs


def _load_pair(before_path: str, after_path: str):
    """Both clips at the same loudness, plus their rate and loudness change.

    Level matching matters: the louder of two versions tends to sound better.
    """
    before, rate = _load_clip(before_path)
    after, after_rate = _load_clip(after_path)
    if rate != after_rate:
        raise ReaperMCPError(ErrorCode.INVALID_FORMAT, f"Sample rates differ: {rate} and {after_rate} Hz")
    if abs(len(before) - len(after)) > 0.1 * rate:
        raise ReaperMCPError(
            ErrorCode.INVALID_PARAMETER,
            "The clips differ in length. Render both with the same start and end.",
        )
    length = min(len(before), len(after))
    before, after = before[:length], after[:length]
    lufs = _loudness(before, rate, before_path), _loudness(after, rate, after_path)
    before, after = (x * 10 ** ((TARGET_LUFS - loud) / 20) for x, loud in zip((before, after), lufs))
    # Very spiky audio can pass full scale: turn both down by the same amount.
    scale = min(1.0, 0.98 / max(np.abs(before).max(), np.abs(after).max()))
    return before * scale, after * scale, rate, lufs[1] - lufs[0]


def _db(ratio) -> float:
    return float(20 * np.log10(ratio + 1e-9))


def _band_db(samples, rate, low, high) -> float:
    power = (np.abs(np.fft.rfft(samples, axis=0)) ** 2).sum(axis=1)
    f = np.fft.rfftfreq(len(samples), 1 / rate)
    return _db(np.sqrt(power[(f >= low) & (f < high)].sum() / len(samples)))


def _width_db(samples) -> float:
    left, right = samples[:, 0], samples[:, 1]
    middle = np.sqrt(((left + right) ** 2).mean())
    return max(-60.0, _db(np.sqrt(((left - right) ** 2).mean()) / (middle + 1e-9)))


def _crest_db(samples) -> float:
    return _db(np.abs(samples).max() / np.sqrt((samples ** 2).mean()))


def measure_change(before, after, rate, loudness_change) -> dict:
    """After minus before, in dB. All but loudness are taken level-matched."""
    def change(fn, *args):
        return round(fn(after, *args) - fn(before, *args), 2)

    return {
        "loudness_change_db": round(float(loudness_change), 2),
        "bass_change_db": change(_band_db, rate, 20, 150),
        "treble_change_db": change(_band_db, rate, 4000, rate / 2),
        "width_change_db": change(_width_db),
        "crest_factor_change_db": change(_crest_db),
    }


def _to_wav(samples, rate) -> bytes:
    out = io.BytesIO()
    sf.write(out, samples, rate, format="WAV", subtype="PCM_16")
    return out.getvalue()


def parse_questions(questions: str) -> dict:
    """Comma-separated qualities -> {name: wording}. Refuses ones better measured."""
    names = list(dict.fromkeys(q.strip().lower() for q in questions.split(",") if q.strip()))
    if not 1 <= len(names) <= MAX_QUESTIONS:
        raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, f"Give 1 to {MAX_QUESTIONS} qualities, got {len(names)}")
    for name in names:
        if name in MEASURED_ONLY:
            raise ReaperMCPError(
                ErrorCode.INVALID_PARAMETER,
                f"'{name}' is not asked, the model only guesses at it. Read {MEASURED_ONLY[name]} instead.",
            )
        if len(name) > 60:
            raise ReaperMCPError(ErrorCode.VALUE_OUT_OF_RANGE, f"Quality too long (60 characters max): {name[:60]}...")
    return {name: QUALITIES.get(name, name) for name in names}


def _budget_usd() -> float:
    raw = os.environ.get("REAPER_MCP_LISTEN_MAX_USD", "1")
    try:
        return float(raw)
    except ValueError:
        raise ReaperMCPError(
            ErrorCode.INVALID_PARAMETER, f"REAPER_MCP_LISTEN_MAX_USD is not a number: {raw}") from None


def _api_settings():
    """(name, url, key, model) from the environment, or None when not set up."""
    name = os.environ.get("REAPER_MCP_LISTEN_PROVIDER", "").strip().lower()
    if not name:
        return None
    if name not in listening.PROVIDERS:
        raise ReaperMCPError(
            ErrorCode.INVALID_PARAMETER,
            f"REAPER_MCP_LISTEN_PROVIDER must be one of {', '.join(listening.PROVIDERS)}, got {name}",
        )
    url, key_name, model = listening.PROVIDERS[name]
    key = os.environ.get(key_name, "").strip()
    if not key:
        raise ReaperMCPError(ErrorCode.MISSING_PARAMETER, f"{key_name} is not set for the {name} provider")
    return name, url, key, os.environ.get("REAPER_MCP_LISTEN_MODEL", "").strip() or model


def _verdict(first, second) -> str:
    """Combine the answer for (before, after) with the one for (after, before)."""
    if first is None or second is None:
        return "no_answer"
    heard = {"a": "before", "b": "after"}[first], {"a": "after", "b": "before"}[second]
    return heard[0] if heard[0] == heard[1] else "unclear"


def ask_model(before_wav, after_wav, wordings, settings) -> dict:
    """Ask every question in both clip orders. Blocking, run it in a thread."""
    name, url, key, model = settings
    # Unreleased music: only use hosts that don't keep prompts for training.
    provider = {"data_collection": "deny"} if name == "openrouter" else None

    def ask(job):
        wording, clips = job
        question = (f"These are two versions of the same passage, matched in loudness. "
                    f"Which clip is or has {wording}? One of them is.")
        try:
            response = listening.send(
                url, key, listening.build_body(model, clips, question, ["a", "b"], provider))
        except listening.ListeningError as e:
            return None, 0.0, str(e)
        return listening.read_answer(response, ["a", "b"]), listening.cost_of(response), None

    jobs = [(wording, clips) for wording in wordings.values()
            for clips in ((before_wav, after_wav), (after_wav, before_wav))]
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(ask, jobs))
    heard = {name: {"more_in": _verdict(replies[2 * i][0], replies[2 * i + 1][0]), "blind_tested": name in QUALITIES}
             for i, name in enumerate(wordings)}
    errors = sorted({error for _, _, error in replies if error})
    return {"heard": heard, "model": model, "cost_usd": round(sum(cost for _, cost, _ in replies), 4),
            **({"errors": errors} if errors else {})}


def register(mcp: FastMCP):
    if not analysis_tools._AVAILABLE:
        sys.stderr.write(
            f"\n[reaper-mcp] Listening tools disabled, missing dependency: {analysis_tools._IMPORT_ERROR}\n")
        return

    @mcp.tool()
    async def listen_compare(
        before_path: str,
        after_path: str,
        questions: str = "",
        upload: bool = False,
    ) -> dict:
        """Compare two renders of the same section, for assistants that can't hear.

        If you can take audio input yourself, use listen_direct instead.

        Always returns free local measurements (after minus before). With
        upload=True it also sends both clips, level-matched, to an audio
        model and asks which one has more of each quality. Every question is
        asked twice with the clips swapped; `more_in` is "before", "after",
        or "unclear" when the two answers disagree.

        Render both clips with project_export_audio(start=.., end=.., raw=True)
        and the same start and end, 1 to 20 seconds. Two agreeing answers can
        still be luck, so check them against the measurements and never
        change a mix on one answer alone. Ask only about what you changed:
        in a test where just compression was added, the model also claimed
        more reverb and more brightness.

        Args:
            before_path: Render before the change.
            after_path: Render after the change.
            questions: Needed for upload. Comma-separated qualities, up to 6,
                each costing about a cent or less. "compression",
                "reverb" and "brightness" passed a blind test. Others, such
                as "punchier drums", are allowed but unproven. Bass, width
                and loudness are only measured.
            upload: Send the clips to the audio model. This costs money and
                the audio leaves the user's computer: ask the user first.
        """
        global _spent_usd
        wordings = parse_questions(questions) if questions or upload else {}
        before, after, rate, loudness_change = await asyncio.to_thread(_load_pair, before_path, after_path)
        result = {"measured": measure_change(before, after, rate, loudness_change)}

        # The same bytes would be sent twice. Usually a change that never took.
        before_wav, after_wav = _to_wav(before, rate), _to_wav(after, rate)
        if before_wav == after_wav:
            return {**result, "uploaded": False, "note": "The clips are identical apart from level. Nothing to ask."}

        settings = _api_settings()
        if settings is None:
            if upload:
                raise ReaperMCPError(
                    ErrorCode.MISSING_PARAMETER,
                    "Uploading is off. The user turns it on by setting REAPER_MCP_LISTEN_PROVIDER "
                    "(openrouter or openai) and that provider's API key in the server's environment.",
                )
            return {**result, "uploaded": False, "note": "Measured only. No audio model is set up."}

        estimate = 2 * max(1, len(wordings)) * ESTIMATE_PER_REQUEST_USD
        if not upload:
            return {**result, "uploaded": False, "estimated_cost_usd": round(estimate, 2),
                    "note": f"Measured only. Ask the user before sending the clips to {settings[0]} (upload=True)."}
        budget = _budget_usd()
        if _spent_usd + estimate > budget:
            raise ReaperMCPError(
                ErrorCode.COMMAND_REJECTED,
                f"This could pass the listening budget: ${_spent_usd:.2f} of ${budget:.2f} spent since the "
                "server started. Use the measurements, or the user can raise REAPER_MCP_LISTEN_MAX_USD.",
            )
        # Reserve first, so calls running side by side can't pass the budget.
        _spent_usd += estimate
        cost = estimate
        try:
            answer = await asyncio.to_thread(ask_model, before_wav, after_wav, wordings, settings)
            cost = answer["cost_usd"]
        finally:
            _spent_usd += cost - estimate
        return {**result, "uploaded": True, **answer, "spent_usd": round(_spent_usd, 4), "budget_usd": budget}

    @mcp.tool(structured_output=False)
    async def listen_direct(path: str, compare_path: str = "") -> list:
        """Listen to one render, or a before/after pair, with your own ears.

        Only for models that take audio input, such as GPT-6.3 Astra. If you
        can't hear the result, don't guess: use listen_compare. Needs no API
        key, but your client passes the audio on to your model's provider.

        Render with project_export_audio(start=.., end=.., raw=True), 1 to 20
        seconds. A pair is level-matched first. Compare one named quality at
        a time ("which is brighter?"), and take bass and stereo width from
        the measurements: audio models are unreliable on those.

        Args:
            path: The render, or the "before" render of a pair.
            compare_path: Optional "after" render of the same section.
        """
        if not compare_path:
            samples, rate = await asyncio.to_thread(_load_clip, path)
            peak = np.abs(samples).max()
            return ["The render, at its own level:", Audio(data=_to_wav(samples / max(1.0, peak), rate), format="wav")]
        before, after, rate, change = await asyncio.to_thread(_load_pair, path, compare_path)
        return [
            f"Level-matched pair. Measured change (after minus before): "
            f"{measure_change(before, after, rate, change)}\nClip 1, before:",
            Audio(data=_to_wav(before, rate), format="wav"),
            "Clip 2, after:",
            Audio(data=_to_wav(after, rate), format="wav"),
        ]
