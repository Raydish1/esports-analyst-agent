# What a request is made of: run 20261221-pool-models, gemini-3.5-flash-lite

Each part's input tokens, counted with the API's countTokens on the requests the run sent, rebuilt by replaying its recorded replies through the loop (eval/token_makeup.py). 10 questions.

## The first request of a question

| Part | Tokens | Share |
|---|---|---|
| System prompt | 4,423 | 43% |
| Tool schemas (14 tools) | 5,631 | 54% |
| Worked examples (mean) | 307 | 3% |
| The question (mean) | 13 | 0% |
| **Total (mean)** | **10,374** | |

The run's own count for the first request is the same, 10,374 on average, so the rebuilt requests are the ones it sent.

## Later requests

By its last request a question carried 10,962 tokens on average: 508 more in tool results and 79 in the model's calls and answers and the loop's notes.

| Question | Requests | First | Examples | Question | Last | Tool results | Calls, answers, notes |
|---|---|---|---|---|---|---|---|
| q02 | 3 | 10,254 | 191 | 9 | 11,070 | 758 | 58 |
| q04 | 3 | 10,230 | 162 | 14 | 11,042 | 720 | 92 |
| q06 | 3 | 10,372 | 298 | 20 | 11,080 | 654 | 54 |
| q08 | 3 | 10,885 | 819 | 12 | 11,334 | 283 | 166 |
| q11 | 3 | 10,337 | 271 | 12 | 10,766 | 371 | 58 |
| q13 | 2 | 10,358 | 290 | 14 | 10,726 | 329 | 39 |
| q30 | 2 | 10,305 | 240 | 11 | 11,089 | 753 | 31 |
| q37 | 2 | 10,315 | 252 | 9 | 10,643 | 304 | 24 |
| q40 | 4 | 10,496 | 428 | 14 | 11,236 | 582 | 158 |
| q45 | 3 | 10,190 | 123 | 13 | 10,634 | 330 | 114 |
