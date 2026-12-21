# Visitors asking at once: a simulation (2026-12-21)

Each person asks at time 0. The real worker, model pool and quotas (worker.py, pool.py) with every model call replaced by a replay of one measured in the provider comparison (its model seconds per request and tool seconds, plus half a second for the cards), on a clock at 20x (app/dev/simulate_burst.py). Before: one worker and one model behind the pacer of d26f8ab (12 requests a minute, refusing a wait over 40 s). After: 4 workers, gemini-3.5-flash-lite and gemini-3.1-flash-lite at 12 requests a minute each. A time is seconds until the answer; 3.5 and 3.1 name the model. The questions were measured on the developer's PC: on Fly each takes a few seconds longer, which spaces the requests out.

## 5 people

Answered: 5 of 5 before, 5 of 5 after. The last answer: 65 s before, 15 s after.

| Person | Before | After |
|---|---|---|
| 1 | 4 s (3.5) | 4 s (3.5) |
| 2 | 9 s (3.5) | 5 s (3.1) |
| 3 | 24 s (3.5) | 15 s (3.5) |
| 4 | 29 s (3.5) | 5 s (3.1) |
| 5 | 65 s (3.5) | 9 s (3.5) |

## 20 people

Answered: 20 of 20 before, 20 of 20 after. The last answer: 253 s before, 129 s after.

| Person | Before | After |
|---|---|---|
| 1 | 4 s (3.5) | 4 s (3.5) |
| 2 | 9 s (3.5) | 5 s (3.1) |
| 3 | 24 s (3.5) | 15 s (3.5) |
| 4 | 29 s (3.5) | 5 s (3.1) |
| 5 | 65 s (3.5) | 9 s (3.5) |
| 6 | 67 s (3.5) | 7 s (3.1) |
| 7 | 70 s (3.5) | 8 s (3.5) |
| 8 | 83 s (3.5) | 10 s (3.1) |
| 9 | 122 s (3.5) | 65 s (3.1) |
| 10 | 126 s (3.5) | 64 s (3.5) |
| 11 | 131 s (3.5) | 66 s (3.1) |
| 12 | 146 s (3.5) | 68 s (3.5) |
| 13 | 183 s (3.5) | 81 s (3.5) |
| 14 | 188 s (3.5) | 71 s (3.1) |
| 15 | 192 s (3.5) | 78 s (3.5) |
| 16 | 203 s (3.5) | 124 s (3.1) |
| 17 | 208 s (3.5) | 126 s (3.5) |
| 18 | 242 s (3.5) | 126 s (3.1) |
| 19 | 249 s (3.5) | 128 s (3.1) |
| 20 | 253 s (3.5) | 129 s (3.5) |
