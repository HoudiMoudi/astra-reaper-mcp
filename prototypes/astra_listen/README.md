# Astra Listen — isolated feasibility spike

Status: experimental, **not installed**, not a production plug-in. This is an early
gate for the design in [ASTRA_AUDIO_CAPTURE_DESIGN](../../docs/ASTRA_AUDIO_CAPTURE_DESIGN.md).
No existing REAPER MCP tool, MIDI logic, FX behavior or package configuration is
changed. The spike is deliberately isolated.

## What we are testing first

1. Can a bounded REAPER JSFX tap copy actual stereo samples at the chosen point
   in an FX chain, without altering the signal?
2. Can a Python MCP server return a short recording as audio, not a filename?
3. Can the intended client/model actually interpret that audio? An MCP result
   accepted by an SDK is **not** evidence that a hosted model hears it.

REAPER documents named JSFX shared memory and Lua access to that memory; its
AudioAccessor reads pre-FX samples, so it is not sufficient for arbitrary
post-FX-chain taps. The MCP specification defines an audio content type.
Use that type for bounded, explicit delivery of a completed clip, never for
real-time capture/control. A local MCP server doesn't itself upload or use a
network connection; the configured client may forward results to its provider.
Do not supply a personal or unreleased recording until the workflow and its
privacy implications are understood.

## A. Audio delivery test (no REAPER required)

Python 3.10+; tested with Python 3.12 and MCP SDK 1.29.0. For this isolated
experiment, create a separate environment and use the tested version (do not
upgrade or modify the existing REAPER MCP installation).

Windows PowerShell, from repository root:

```powershell
py -3 -m venv .venv-listen
.\.venv-listen\Scripts\python.exe -m pip install "mcp==1.29.0"
.\.venv-listen\Scripts\python.exe -m unittest discover -s prototypes/astra_listen -v
```

For a local Codex CLI client, for example:

```powershell
$python = (Resolve-Path .\.venv-listen\Scripts\python.exe).Path
$probe = (Resolve-Path .\prototypes\astra_listen\audio_probe.py).Path
$answer = Join-Path $env:TEMP ("astra-answer-" + [guid]::NewGuid() + ".json")
codex mcp add astra-listen-spike -- $python $probe --answer-file $answer
```

Start a fresh client session with the server enabled. Ask the model to call
`diagnostic_audio` once and report only the number of short bursts (1–4) and
their pitch (low/high). Ask it not to access any files, base64 representations,
logs, code or other tools to infer the answer, and to state if audio is
unavailable. Check the ground-truth file **after** the model responds:

```powershell
Get-Content $answer
```

The expected answer is randomized and is not included in the tool response.
Each server setup permits one diagnostic call per new answer filename. For
repeated trials, remove/re-add the isolated server with a fresh answer path and
restart the client session. Run at least four blind trials, vary the exact
client/model, and note failures honestly. A single correct guess is not
proof. A client that exposes only text/base64 or permits byte analysis can
still report correct results without auditory model input, so inspect its
documented audio handling and distinguish these cases where possible.

When finished, remove the experimental server:
`codex mcp remove astra-listen-spike`.

## A2. Listening test over an API (no REAPER, no MCP client)

`listen_probe.py` sends generated sounds straight to an audio model and scores
what it hears. This avoids the question of whether an MCP client passes audio
on. Each round is 14 blind requests: counting beeps, left/right/centre, and
pairs of the same loop where one thing was changed (EQ, reverb, compression,
width, or nothing), at a strong and a subtle setting. Pairs are matched in
loudness and their order is random. No recording of yours is ever sent.

```powershell
pip install -e ".[analysis]"
python prototypes/astra_listen/listen_probe.py --dry-run --save clips
$env:OPENROUTER_API_KEY = "..."   # never commit this
python prototypes/astra_listen/listen_probe.py --rounds 3 --save results
```

`--provider openai` uses `OPENAI_API_KEY` instead, `--model` tries another
model, `--which` asks the direct question, and `--max-cost` (default $2) stops sending once that much is spent.
Listen to the saved clips yourself too: a change you can't hear is not a fair
question for the model. `expected.json` holds the answers.

### Results, 2027-01-02: GPT-6.3 Astra over OpenRouter, seed 20270102

Synthetic loops, loudness-matched, about half a cent per request or less.

| Change | "Which clip is ...?" strong / subtle (guessing 4 of 8) | "What changed?" strong / subtle (guessing 9%) |
|---|---|---|
| More compressed | 8/8, 8/8 | 4/4, 0/4 |
| More reverb | 8/8, 8/8 | 4/4, 3/4 |
| Brighter | 8/8, 7/8 | 0/4, 0/4 |
| More bass | 5/8, 5/8 | 0/4, 0/4 |
| Wider | 3/8, 6/8 | 0/4, 0/4 |

