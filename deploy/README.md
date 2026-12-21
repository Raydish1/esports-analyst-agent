# The hosted server on Fly.io

Always on, with no laptop or GPU: the live page, answering anyone's questions with Gemini's free tier
(gemini-3.5-flash-lite, agent/gemini_chat.py), and the MCP server at `/mcp` (the tools and the stat card images).
Visitors see Sonnet and qwen in the model list, grayed out: Sonnet costs per question and qwen runs on the user's GPU.

What runs: with `GEMINI_API_KEY` among the app's secrets, `app/server/main.py --mode live --public --mcp`, retrieving
worked examples with Gemini's embedding (`RETRIEVAL_EMBED=gemini`, deploy/start.sh); without it, `--mode hosted`
(main.hosted_app: the MCP server and the demo page's recorded answers only). It runs in the `Dockerfile`'s image, on one machine
(`fly.toml`: shared CPU, 1 GB, always on; about $6 a month with the volume). The data is never in the image or in git
(DATA.md): it's a bundle (`deploy/bundle.py`) uploaded to the machine's volume, which `deploy/start.sh` unpacks.

## The first deploy

From this folder's repository root (the web-app worktree), with flyctl (`iwr https://fly.io/install.ps1 -useb | iex`
in PowerShell, if it isn't installed):

1. `fly auth login`
2. `fly apps create brawlhalla-cortex`. If the name is taken, pick another and put it in `fly.toml` (`app = ...`).
3. `fly volumes create cortex_data --region ord --size 2 --yes`
4. `fly deploy --ha=false` builds the image on Fly's builders and starts the machine. It waits for data.
5. `py -3.14 deploy/bundle.py` writes `data/deploy/bundle.tgz` (about 94 MB).
6. `fly ssh sftp shell`, then at its prompt `put data/deploy/bundle.tgz /data/bundle.tgz`, then Ctrl+D.
7. `fly apps restart brawlhalla-cortex`. It unpacks the bundle and starts; loading the players' names takes about
   20 s.

Then the page is `https://brawlhalla-cortex.fly.dev`, and the MCP server `https://brawlhalla-cortex.fly.dev/mcp`
(Claude Code: `claude mcp add --transport http cortex https://brawlhalla-cortex.fly.dev/mcp`; claude.ai: a custom
connector with that address).

## After a new event

Build it locally (docs/public-demo.md's "next tournament" steps), then steps 5 to 7 again: the new bundle replaces the
data. After a code change, `fly deploy` alone.

## Checking on it

`fly status`, `fly logs`, and `https://brawlhalla-cortex.fly.dev/healthz` (`{"ok": true}` once it's serving).

## Gemini (the live page's models)

- The key: `fly secrets set GEMINI_API_KEY=...` (from https://aistudio.google.com; the free tier). Setting it restarts the
  machine in live mode; `fly secrets unset GEMINI_API_KEY` goes back to the MCP server and the recorded demo.
- The models: a pool of Google's free models (`agent/pool.py`), gemini-3.5-flash-lite and gemini-3.1-flash-lite. Google
  limits each separately: 15 requests a minute, 250K input tokens a minute and 500 requests a day, the day ending at
  midnight Pacific. The pool uses 12 a minute, 225K and 480 a day of each, and saves each model's count for the day
  on the volume (`/data/pool/usage.json`), so a restart doesn't forget it. A question goes to the model with the most
  room and stays there; if that model's minute or day runs out, or Google refuses it, the question moves to the other.
  `MODEL_POOL` (model ids, comma-separated) picks which models are on.
- Questions at once: 4 (`WORKERS`). The question at the head of the line starts when a worker is free and a model has
  room for it; until then the page says it's waiting for a free model, for up to 70 s, then that Cortex is busy. When
  every model's day is used, the page says today's free answers are used and when they start again.
- On the free tier that's about 8 questions a minute and 330 a day for the whole site (2.8 requests a question,
  measured: `eval/results/20261221-burst-simulation.md` simulates visitors asking at once).
- Each visitor: at most 30 questions an hour (by Fly's `Fly-Client-IP`); one the queue turns away doesn't count. A
  question asked again reuses the models' replies (gemini_chat.ReplyCache) and costs no request.
- The free tier lets Google use what it's sent to improve its products: the page says so under the chat.
- Other settings, as env: `GEMINI_THINKING_LEVEL` (the model's default when unset), `GEMINI_THRESHOLD` (retrieval,
  0.82). `GEMINI_MODEL` sets only the evaluation scripts' single model.
- Transcripts of the live page's questions go to the volume, `/data/experiments/web/`.

