"""listen_compare and listen_direct: measuring, consent, budget and verdicts."""

import asyncio
import base64
import io
import json
import urllib.error

import pytest

np = pytest.importorskip("numpy")
sf = pytest.importorskip("soundfile")
pytest.importorskip("pyloudnorm")

from mcp.server.fastmcp import FastMCP  # noqa: E402

from reaper_mcp import listening  # noqa: E402
from reaper_mcp.tools import listening_tools as lt  # noqa: E402
from reaper_mcp_shared.error_codes import ReaperMCPError  # noqa: E402

RATE = 48000


def noise(seconds=2.0, rate=RATE, gain=0.1):
    return np.random.default_rng(0).standard_normal((int(seconds * rate), 2)) * gain


@pytest.fixture
def wav(tmp_path):
    def write(name, samples, rate=RATE):
        path = tmp_path / name
        sf.write(path, samples, rate, subtype="FLOAT")
        return str(path)
    return write


@pytest.fixture
def call(monkeypatch):
    for name in ("REAPER_MCP_LISTEN_PROVIDER", "REAPER_MCP_LISTEN_MODEL", "REAPER_MCP_LISTEN_MAX_USD",
                 "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lt, "_spent_usd", 0.0)
    mcp = FastMCP("test")
    lt.register(mcp)
    return lambda tool, *args, **kwargs: asyncio.run(mcp._tool_manager.get_tool(tool).fn(*args, **kwargs))


@pytest.fixture
def api(monkeypatch, call):
    """Turn the API on, with a model that always hears more in the darker clip."""
    monkeypatch.setenv("REAPER_MCP_LISTEN_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    sent = []

    def clips_of(body):
        parts = body["input"][0]["content"]
        return [sf.read(io.BytesIO(base64.b64decode(p["audio_url"].split(",")[1])))[0]
                for p in parts if p["type"] == "input_audio"]

    def brightness(x):
        return np.abs(np.diff(x, axis=0)).mean()

    def send(url, key, body, timeout=60):
        sent.append((url, key, body))
        a, b = clips_of(body)
        return reply("a" if brightness(a) < brightness(b) else "b")

    monkeypatch.setattr(listening, "send", send)
    send.sent = sent
    return send


def reply(answer, cost=0.004):
    return {"output": [{"type": "message", "content": [{"text": json.dumps({"answer": answer})}]}],
            "usage": {"cost": cost}}


@pytest.fixture
def pair(wav):
    dry = noise()
    dark = np.cumsum(dry, axis=0) * 0.02 + dry * 0.2
    return wav("before.wav", dry), wav("after.wav", dark - dark.mean(axis=0))


class TestMeasurements:
    def measure(self, call, wav, after):
        return call("listen_compare", wav("a.wav", noise()), wav("b.wav", after))

    def test_level_change_alone_is_reported_as_loudness_only(self, call, wav):
        m = self.measure(call, wav, noise() * 2)["measured"]
        assert m["loudness_change_db"] == pytest.approx(6.02, abs=0.05)
        assert all(abs(v) < 0.05 for k, v in m.items() if k != "loudness_change_db")

    def test_width(self, call, wav):
        x = noise()
        middle, side = x.mean(axis=1), (x[:, 0] - x[:, 1]) / 2
        wider = np.stack([middle + 2 * side, middle - 2 * side], axis=1)
        assert self.measure(call, wav, wider)["measured"]["width_change_db"] == pytest.approx(6.02, abs=0.05)

    def test_bass(self, call, wav):
        x = noise()
        t = np.arange(len(x)) / RATE
        bassy = x + 0.1 * np.sin(2 * np.pi * 60 * t)[:, None]
        m = self.measure(call, wav, bassy)["measured"]
        assert m["bass_change_db"] > 6
        assert m["treble_change_db"] < 0


class TestConsentAndCost:
    def test_nothing_is_sent_without_upload(self, call, api, pair):
        result = call("listen_compare", *pair)
        assert api.sent == []
        assert result["uploaded"] is False
        assert result["estimated_cost_usd"] == 0.02

    def test_upload_needs_a_configured_provider(self, call, pair):
        assert call("listen_compare", *pair)["uploaded"] is False
        with pytest.raises(ReaperMCPError, match="REAPER_MCP_LISTEN_PROVIDER"):
            call("listen_compare", *pair, questions="reverb", upload=True)

    def test_missing_key_and_unknown_provider(self, call, pair, monkeypatch):
        monkeypatch.setenv("REAPER_MCP_LISTEN_PROVIDER", "openai")
        with pytest.raises(ReaperMCPError, match="OPENAI_API_KEY"):
            call("listen_compare", *pair, questions="reverb", upload=True)
        monkeypatch.setenv("REAPER_MCP_LISTEN_PROVIDER", "nope")
        with pytest.raises(ReaperMCPError, match="openrouter, openai"):
            call("listen_compare", *pair, questions="reverb", upload=True)

    def test_identical_clips_are_never_sent(self, call, api, wav):
        result = call("listen_compare", wav("a.wav", noise()), wav("b.wav", noise()), questions="reverb", upload=True)
        assert api.sent == []
        assert "identical" in result["note"]

    def test_budget_counts_real_cost_and_stops_before_sending(self, call, api, pair, monkeypatch):
        monkeypatch.setenv("REAPER_MCP_LISTEN_MAX_USD", "0.025")
        result = call("listen_compare", *pair, questions="reverb", upload=True)
        assert (result["cost_usd"], result["spent_usd"]) == (0.008, 0.008)
        with pytest.raises(ReaperMCPError, match="budget"):
            call("listen_compare", *pair, questions="reverb", upload=True)
        assert len(api.sent) == 2

    def test_failed_requests_give_back_the_reserved_budget(self, call, api, pair, monkeypatch):
        def broken(*args, **kwargs):
            raise listening.ListeningError("HTTP 402: no credit")
        monkeypatch.setattr(listening, "send", broken)
        result = call("listen_compare", *pair, questions="reverb", upload=True)
        assert result["errors"] == ["HTTP 402: no credit"]
        assert result["heard"]["reverb"]["more_in"] == "no_answer"
        assert result["spent_usd"] == 0


class TestAsking:
    def test_swapped_orders_agree_on_the_right_clip(self, call, api, pair):
        result = call("listen_compare", *pair, questions="Reverb, warmer", upload=True)
        assert result["heard"] == {
            "reverb": {"more_in": "after", "blind_tested": True},
            "warmer": {"more_in": "after", "blind_tested": False},
        }
        url, key, body = api.sent[0]
        assert url.startswith("https://openrouter.ai/")
        assert body["model"] == "openai/gpt-6.3-astra"
        assert body["provider"] == {"data_collection": "deny"}
        assert body["store"] is False
        text = json.dumps([p for p in body["input"][0]["content"] if p["type"] == "input_text"])
        assert "before" not in text and "after" not in text and "/" not in text

    def test_a_model_that_always_says_b_is_unclear(self, call, api, pair, monkeypatch):
        monkeypatch.setattr(listening, "send", lambda *a, **k: reply("b"))
        result = call("listen_compare", *pair, questions="reverb", upload=True)
        assert result["heard"]["reverb"]["more_in"] == "unclear"

    @pytest.mark.parametrize("questions", ["", "bass", "reverb, Width", "a,b,c,d,e,f,g", "x" * 61])
    def test_refused_questions(self, call, api, pair, questions):
        with pytest.raises(ReaperMCPError):
            call("listen_compare", *pair, questions=questions, upload=True)
        assert api.sent == []


class TestClips:
    @pytest.mark.parametrize("seconds", [0.5, 21])
    def test_length_limits(self, call, wav, seconds):
        path = wav("x.wav", noise(seconds))
        with pytest.raises(ReaperMCPError, match="start="):
            call("listen_direct", path)

    def test_mismatched_lengths_and_silence(self, call, wav):
        good = wav("a.wav", noise())
        with pytest.raises(ReaperMCPError, match="differ in length"):
            call("listen_compare", good, wav("b.wav", noise(3)))
        with pytest.raises(ReaperMCPError, match="silent"):
            call("listen_compare", good, wav("c.wav", noise() * 0))

    def test_high_sample_rates_are_reduced(self, call, wav):
        audio = call("listen_direct", wav("x.wav", noise(rate=96000), 96000))[1]
        assert sf.info(io.BytesIO(audio.data)).samplerate == 48000

    def test_spiky_audio_is_not_clipped(self, wav):
        x = noise(gain=0.001)
        x[RATE] = 1.0
        before, after, _, _ = lt._load_pair(wav("a.wav", x), wav("b.wav", x * 0.5))
        assert np.abs(before).max() <= 0.981
        assert np.allclose(before, after)


def test_listen_direct_returns_real_audio_blocks_without_any_api(call, wav):
    mcp = FastMCP("test")
    lt.register(mcp)
    args = {"path": wav("a.wav", noise()), "compare_path": wav("b.wav", noise() * 3)}
    content = asyncio.run(mcp.call_tool("listen_direct", args))
    assert [c.type for c in content] == ["text", "audio", "text", "audio"]
    assert content[1].mimeType == "audio/wav"
    first, second = (sf.read(io.BytesIO(base64.b64decode(content[i].data)))[0] for i in (1, 3))
    assert np.allclose(first, second, atol=1e-4)


def test_http_errors_show_only_the_message(monkeypatch):
    calls = []

    def refuse(code):
        def urlopen(request, timeout):
            calls.append(code)
            body = json.dumps({"error": {"message": "no credit"}, "user_id": "user_secret"}).encode()
            raise urllib.error.HTTPError(request.full_url, code, "", {}, io.BytesIO(body))
        return urlopen

    for code, tries in ((402, 1), (502, 2)):
        calls.clear()
        monkeypatch.setattr(listening.urllib.request, "urlopen", refuse(code))
        with pytest.raises(listening.ListeningError) as e:
            listening.send("https://example.com", "k", {})
        assert str(e.value) == f"HTTP {code}: no credit"
        assert len(calls) == tries
