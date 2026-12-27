# Astra REAPER — Initial Technical Audit

Date: 2026-12-27  
Repository: [HoudiMoudi/astra-reaper-mcp](https://github.com/HoudiMoudi/astra-reaper-mcp)  
Upstream: [xDarkzx/Reaper-MCP](https://github.com/xDarkzx/Reaper-MCP)

## Executive summary

The fork is a suitable foundation for an Astra-oriented REAPER assistant. It already provides a substantial local REAPER control surface, MIDI authoring/editing tools, FX-chain operations, project rendering, and offline audio measurements.

The most important gap is exactly the one this project intends to address: **the current audio-analysis module analyses rendered files; it does not capture or deliver raw audio from an arbitrary point in a live FX chain.**

Recommended direction: preserve the existing Python/FastMCP + Lua bridge, add new isolated modules for listen-point management and audio capture, and build a separate transparent audio-tap plugin. Do not rewrite the existing IPC or replace the current analysis tools.

## Repository and upstream state

- Public fork of `xDarkzx/Reaper-MCP`; default branch `main`.
- At the time of this audit, the fork's `main` and upstream's `main` resolve to the same commit: `13faaa4e98ae0a126dffc086af9df1b65e6433dd`.
- The fork therefore starts without a detected commit divergence from upstream.
- GitHub reports Apache-2.0. Preserve upstream copyright and license notices in derivative files.
- GitHub Issues are currently disabled (`has_issues: false`). Use documentation and pull requests for planning until Issues are enabled.

## Existing architecture

```text
MCP client
   │ stdio / JSON-RPC
   ▼
Python FastMCP server
   │ command.json / response.json in shared temp directory
   ▼
REAPER ReaScript (Lua, deferred loop)
   │
   ▼
REAPER API
```

Confirmed in `docs/ARCHITECTURE.md`, `reaper_mcp/main.py`, `reaper_mcp/reaper_client.py`, `reaper_mcp/tool_registry.py`, and `reaper_scripts/reaper_mcp_server.lua`:

- MCP transport is stdio; the Python server does not expose a listening network port.
- Python and Lua communicate through atomic file-based IPC in a shared temporary directory. On Windows this is under `%TEMP%\\reaper_mcp`.
- The Lua ReaScript runs inside REAPER's deferred UI loop, maintains a heartbeat, dispatches explicit command handlers, and writes responses.
- The client has heartbeat checks, timeouts, command history, and a cross-process mutex around the file-based request/response round trip.
- Tool modules are dynamically discovered from `reaper_mcp/tools/`. A module with a `register(mcp)` function can add tools without changing the central registry.
- Built-in profiles include full, composition, mixing, analysis, and minimal. Profiles filter tool modules and instruction packs.
- The Lua bridge contains explicit static handlers. Keep this design; do not introduce dynamic Lua execution for new features.

### Windows-specific operational note

Run the MCP Python process as native Windows Python alongside native Windows REAPER. The existing client explicitly detects the common WSL/native-Windows temp-directory mismatch. Avoid running this local integration from WSL unless IPC is deliberately redesigned.

## Existing capabilities relevant to Astra

### REAPER and FX control

The repository already has tools for project, track, item, routing, transport, FX chains and parameters. Relevant examples include:

- `fx_get_chain`, `fx_get_params`, `fx_add`, `fx_move`, `fx_enable`, `fx_disable`, and `fx_remove_batch`.
- The master track is addressed with track index `-1` in the FX tools.
- `fx_move` can reposition an existing FX within a chain.

This is enough to build a workflow that discovers a compressor and inserts a tap immediately before or after it, once a suitable tap plugin and safe insertion/removal logic exist.

### MIDI authoring and arrangement

The current MIDI surface is useful for multi-voice arrangements:

- `get_track_instruments` identifies tracks and detected VSTi instruments.
- `analyze_score` inspects existing MIDI note data.
- `compose_arrangement` writes small arrangements from shorthand or JSON.
- `midi_insert_notes_batch` performs larger note batches on a MIDI item.
- `midi_insert_cc` and `rewrite_cc` write controller events and curves.
- Program Change / Bank Select tools are present.
- `midi_list_programs` can inspect program names exposed by an instrument.
- Composition instructions include shorthand for notes, dynamics, CC curves, and keyswitches; there is also a BBC Spitfire reference pack.

Important constraints:

- MIDI note positions are expressed in seconds at the MCP tool boundary and converted by the Lua bridge.
- Batch writes are capped to protect REAPER's main thread (currently up to 10,000 notes per track and 50,000 notes per call).
- `compose_arrangement` deliberately guards larger writes; bulk writing should use dedicated batch MIDI tools.
- Reading arbitrary CC event streams is intentionally omitted to avoid huge tool responses. The system can write CC curves but is not a general CC inspector.

**Audio-to-MIDI limitation:** these tools author and edit MIDI; they do not transcribe a polyphonic audio recording into notes. An instrumental-to-arrangement workflow needs a separate analysis/transcription/planning stage before the MIDI tools can write the resulting voices.

### Existing audio rendering and analysis

- `project_export_audio` can render the master mix or selected tracks as stems to files.
- `analysis_tools.py` reads rendered WAV files from disk using optional dependencies: NumPy, SoundFile, pyloudnorm, and SciPy.
- Current analyses include loudness/true peak, clipping, silence, peak candidates, region QC, frequency spectrum, and stereo field.
- These tools return objective measurements. They do not return audio samples to the model, and do not capture a live signal at an arbitrary FX-chain position.

Rendering and measurement are useful existing foundations, but are not a substitute for a model actually receiving audio.

## Initial risks and design constraints

1. **Real-time audio safety:** never perform file I/O, network I/O, blocking locks, or heap allocation in the plugin's audio callback.
2. **Synchronization:** pre/post captures must refer to the same project-time interval and account for plugin delay compensation and capture boundaries.
3. **FX-chain integrity:** insertion and cleanup must preserve the user's FX order, enabled states, presets, parameters, and routing. Never silently remove user FX.
4. **MCP payload size:** do not put large PCM payloads into normal tool results. Return capture IDs and metadata, then use a separate supported audio-delivery path.
5. **Audio delivery to the model:** an MCP server returning a local WAV path does not guarantee that ChatGPT/Codex can hear the file. The chosen client must explicitly support the audio-input workflow.
6. **Locality and privacy:** REAPER, project files, capture buffers, and the bridge should remain local. If audio is submitted to a hosted model, make that transfer explicit and user-controlled.
7. **Cross-platform plugin build:** REAPER currently runs on Windows. Start with a Windows VST3 build while keeping the plugin core portable where practical.

## Recommended architectural boundary

- Existing REAPER MCP server: project inspection and DAW commands.
- Listen-point manager: insert, identify, arm, trigger, and remove capture points.
- Astra Listen plugin: transparent audio tap at its exact position in the FX chain.
- Audio bridge: move PCM from plugin to local capture storage safely.
- Audio session manager: group synchronized captures with project/track/FX metadata.
- Audio analysis: existing offline metrics plus future comparisons.
- AI client integration: model/client-specific delivery of selected recordings.

## Audit conclusion

Use this fork as the foundation. Retain its current REAPER IPC and MIDI/FX modules. The first new engineering work should be a minimal proof of concept for capturing stereo PCM at one FX-chain position, then two synchronized points around a compressor. Do not start by building a continuous cloud audio stream or rewriting the MCP transport.