A later run through `listen_compare` showed false positives: with only
compression added, it also heard more reverb and more brightness, in both clip
orders. Ask only about the quality that was changed.

It answered "centre" for every left or right beep, and "identical" for all
eight identical pairs. So: ask about one named quality, not "what changed?",
and take bass and stereo width from the analysis tools. The samples are small
and the sounds are synthetic, so repeat this on real material before relying
on it. Run one test at a time: OpenRouter reserves credit for requests in
flight and refuses more with HTTP 402.

## B. REAPER capture test (Windows PC, disposable project)

1. REAPER: Options → Show REAPER resource path in explorer/finder. Copy
   `Astra_Listen_Spike.jsfx` to its `Effects` directory. Refresh the FX list
   or restart REAPER if necessary.
2. Open a **single disposable project tab**. Close other projects using the
   tap. Add exactly one tap to a stereo test track. Use known test signals
   or user-owned audio only. Insert before or after the FX you want to test.
3. Actions → Show action list → New action → Load ReaScript; select
   `capture_once.lua`. Use a non-looping test signal of at least several
   seconds, with no seek, rate change, recording or active project switch.
4. Start playback, invoke the action and accept its local-capture prompt.
   Keep playback running and don't change FX until it finishes. The script
   saves a one-second PCM16 stereo WAV in the REAPER resource directory and
   reports its precise path and any source samples outside [-1, 1].
5. Import that file into the disposable project and inspect/listen to it.
   Compare it with a known signal, inspect both channels, and test bypassed
   versus enabled null behavior using an otherwise deterministic signal.
   Repeat at 44.1/48/96 kHz and with a known attenuating FX before the tap.
6. Remove the tap and test action when done; delete the test WAVs when no
   longer required.

For a model-delivery trial, configure the isolated server as in A, also
passing `--wav "C:\\path\\to\\the\\test.wav"` *at startup*. The
`selected_capture` tool is then exposed; it has no arbitrary path argument.
It returns only the bytes of that specifically chosen WAV (one or two
channels, PCM16, <=2 seconds, <=2 MiB). Without `--wav` the server exposes
only generated diagnostic audio. Restart the server to choose a different
file. Do not expose user recordings by default.

## Implementation boundaries

- Named `gmem` is shared across instances, not a security boundary. One
  JSFX instance, one Lua action and one project tab only. No instance
  discovery, multi-instance protection, or synchronized pre/post yet.
- The tap waits for a request at block boundaries and copies one second of
  interleaved stereo samples; it never writes to the input/output sample
  variables. Shared memory publication is a simple token handshake, not a
  verified real-time-safe atomic protocol. No file I/O on the JSFX sample
  callback; Lua writes in chunks outside it.
- The experimental WAV uses PCM16, clips any overs, does not normalize, and
  is not a lossless capture of the original floating-point signal.
- The request can time out if REAPER isn't processing audio or the tap is
  suspended. Stopped transport or sample-rate changes are rejected when
  observed, but seeks, loops, offline rendering, tab switches and
  host resets are not reliably detected. Do not use this for real sessions.
  If a crash leaves a request stuck, restart REAPER with the disposable
  project rather than attempting simultaneous capture.
- No actual JSFX execution, timing, dropout, delay compensation, bit-perfect
  pass-through, or client-to-model auditory interpretation has been verified.
  Native VST3 remains a candidate for a production tap with stable identities,
  preallocated buffers, and synchronized pre/post sessions. Keep the capture
  backend independent of the delivery method.

## Verification completed remotely

- Python 3.12 / MCP SDK 1.29.0: all three unittest cases passed.
  They cover all eight diagnostic variants, bad/oversized/truncated WAV
  rejection, and an actual stdio MCP client/server round trip including
  the audio MIME type, byte equality for the selected clip and refusal
  to overwrite the diagnostic answer file.
- Lua 5.4: syntax-load succeeded and the mocked REAPER capture/export
  action test passed (WAV header, sample values, clipping, malformed
  metadata, timeout and busy guard). Mock data is not actual audio capture.
  To repeat with a standalone Lua 5.3+ interpreter, use an empty, writable
  temporary directory: `lua prototypes/astra_listen/test_capture_mock.lua TEMP_DIR`.

Next gates: real client blind trials and single-tap host validation.
If either fails, revise that boundary before integrating the upstream
MCP server or writing the production VST3.

## References

- [JSFX language and shared memory](https://www.reaper.fm/sdk/js/basiccode.php)
- [JSFX variables](https://www.reaper.fm/sdk/js/vars.php)
- [ReaScript API (gmem and AudioAccessor)](https://www.reaper.fm/sdk/reascript/reascripthelp.html)
- [MCP tool result audio content, 2025-06-18](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)
- [Codex MCP client configuration](https://developers.openai.com/codex/mcp)
