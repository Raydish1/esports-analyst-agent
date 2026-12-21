# Visitors asking at once: a simulation (2026-12-21)

The real worker, model pool and quotas (worker.py, pool.py) with every model call replaced by a replay of one measured (app/dev/simulate_burst.py, a clock at 20x). Each question replays one gemini-3.5-flash-lite answered in the provider comparison: its requests, their model seconds and its tool seconds, plus half a second for the cards. A request on one of the strongest models replays that model's own requests from 2026-12-21 in turn (data/experiments/20261221-strong-models): Gemini 3 Flash answered each in 2 to 10 s, while Hydrogen, Helium and 3.8 Flash mostly took far longer and 3.6 Flash refused (503); a request over the pool's 8 s timeout is cut off there and the question moves on. Before: one worker and one model behind the pacer of d26f8ab (12 requests a minute, refusing a wait over 40 s). After: 4 workers and the pool, strongest first. A time is seconds until the answer, with the models that answered. The questions were measured on the developer's PC: on Fly each takes a few seconds longer.

## One visitor, one question after another

Each question asked when the one before has its answer, timed from its own question: the pool, against the same questions on the two Flash-Lite models alone.

| Question | Pool, strongest first | Flash-Lite alone |
|---|---|---|
| 1 | 12 s (3.5 Flash-Lite) | 4 s (3.5 Flash-Lite) |
| 2 | 13 s (3.5 Flash-Lite) | 5 s (3.5 Flash-Lite) |
| 3 | 17 s (3.5 Flash-Lite) | 15 s (3.5 Flash-Lite) |
| 4 | 7 s (3.5 Flash-Lite) | 5 s (3.5 Flash-Lite) |
| 5 | 13 s (3.1 Flash-Lite) | 5 s (3.1 Flash-Lite) |
| 6 | 2 s (3.1 Flash-Lite) | 2 s (3.1 Flash-Lite) |
| 7 | 2 s (3.1 Flash-Lite) | 2 s (3.1 Flash-Lite) |
| 8 | 3 s (3.1 Flash-Lite) | 3 s (3.1 Flash-Lite) |
| 9 | 4 s (3.1 Flash-Lite then 3.5 Flash-Lite) | 21 s (3.1 Flash-Lite then 3.5 Flash-Lite) |
| 10 | 10 s (3.5 Flash-Lite) | 6 s (3.5 Flash-Lite) |

## 5 people

Answered: 5 of 5 before, 5 of 5 after. The last answer: 65 s before, 20 s after.

| Person | Before | After |
|---|---|---|
| 1 | 4 s (3.5 Flash-Lite) | 12 s (3.5 Flash-Lite) |
| 2 | 9 s (3.5 Flash-Lite) | 13 s (3.5 Flash-Lite) |
| 3 | 24 s (3.5 Flash-Lite) | 17 s (3.5 Flash-Lite) |
| 4 | 29 s (3.5 Flash-Lite) | 7 s (3.5 Flash-Lite) |
| 5 | 65 s (3.5 Flash-Lite) | 20 s (3.1 Flash-Lite) |

## 20 people

Answered: 20 of 20 before, 20 of 20 after. The last answer: 254 s before, 136 s after.

| Person | Before | After |
|---|---|---|
| 1 | 4 s (3.5 Flash-Lite) | 12 s (3.5 Flash-Lite) |
| 2 | 9 s (3.5 Flash-Lite) | 13 s (3.5 Flash-Lite) |
| 3 | 24 s (3.5 Flash-Lite) | 17 s (3.5 Flash-Lite) |
| 4 | 29 s (3.5 Flash-Lite) | 7 s (3.5 Flash-Lite) |
| 5 | 65 s (3.5 Flash-Lite) | 20 s (3.1 Flash-Lite) |
| 6 | 67 s (3.5 Flash-Lite) | 14 s (3.1 Flash-Lite) |
| 7 | 70 s (3.5 Flash-Lite) | 16 s (3.1 Flash-Lite) |
| 8 | 83 s (3.5 Flash-Lite) | 16 s (3.1 Flash-Lite) |
| 9 | 122 s (3.5 Flash-Lite) | 64 s (3.1 Flash-Lite then 3.5 Flash-Lite) |
| 10 | 126 s (3.5 Flash-Lite) | 67 s (3.5 Flash-Lite) |
| 11 | 130 s (3.5 Flash-Lite) | 73 s (3.5 Flash-Lite) |
| 12 | 146 s (3.5 Flash-Lite) | 76 s (3.5 Flash-Lite) |
| 13 | 182 s (3.5 Flash-Lite) | 89 s (3.1 Flash-Lite) |
| 14 | 188 s (3.5 Flash-Lite) | 80 s (3.1 Flash-Lite) |
| 15 | 192 s (3.5 Flash-Lite) | 82 s (3.1 Flash-Lite) |
| 16 | 203 s (3.5 Flash-Lite) | 80 s (3.1 Flash-Lite) |
| 17 | 208 s (3.5 Flash-Lite) | 125 s (3.5 Flash-Lite) |
| 18 | 242 s (3.5 Flash-Lite) | 127 s (3.5 Flash-Lite) |
| 19 | 249 s (3.5 Flash-Lite) | 133 s (3.5 Flash-Lite) |
| 20 | 254 s (3.5 Flash-Lite) | 136 s (3.5 Flash-Lite) |
