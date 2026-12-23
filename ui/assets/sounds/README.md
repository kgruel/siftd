# ui/assets/sounds

| file | event | length ms | peak dBFS | RMS dBFS | fundamental Hz | modes Hz | modes energy % | -20 dB decay ms |
|---|---|---|---|---|---|---|---|---|
| grain-a.wav | a grain lands in the pan (small pebble) | 26.0 | -16.0 | -30.5 | 2202 | 2200 3498 4708 | 96 | 10.5 |
| grain-b.wav | a grain lands in the pan (middle) | 33.0 | -16.0 | -32.3 | 1701 | 1700 2754 3638 | 95 | 12.0 |
| grain-c.wav | a grain lands in the pan (larger) | 42.0 | -16.0 | -32.0 | 1303 | 1300 2054 2704 | 94 | 15.0 |
| held.wav | a grain stopped by a filter | 36.0 | -15.0 | -28.7 | 899 | 900 1380 3150 | 89 | 11.5 |
| stand.wav | a filter is stood up | 100.0 | -12.2 | -25.7 | 210 | 210 580 1134 | 86 | 48.4 |
| lift.wav | a filter is lifted out | 110.0 | -16.0 | -28.2 | 487 | 480 1010 | 97 | 81.8 |
| turn.wav | a filter is turned over | 85.0 | -15.0 | -27.8 | 323 | 330 911 370 1021 | 88 | 56.9 |
| open.wav | a conversation is opened | 100.0 | -15.0 | -28.0 | 320 | 320 800 | 92 | 52.9 |
| brush.wav | the time brush is dragged | 70.0 | -22.0 | -35.1 | - | noise (unchanged) | - | 33.9 |

The fundamental is the spectral peak near the first designed mode, and "modes energy" is the share of the file's energy within 12% of the listed modes (the rest is the 1-2 ms contact click). The -20 dB decay is the time from the loudest 1 ms RMS window to the last one within 20 dB of it. `brush.wav` is the one noise sound and is kept exactly as first made.

Each of the other eight is two or three damped inharmonic sine modes (plate ratios for the grains, bar ratios for the frame, a rising pair for the lift) plus a very short filtered click, with no sustained noise, mono 16-bit 44.1 kHz and edge-faded so they overlap cleanly. They are generated: regenerate with `bun ui/tools/gen-sounds.ts` (`--check` re-measures them); made here, no third-party samples, so no licence question.
