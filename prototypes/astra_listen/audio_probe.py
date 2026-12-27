"""Isolated, opt-in MCP audio transport experiment; no REAPER or network access."""
import argparse
import io
import json
import math
from pathlib import Path
import secrets
import struct
import wave

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Audio

MAX_BYTES = 2 * 1024 * 1024
MAX_SECONDS = 2
RATE = 24000


def make_probe(count: int, high: bool) -> bytes:
    """Non-musical diagnostic signal: 1–4 identical short bursts."""
    if count not in (1, 2, 3, 4):
        raise ValueError("invalid burst count")
    frequency = 880 if high else 220
    frames = bytearray()
    for i in range(int(RATE * 2)):
        t = i / RATE
        k = int(t / 0.4)
        local = t - k * 0.4 - 0.08
        envelope = min(1.0, max(0.0, local / 0.01),
                       max(0.0, (0.18 - local) / 0.01)) if k < count else 0
        frame = round(8192 * envelope * math.sin(2 * math.pi * frequency * t))
        frames.extend(struct.pack("<h", frame))
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(frames)
    return out.getvalue()


def read_capture(path: Path) -> bytes:
    """Load only the file explicitly selected by the local operator at startup."""
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("capture exceeds byte limit")
    with wave.open(io.BytesIO(data), "rb") as wav:
        channels, width, rate, frames, _, _ = wav.getparams()
        if (channels not in (1, 2) or width != 2 or not 8000 <= rate <= 192000
                or not 0 < frames <= rate * MAX_SECONDS):
            raise ValueError("expected at most two seconds of mono/stereo PCM16 WAV")
        if len(wav.readframes(frames)) != frames * channels * width:
            raise ValueError("truncated PCM data")
    return data


def build_server(answer_file: Path, capture: bytes | None = None) -> FastMCP:
    server = FastMCP("Astra Listen isolated audio probe")

    @server.tool(structured_output=False)
    def diagnostic_audio() -> Audio:
        """Return a blinded non-musical diagnostic recording as actual audio."""
        count = secrets.randbelow(4) + 1
        high = bool(secrets.randbelow(2))
        data = make_probe(count, high)
        # The operator checks this separately, after the model answers.
        # Never return the expected answer, a file path, or metrics to the model.
        # Exclusive creation prevents overwriting another file; use a new path
        # for each session and call this diagnostic tool only once.
        with answer_file.open("x", encoding="utf-8") as f:
            json.dump({"bursts": count, "pitch": "high" if high else "low"}, f)
        return Audio(data=data, format="wav")

    if capture is not None:
        @server.tool(structured_output=False)
        def selected_capture() -> Audio:
            """Return the short WAV explicitly selected by the local operator."""
            return Audio(data=capture, format="wav")

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--answer-file", required=True, type=Path,
                        help="new local file for the diagnostic ground truth")
    parser.add_argument("--wav", type=Path,
                        help="optional explicitly authorized PCM16 WAV to expose")
    args = parser.parse_args()
    if args.answer_file.exists():
        parser.error("answer file already exists; use a new filename")
    capture = read_capture(args.wav) if args.wav else None
    build_server(args.answer_file, capture).run(transport="stdio")


if __name__ == "__main__":
    main()
