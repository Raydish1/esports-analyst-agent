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

From the repository's root, with flyctl (`iwr https://fly.io/install.ps1 -useb | iex`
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

## The questions page (`/dev`)

`https://brawlhalla-cortex.fly.dev/dev` lists every question the live page answered, and opens each one to show what the
agent did. It needs a password, and is off until one is set:

- To set it, in PowerShell: `fly secrets set "DEV_PASSWORD=$(Read-Host 'New password')" --stage -a brawlhalla-cortex`,
  with at least 12 characters and no double quotes. It asks for the password, so the shell's history doesn't keep it.
  The next `fly deploy` applies it, or `fly secrets deploy` without a code change.
- A login lasts 90 days in that browser. A new password ends every login, and removing the secret turns the page off.
- After 20 wrong passwords in an hour, nobody can log in until the hour passes. A browser already logged in still works.
- It leaves out questions that never ran (the site was busy, or the day's free answers were used) and calls to the MCP
  server, which aren't saved. Questions from before 2026-12-22 show when their conversation last changed.

## The Discord bot (`/cortex`)

Any Discord server can add the bot, and its members ask with `/cortex`. Discord posts each command to
`https://brawlhalla-cortex.fly.dev/discord/interactions` (`app/server/discord_bot.py`), which puts the question in the
page's own queue. So it uses the same models and gives the same "busy" and "come back tomorrow" messages. There's no
second process and no gateway connection, so the bot can't read messages and needs no intents. It's off until
`DISCORD_PUBLIC_KEY` is set.

To set it up, with an app from https://discord.com/developers/applications:

1. Set the public key (General Information page): `fly secrets set DISCORD_PUBLIC_KEY=... --stage -a brawlhalla-cortex`.
2. `fly deploy`. Discord checks the endpoint when you save its address, so it has to be live first.
3. On the General Information page, set **Interactions Endpoint URL** to
   `https://brawlhalla-cortex.fly.dev/discord/interactions` and save.
4. On the Bot page, turn on **Public Bot**, so that other people can add it. Leave every privileged intent off.
5. Put `DISCORD_APPLICATION_ID` and `DISCORD_BOT_TOKEN` in your own `.env`, then run
   `py -3.14 app/dev/discord_admin.py register`. It registers `/cortex` and prints the install link. Run it again only
   when the command's name or descriptions change. The bot token never goes to Fly.

- Limits a day: 20 questions a user and 100 a server (`DISCORD_USER_DAILY`, `DISCORD_SERVER_DAILY`), starting over at
  midnight Pacific with Google's quota. The counts are on the volume (`/data/discord/limits.json`). A question that no
  model had room for doesn't count.
- Usage by server: `fly ssh console -a brawlhalla-cortex -C "python /app/app/dev/discord_admin.py usage"`. It sums up
  `/data/discord/requests.jsonl`, which has each command's or pick's time, server ID, outcome and seconds, and no user. To see
  which server an ID is, turn on Discord's Developer Mode, right-click the server and pick Copy Server ID.
- The questions themselves are on the questions page (`/dev`), among the page's.
- Each `/cortex` starts a new conversation, so there are no follow-ups. The exception is an answer that asks which player
  a name meant: its asker picks with a button (or a dropdown for each name, with several), and the answer replaces the
  message. A pick isn't counted as a question. It works for 30 minutes, or until a restart.
- A restart loses the questions being answered: their replies stay at "thinking" until Discord gives up on them.

## Gemini (the live page's models)

- The key: `fly secrets set GEMINI_API_KEY=...` (from https://aistudio.google.com; the free tier). Setting it restarts the
  machine in live mode; `fly secrets unset GEMINI_API_KEY` goes back to the MCP server and the recorded demo.
- The models: a pool of Google's free models (`agent/pool.py`), in line from the strongest: Gemini 4 Hydrogen, Gemini
  Helium, Gemini 3.8, 3.6 and 3 Flash (5 requests a minute and 20 a day each), then gemini-3.5-flash-lite and
  gemini-3.1-flash-lite (15 a minute and 500 a day). Google limits each separately, the day ending at midnight Pacific;
  the pool uses 80% of each minute, 90% of its tokens and 96% of its day, and saves each model's count for the day on
  the volume (`/data/pool/usage.json`), so a restart doesn't forget it. A question goes to the first model in line with
  room and stays there; if that model's minute or day runs out, or Google refuses it, the question moves on at once.
  The strongest models' servers can be overloaded (on 2026-12-21 four of the five took minutes a step or refused): a
  request to one gets 8 s, and one that times out, fails, or takes over 6 s moves the rest of the question on and is
  skipped for 5 minutes, doubling while it keeps failing. `MODEL_POOL` (model ids, comma-separated, in order) picks
  which models are on: `fly secrets set MODEL_POOL=gemini-3.5-flash-lite,gemini-3.1-flash-lite` drops the strongest.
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

