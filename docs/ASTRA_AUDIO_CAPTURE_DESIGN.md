# Astra Listen — Audio Capture Design (Proposal)

Status: design proposal; not implemented  
Target host: REAPER on Windows  
Initial plugin format: VST3

## Goal

Allow the assistant to request short, transparent audio captures at exact positions in a REAPER track FX chain. The first target workflow is a synchronized pre-compressor / post-compressor comparison.

A capture must contain actual PCM audio, not only level, spectrum, or loudness measurements.

## Proposed components

```text
Python MCP server
   │ listen_insert / listen_arm / listen_capture / listen_status
   ▼
REAPER Lua bridge ─────────────── REAPER FX chain
                                      │
                         Astra Listen VST3 (PRE)
                                      │ PCM
                                      ▼
                              Local audio bridge
                                      ▲
                                      │ PCM
                         Astra Listen VST3 (POST)
                                      │
                                      ▼
                           Capture/session store
                                      │
                           WAV + metadata manifest
                                      │
                                      ▼
                       client-specific audio delivery
```

The diagram is conceptual. The exact plugin-to-bridge transport is a prototype decision and must be benchmarked on Windows.

## Plugin responsibilities

The first plugin should be deliberately small:

- Transparent pass-through: output must match input within floating-point tolerance.
- Stereo capture for the first milestone; design channel representation so mono and multichannel can be added.
- Stable per-instance identifier persisted in plugin state.
- Capture armed/disarmed state controlled outside the audio callback.
- Host sample-rate and block-size awareness.
- Capture metadata: instance ID, sample rate, channel count, sample count, and available host transport position.
- No EQ, gain, compression, metering coloration, or other intentional signal processing.

A tap inserted before and after an FX should not alter the audio or introduce audible latency.

## Real-time thread rules

The plugin's process callback must not open/write/close files, perform socket or pipe I/O, wait on a mutex, allocate/free memory, or call MCP/Python code.

It should copy samples into preallocated, bounded, lock-free buffers and publish completed blocks using a non-blocking producer protocol. A non-real-time worker/bridge handles persistence and notifications.

If the buffer is full, the plugin must record an explicit overrun/drop counter. It must never stall REAPER's audio thread to preserve a capture.

## Plugin-to-bridge transport options

Prototype and measure these options before committing to one:

1. **Windows named shared memory / file mapping + event or semaphore.** Likely the best fit for high-throughput local PCM and a separate bridge process. Requires careful multi-instance naming, lifecycle, security, and lock-free ring-buffer design.
2. **In-process plugin helper library with shared memory.** Efficient but increases deployment and crash-isolation complexity.
3. **Local named pipe.** Easier control/metadata channel; benchmark throughput and scheduling before using it for audio blocks.

Do not send audio samples through ordinary MCP JSON-RPC tool calls. MCP should control capture sessions and retrieve small metadata/results, not serve as the real-time PCM transport.

## Capture/session protocol (initial proposal)

A session should record:

- Session ID and creation time.
- REAPER project identity/path (when available).
- Track identity and name.
- FX identity/GUID, name, and chain position for each tap.
- Tap instance ID and pre/post role.
- Sample rate, channel count, sample format, sample count, duration.
- Project transport start position and capture start/end sample positions, where available.
- Plugin delay/latency metadata if exposed.
- File path and checksum for each completed capture.
- Overrun/drop count and completion/error state.

Use stable identifiers (track GUID and FX GUID where available), not only mutable track/FX indices. Indices can change when the user reorders tracks or FX.

## Initial MCP tool shape (proposal)

Names are provisional:

- `listen_insert(track_guid, fx_guid, position)`
- `listen_list(project_scope)`
- `listen_arm(instance_id, enabled)`
- `listen_capture(session_id, duration_seconds, start_mode)`
- `listen_get_status(session_id)`
- `listen_get_metadata(capture_id)`
- `listen_remove(instance_id)`
- `listen_compare(capture_a, capture_b)`

Prefer a high-level orchestration tool such as `listen_capture_fx_comparison(track_guid, fx_guid, duration_seconds)` for the common pre/post case. It should validate the FX and both insertion points before modifying the chain, and clean up only instances it created.

Tool results should contain IDs, paths, and metadata—not base64-encoded PCM.

## Synchronization and comparison

- Arm both taps before starting capture.
- Use a common capture trigger and sample-count target.
- Record host transport position when available.
- Preserve exact sample counts and timestamps.
- Account for host plugin delay compensation and any latency reported by the tapped FX.
- Validate alignment with a known impulse or test tone before trusting A/B conclusions.
- Offer both **as-heard** (actual levels including makeup gain) and **level-matched** comparisons.
- Never silently normalize originals and then call them level-matched source recordings.

## Audio delivery is a separate integration

The capture system can create valid local WAV files. That does not guarantee that a given MCP client can pass those files as audio input to a hosted model.

Keep delivery replaceable. Verify the exact supported ChatGPT/Codex client workflow before promising that a model can listen directly to a returned path. A local desktop workflow may differ from a remote ChatGPT custom MCP connection.

## Why not start with JSFX alone?

A JSFX experiment may be useful for proving signal-path placement or basic sample access, but it should not be assumed to provide a safe, robust, high-throughput cross-process PCM stream.

For the intended persistent product, a small native VST3 tap with a carefully designed real-time buffer is the stronger candidate. Use JSFX only as a time-boxed spike if it answers a specific question quickly.

## First acceptance tests

1. Insert the tap on an empty REAPER track: output is unchanged.
2. Capture known mono and stereo test signals: sample rate, channel count, and sample values are correct.
3. Capture several seconds during playback: no audible glitches or dropouts.
4. Stop the bridge from reading: plugin reports overruns and REAPER playback remains stable.
5. Insert two taps around ReaComp: both captures cover the same transport interval.
6. Compare a known impulse before/after a known latency: alignment logic reports the expected offset.
7. Stop/close REAPER unexpectedly: bridge detects session loss and leaves no orphaned capture state.
8. Save/reopen the project: tap IDs remain unique and recoverable.

## Out of scope for the first prototype

- Continuous, indefinite streaming to a hosted model.
- Automatic mix decisions or parameter changes.
- Multi-track, multi-channel capture at scale.
- Audio-to-MIDI transcription.
- Plugin UI or visual waveform editor.
