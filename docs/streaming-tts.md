# Streaming TTS

Hermes can stream TTS audio as it arrives from the provider, instead of waiting
for the full audio before playing. This is used by voice mode (CLI/TUI live
conversation), the dashboard speak-stream WebSocket, and — via the gateway
`StreamingTTSConsumer` — any platform adapter that opts into streaming audio.
Voice replies start speaking after the first clause instead of after full
generation + synthesis.

## Architecture

The streaming pipeline has four parts:

1. **Producer** — the LLM emits text deltas as it generates a response
2. **Sentence chunker** — `tools.tts_streaming.SentenceChunker` accumulates
   deltas, strips `<think>` blocks (even split across deltas), and flushes
   complete sentences
3. **TTS provider** — a registered `StreamingTTSProvider` turns each sentence
   into raw PCM chunks (int16 mono at the provider's declared `sample_rate`)
4. **Audio sink** — `sounddevice.OutputStream` for local playback
   (`tools.tts_tool_speaker.stream_tts_to_speaker`), or a gateway platform adapter's
   `write_streaming_tts` seam (`gateway/streaming_tts_consumer.py`)

Providers with no chunked API still get per-*sentence* playback via the proven
sync `text_to_speech_tool` path, so edge (the default) is conversational too.
All spoken text is cleaned by `tools.tts_text_normalize.prepare_spoken_text`
(one cleaner, all paths).

## How to pick a provider

By default the dispatcher streams with the provider you already configured
(`tts.provider`) when that provider has a chunked API — it never silently
swaps your voice for a different provider just to get streaming.

To override, set `tts.streaming.provider` in your `config.yaml`:

- a provider name (`elevenlabs`, `gemini`, `openai`, `xai`) pins that streamer
- `auto` walks the priority list `elevenlabs → gemini → openai → xai` and uses
  the first one whose credentials resolve — an explicit opt-in to "best
  chunked voice available"

```yaml
tts:
  provider: gemini
  streaming:
    provider: gemini      # or "auto"
  gemini:
    model: gemini-2.5-flash-preview-tts
    voice: Kore
```

## Capability matrix

| Provider    | Transport                             | Chunked PCM | Credentials |
|-------------|---------------------------------------|-------------|-------------|
| elevenlabs  | realtime WebSocket (`/stream-input`, `pcm_24000`), chunked HTTP fallback | yes | `ELEVENLABS_API_KEY` / `tts.elevenlabs` |
| openai      | chunked HTTP (`with_streaming_response`, `pcm`) | yes | `tts.openai.api_key` → env → managed gateway |
| gemini      | SSE (`streamGenerateContent?alt=sse`) | yes         | `GEMINI_API_KEY` / `GOOGLE_API_KEY` |
| xai         | WebSocket (`wss://api.x.ai/v1/tts`)   | yes         | xAI OAuth or `XAI_API_KEY` |
| edge, piper, kitten, neutts, mistral, minimax, deepinfra, … | — | no (per-sentence sync fallback) | as usual |

All credential lookups go through `resolve_provider_secret()`
(config > env/.env > credential pool) — never bare env reads. Streamed bodies
are capped at 16 MiB per sentence, mirroring the sync providers' bounded
upstream-body invariant.

## ElevenLabs transport (`tts.elevenlabs.streaming_transport`)

ElevenLabs streams over the SDK's realtime WebSocket
(`text_to_speech.convert_realtime` → `wss://api.elevenlabs.io/v1/text-to-speech/
<voice_id>/stream-input`) by default. Chunked HTTP pays a full request round trip
before the first audio byte; the socket stays open and returns audio as the model
emits it. On a comparable measurement of the edge-tts path, provider
time-to-first-byte was ~456ms of a 657ms stage — a network cost no local decode
change can reduce.

```yaml
tts:
  provider: elevenlabs
  elevenlabs:
    voice_id: pNInz6obpgDQGcFmaJgB
    streaming_model_id: eleven_flash_v2_5   # low-latency model
    streaming_transport: auto               # auto | websocket | rest
```

| value | behaviour |
|---|---|
| `auto` (default) | WebSocket; falls back to chunked HTTP if the socket fails **before any audio byte** |
| `websocket` | WebSocket only — failures raise instead of silently degrading to REST latency |
| `rest` | the pre-existing chunked-HTTP path |

Fallback is deliberately pre-first-byte only. Once a chunk has been emitted the
sentence is partly spoken, so retrying over REST would replay audio the listener
already heard; past that point the error propagates.

`streaming_model_id`, `output_format` and `voice_settings` are always sent
explicitly. The SDK is Fern-generated and its `OMIT` sentinel is literally
`Ellipsis`, which breaks two different ways in 1.59.0 — and neither is visible
offline:

- `model_id`/`output_format` are formatted straight into the socket URL, so an
  omitted value puts the literal string `Ellipsis` in the query.
- `voice_settings` is guarded by `voice_settings.dict() if voice_settings else
  None` — and `Ellipsis` is *truthy*, so the guard passes and `.dict()` raises
  `AttributeError` before the socket is built. Only `None` takes the else-branch.

The rule, therefore: **pass every OMIT-defaulted argument explicitly.** A test
asserts this against `inspect.signature` of the installed SDK, so a future
version adding another `Ellipsis` default fails in CI rather than on a live call.

### Measured latency (n=15 paired, pcm_24000, pre-decode)

| path | median first byte | p90 | worst | spread |
|---|---|---|---|---|
| chunked HTTP (REST) | 272ms | 285ms | 487ms | 223ms |
| realtime WebSocket | 250ms | 255ms | 275ms | 45ms |

WebSocket was faster in 14 of 15 paired runs (sign test p = 0.0010). **The median
gain is only ~22ms; the real benefit is tail latency** — REST's worst run was
487ms against the socket's 275ms. On a live call it is the slow turns that get
noticed, not the median one.

Counterpoint for batch workloads: **full synthesis is ~3.4x slower on the socket**
(1125ms vs 330ms for the same ~2s of audio), because it streams as the model emits
rather than buffering. Irrelevant when the listener hears audio at first byte;
significant when total wall-clock is the cost. Use `streaming_transport: rest` for
long-text batch synthesis.


## Adding a new streaming provider

1. Subclass `StreamingTTSProvider` in `tools/tts_streaming.py`
2. Set `sample_rate` (and `channels` / `sample_width` if not int16 mono)
3. Implement `available()` (a pure probe — never install anything) and
   `stream(self, text) -> Iterator[bytes]` yielding raw PCM chunks
4. Decorate with `@register("yourname")`
5. Add tests in `tests/tools/test_tts_streaming.py`

The ABC enforces the contract; the registry makes the provider discoverable;
the dispatcher (`stream_tts_to_speaker`) and the gateway consumer handle the
sentence buffer, stop events, and audio sink for free.

## Gateway streaming (platform adapters)

`gateway/streaming_tts_consumer.py` bridges agent deltas to an adapter's
streaming-audio seam. Adapters opt in by overriding, on
`BasePlatformAdapter`:

- `supports_streaming_tts(chat_id, audio_format) -> bool`
- `begin_streaming_tts / write_streaming_tts / finish_streaming_tts /
  abort_streaming_tts`

All default to unsupported/no-op, so existing adapters are untouched. When a
turn's streaming audio completes, the whole-file auto-TTS reply for that turn
is suppressed (no double playback); when streaming fails before any audio was
audible, the gateway falls back to the legacy whole-file voice reply.
