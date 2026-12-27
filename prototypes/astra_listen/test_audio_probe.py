"""Run: python -m unittest discover -s prototypes/astra_listen -v"""
import asyncio
import base64
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import wave

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from audio_probe import make_probe, read_capture, RATE, MAX_BYTES

HERE = Path(__file__).resolve().parent


def analyze_signal(data):
    """Independent reference decoder; not registered as a server tool."""
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getparams()[:4] == (1, 2, RATE, RATE * 2)
        samples = struct.unpack("<" + "h" * RATE * 2, wav.readframes(RATE * 2))
    bursts = sum(
        max(abs(v) for v in samples[int((k * .4 + .1) * RATE):
                                     int((k * .4 + .24) * RATE)]) > 4000
        for k in range(5)
    )
    first = samples[int(.1 * RATE):int(.24 * RATE)]
    crossings = sum(a <= 0 < b for a, b in zip(first, first[1:]))
    return {"bursts": bursts, "pitch": "high" if crossings > 70 else "low"}


class ProbeTests(unittest.TestCase):
    def test_all_eight_diagnostic_variants(self):
        for count in range(1, 5):
            for high in (True, False):
                with self.subTest(count=count, high=high):
                    self.assertEqual(analyze_signal(make_probe(count, high)),
                                     {"bursts": count, "pitch": "high" if high else "low"})

    def test_capture_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.wav"
            good = make_probe(2, True)
            path.write_bytes(good)
            self.assertEqual(read_capture(path), good)
            path.write_bytes(good[:-1024])
            with self.assertRaises(ValueError):
                read_capture(path)
            path.write_bytes(b"x" * (MAX_BYTES + 1))
            with self.assertRaises(ValueError):
                read_capture(path)
            path.write_bytes(b"not a wav")
            with self.assertRaises((wave.Error, EOFError)):
                read_capture(path)

    def test_real_stdio_round_trip(self):
        async def run(directory):
            answer = Path(directory) / "expected.json"
            source = Path(directory) / "selected.wav"
            original = make_probe(3, False)
            source.write_bytes(original)
            server = StdioServerParameters(
                command=sys.executable,
                args=[str(HERE / "audio_probe.py"), "--answer-file", str(answer),
                      "--wav", str(source)],
            )
            async with stdio_client(server) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools},
                                     {"diagnostic_audio", "selected_capture"})
                    result = await session.call_tool("diagnostic_audio", {})
                    self.assertFalse(result.isError)
                    self.assertEqual(len(result.content), 1)
                    audio = result.content[0]
                    self.assertEqual((audio.type, audio.mimeType), ("audio", "audio/wav"))
                    self.assertEqual(analyze_signal(base64.b64decode(audio.data)),
                                     json.loads(answer.read_text()))
                    expected = answer.read_bytes()
                    result = await session.call_tool("diagnostic_audio", {})
                    self.assertTrue(result.isError)
                    self.assertEqual(answer.read_bytes(), expected)
                    result = await session.call_tool("selected_capture", {})
                    self.assertFalse(result.isError)
                    self.assertEqual(len(result.content), 1)
                    self.assertEqual(result.content[0].type, "audio")
                    self.assertEqual(base64.b64decode(result.content[0].data), original)
        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(run(directory))


if __name__ == "__main__":
    unittest.main()
