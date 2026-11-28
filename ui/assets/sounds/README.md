# ui/assets/sounds

| file | event | length ms | peak dBFS | RMS dBFS | centroid Hz | -20 dB decay ms |
|---|---|---|---|---|---|---|
| grain-a.wav | a grain lands in the pan (bright, thin) | 16.0 | -20.0 | -35.1 | 4282 | 6.0 |
| grain-b.wav | a grain lands in the pan (middle, one skip) | 22.0 | -20.0 | -35.2 | 3311 | 10.0 |
| grain-c.wav | a grain lands in the pan (dull, bodied) | 28.0 | -20.0 | -36.8 | 2470 | 7.5 |
| held.wav | a grain stopped by a mesh | 38.0 | -17.0 | -34.5 | 1644 | 15.0 |
| stand.wav | a mesh is stood up | 80.0 | -12.2 | -25.9 | 503 | 28.4 |
| lift.wav | a mesh is lifted out | 120.0 | -15.0 | -28.8 | 1788 | 49.4 |
| turn.wav | a mesh is turned over | 85.0 | -15.0 | -31.9 | 4026 | 14.0 |
| open.wav | a conversation is opened | 110.0 | -15.0 | -27.3 | 2986 | 75.3 |
| brush.wav | the time brush is dragged | 70.0 | -22.0 | -35.1 | 3999 | 33.9 |

Centroid is the magnitude-spectrum centroid of the whole file; the -20 dB decay is the time from the loudest 1 ms RMS window to the last one within 20 dB of it.

These nine one-shots are synthesised from seeded noise, filters and envelopes (no oscillators, no samples), mono 16-bit 44.1 kHz, quiet and edge-faded so they overlap cleanly. They are generated: regenerate with `bun ui/tools/gen-sounds.ts` (`--check` re-measures them); made here, no third-party samples, so no licence question.
