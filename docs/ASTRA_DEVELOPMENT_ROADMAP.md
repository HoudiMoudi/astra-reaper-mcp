# Astra REAPER — Development Roadmap

Status: initial plan  
Host environment: Windows + local REAPER  
Codebase: xDarkzx/Reaper-MCP fork

## Guiding principles

1. Preserve upstream REAPER control and MIDI functionality.
2. Add Astra features as separate modules and packages where possible.
3. Keep the DAW and audio transport local.
4. Keep audio capture independent of the model/client integration.
5. Validate real-time safety and project integrity before adding autonomous workflows.
6. Make project-changing operations explicit, reversible, and auditable.

## Phase 0 — Baseline and audit

- [x] Verify fork ownership, default branch, license, and upstream parent.
- [x] Verify fork `main` matches upstream `main` at the audit commit.
- [x] Map Python FastMCP → file IPC → Lua → REAPER architecture.
- [x] Identify existing MIDI, FX, render, and analysis capabilities.
- [x] Identify the gap between rendered-file metrics and actual signal capture.
- [ ] Run the existing Windows installation and test suite on the user's PC.
- [ ] Record REAPER version, Python version, architecture, and plugin scan configuration.

## Phase 1 — Stabilize the fork for Astra

- Add Astra documentation and a clear project identity without changing upstream behavior.
- Add a dedicated Astra tool profile rather than exposing every tool by default.
- Keep the existing composition and mixing profiles available.
- Add tests for new registration and profile behavior.
- Decide whether package metadata/console-script names should change; avoid breaking upstream-compatible installation paths prematurely.
- Review GitHub Actions status and enable Issues if desired.

**Exit criteria:** the fork installs and runs unchanged on Windows; original tests pass; Astra profile registers intended tools only.

## Phase 2 — Listen-point control spike

- Confirm exact REAPER API behavior for inserting an FX at a requested chain position.
- Use stable track/FX GUIDs where possible and re-resolve indices immediately before edits.
- Prototype a transparent tap with a known test signal.
- Verify the tap does not change output or introduce latency.
- Verify two instances can coexist in one FX chain.
- Save/reopen a project and verify instance identity/state.

**Exit criteria:** a tap can be placed at arbitrary FX positions and removed without disturbing user FX.

## Phase 3 — PCM transport and capture session

- Implement bounded, preallocated, lock-free PCM buffering.
- Benchmark Windows shared memory/file mapping against a local named pipe.
- Add a non-real-time bridge worker.
- Add capture manifests and explicit overrun/error states.
- Support stereo PCM and short captures first.
- Add synchronized dual-tap capture.

**Exit criteria:** stable, sample-accurate pre/post captures during playback with no audio-thread blocking.

## Phase 4 — MCP capture tools

- Add a dedicated `listening_tools.py` module using the existing auto-registration mechanism.
- Add session lifecycle tools and one high-level pre/post-FX comparison tool.
- Ensure operations are scoped to instances created by the session.
- Make cleanup idempotent and safe if REAPER or the MCP server stops unexpectedly.
- Keep large audio payloads out of MCP tool results.

**Exit criteria:** a client can create, run, inspect, and clean up a pre/post capture session using MCP.

## Phase 5 — Audio delivery and model evaluation

- Verify which supported ChatGPT/Codex client workflow accepts actual audio input.
- Test whether a local audio file can be delivered as audio, not merely a path or generic attachment.
- Keep the capture backend independent of that delivery path.
- Evaluate short clips first; add segmentation and format conversion only when required.
- Make external audio transfer explicit to the user.

**Exit criteria:** the chosen model can receive and reason about a captured clip with known, repeatable behavior.

## Phase 6 — Listening-assisted mixing workflows

- Pre/post FX A/B comparison.
- Loudness-matched and as-heard comparisons.
- Parameter snapshot associated with every capture.
- Controlled one-variable-at-a-time experiments (e.g. compressor attack, release, threshold).
- Human approval before applying settings to a project.
- Re-capture and compare after each change.

**Exit criteria:** repeatable, reversible experiments with audio evidence and parameter history.

## Phase 7 — Arrangement and transcription workflows

Retain and use the existing MIDI authoring surface:

- Track/instrument inspection.
- Chord and structural analysis from supplied material.
- Separate MIDI tracks for individual voices.
- Note batch insertion.
- CC1/CC11 expression and keyswitch writing where supported by the target instrument.
- Humanization and editing.

Add a separate audio-to-MIDI/transcription component only after defining its source, accuracy limits, and evaluation dataset. Existing MIDI tools are composition/editing tools, not a polyphonic audio transcription engine.

**Exit criteria:** a complete arrangement can be created on separate instrument tracks, rendered, auditioned, and iteratively refined.

## Immediate next steps

1. Complete a local Windows baseline test when the PC is available.
2. Add the Astra tool profile and documentation without touching existing core behavior.
3. Prototype the transparent audio tap and compare JSFX feasibility with a native VST3.
4. Select and benchmark the plugin-to-bridge transport.
5. Implement the first synchronized pre/post-compressor capture.

## Definition of done for the first end-to-end demo

Given a project with an audio track and a compressor:

1. The assistant identifies the track and compressor.
2. It inserts two Astra Listen taps immediately before and after the compressor.
3. It captures the same short passage at both points.
4. The bridge writes two valid WAV files and a metadata manifest.
5. The client delivers both recordings as actual audio input to the selected model.
6. The model describes audible changes and distinguishes them from level changes.
7. The assistant proposes a parameter adjustment; the user approves it.
8. The adjustment is applied as an undoable REAPER edit.
9. A second capture demonstrates the result.
10. Temporary taps are cleaned up without altering the user's original FX chain.
