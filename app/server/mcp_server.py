"""The project's tools as an MCP server, so another model (Claude, or any MCP client) can answer Brawlhalla questions
with them: mounted at /mcp by main.py (--mcp), over Streamable HTTP.

Tools:
- the agent's own 15 (react.Tools.offered): resolve_player, resolve_event, run_sql (read-only, on the views) and the
  templates (losers_runs and last_sets only on a database that keeps bracket rounds), with the schemas and descriptions the agent's
  model gets, run by react.Tools.call;
- six card tools, the web app's broadcast graphics as images (figures.Cards, drawn by card.html in a headless browser):
  player_card, head_to_head_card, partnership_card, teams_card, leaderboard_card, bracket_card. Each also returns the
  line the web app tells its agent (figures.summary), so the model can say what the card shows.

What it can't bring: the agent's checks (the number check, the name checks, the no-tool check) live in its loop
(react.Conversation), not in the tools, so the connecting model's answers are its own.

The data is the live build's, shown publicly under DATA.md's permission; the database itself never leaves the server.
"""

import asyncio
import base64
import io
import json
import os
import random
from contextlib import asynccontextmanager

import anyio
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

import figures
import react

BACKGROUNDS = ("savanna", "islands", "temple", "forest", "arena")  # art/backgrounds, as broadcast.js lists them
INSTRUCTIONS = """Brawlhalla esports results: official events only (from February 2017 to the newest results in the
data), from the official Esports Stats API, start.gg and Challengermode.

How to use the tools:
- Look players up with resolve_player and events with resolve_event first; every other tool takes the player_id it
  returns, never a name. If resolve_player isn't confident, ask the user which player they mean.
- Prefer a template (player_results, head_to_head, team_results, team_head_to_head, event_results, rank_players,
  rank_pairs, player_sets, dominant_wins, win_streaks, longest_spans, upsets, power_rankings, losers_runs, last_sets, rank_records,
  win_chain, notable_wins) to run_sql: each applies the data's
  counting rules.
  run_sql runs one read-only SELECT on the views, whose definitions document their rules.
- Answer only from what the tools return; never count or rank rows by reading them, and say what was counted.

The counting rules: a medal is a 1st, 2nd or 3rd place; crew battles count as 1v1; side formats (3v3, Kung Foot...)
count toward neither 1v1 nor 2v2; a missing earnings figure is not $0; a cancelled event wasn't held; say "official
events", not "majors".

For a graphic, call player_card, head_to_head_card, partnership_card or teams_card with player_ids,
leaderboard_card with a list tool and its arguments, or bracket_card with an event's name for its top 8 as a bracket:
each returns the broadcast-style card as an image, and a line of what it shows."""

CARD_TOOLS = [
    types.Tool(name="player_card", description="One player's lifetime stat card as an image (earnings, medals, top 8s"
               " and top 32s, recent placements), and a line of what it shows. mode: '1v1', '2v2', or both (default).",
               inputSchema={"type": "object", "properties": {
                   "player_id": {"type": "integer", "description": "from resolve_player"},
                   "mode": {"type": "string", "enum": ["1v1", "2v2", "1v1 and 2v2"]}}, "required": ["player_id"]}),
    types.Tool(name="head_to_head_card", description="Two players' head-to-head card as an image (each one's lifetime"
               " figures and their record against each other), followed by their sets as a second image when they've"
               " met, and a line of what they show.",
               inputSchema={"type": "object", "properties": {
                   "player_id": {"type": "integer"}, "opponent_id": {"type": "integer"},
                   "mode": {"type": "string", "enum": ["1v1", "2v2", "1v1 and 2v2"]}},
                   "required": ["player_id", "opponent_id"]}),
    types.Tool(name="partnership_card", description="A 2v2 partnership's card as an image: each partner's figures and"
               " their results together.", inputSchema={"type": "object", "properties": {
                   "player_id": {"type": "integer"}, "partner_id": {"type": "integer"}},
                   "required": ["player_id", "partner_id"]}),
    types.Tool(name="teams_card", description="Two 2v2 teams' card as an image (the four players and the teams' record"
               " against each other), followed by their sets when they've met.",
               inputSchema={"type": "object", "properties": {
                   "player_id": {"type": "integer"}, "partner_id": {"type": "integer"},
                   "opponent_id": {"type": "integer"}, "opponent_partner_id": {"type": "integer"}},
                   "required": ["player_id", "partner_id", "opponent_id", "opponent_partner_id"]}),
    types.Tool(name="leaderboard_card", description="A ranked list as a leaderboard image (up to 10 rows, ties sharing a"
               " rank): give the list tool and the arguments you'd call it with: rank_players (by wins, medals or"
               " top8s, top16s or top32s, or an exact placement), rank_records (a set record, such as 0-2), longest_spans (years from first to latest medal), power_rankings (one region and mode), event_results (one event, with a top), or rank_pairs"
               " (of='teammates'). Returns the image and a line of what it shows.",
               inputSchema={"type": "object", "properties": {
                   "list": {"type": "string", "enum": ["rank_players", "rank_records", "longest_spans", "power_rankings", "event_results", "rank_pairs"]},
                   "arguments": {"type": "object", "description": "the list tool's own arguments"}},
                   "required": ["list", "arguments"]}),
    types.Tool(name="bracket_card", description="An official event's top 8 as a bracket image: the winners' side, the"
               " elimination side and the grand final, each match with its score in games, from the last bracket the"
               " event was played in (its top 4 or 6 when an earlier phase decided the places below). event: the"
               " event's name as resolve_event takes it, with or without a mode ('bcx 2024', 'winter championship na"
               " 2026 2v2'). Returns an image for each mode the tournament has, or only mode's, and a line of what"
               " they show.",
               inputSchema={"type": "object", "properties": {
                   "event": {"type": "string"}, "mode": {"type": "string", "enum": ["1v1", "2v2"]}},
                   "required": ["event"]}),
]


class Renderer:
    """Draws cards with card.html in one headless browser (Playwright, the installed Edge or Chrome), launched when the
    server starts (warm), else on first use. Each card becomes a 1280x720 JPEG, small enough for a model's context."""

    def __init__(self, base_url, channel=None):
        """channel: the installed browser to drive (CARD_BROWSER, default msedge); an empty one is Playwright's own
        Chromium, as the hosted image installs it."""
        channel = os.environ.get("CARD_BROWSER", "msedge") if channel is None else channel
        self.base_url, self.channel, self.lock = base_url.rstrip("/"), channel or None, asyncio.Lock()
        self.playwright = self.browser = self.page = None

    async def start(self):
        from playwright.async_api import async_playwright
        if self.playwright is None:
            self.playwright = await async_playwright().start()
        if self.browser is None:
            self.browser = await self.playwright.chromium.launch(channel=self.channel)
        page = await self.browser.new_page(viewport={"width": 1920, "height": 1080})
        try:
            await page.goto(f"{self.base_url}/card.html")
            await page.wait_for_selector("body[data-ready=true]")
        except Exception:
            await page.close()
            raise
        self.page = page

    async def warm(self, tries=10, pause=1.0):
        """Starts the browser before the first card needs it: on Fly that card waited 24 s for it (2026-12-29). The page
        comes from this same server, which answers only once it has started, so it's tried a few times."""
        for left in reversed(range(tries)):
            try:
                async with self.lock:
                    if self.page is None:
                        await self.start()
                return
            except Exception as e:
                if not left:
                    print(f"The card browser didn't start ({type(e).__name__}); the first card will try again.")
            await asyncio.sleep(pause)

    async def draw(self, card, mode=None):
        from PIL import Image
        card = {"background": random.choice(BACKGROUNDS), **card}
        async with self.lock:  # one page, one card at a time
            if self.page is None:
                await self.start()
            await self.page.evaluate("([card, mode]) => window.draw(card, mode)", [card, mode])
            await self.page.wait_for_timeout(150)
            png = await self.page.locator("#out").screenshot(type="png")
        out = io.BytesIO()
        Image.open(io.BytesIO(png)).convert("RGB").resize((1280, 720), Image.LANCZOS).save(out, "JPEG", quality=85)
        return base64.b64encode(out.getvalue()).decode()

    async def close(self):
        if self.browser is not None:
            await self.browser.close()
        if self.playwright is not None:
            await self.playwright.stop()


def build(tools, renderer, earnings_sources=("Stats API",)):
    """The MCP server on tools, its cards drawn by renderer, which it starts with the server and closes at the end.
    Returns (asgi app, lifespan). tools is the app's own react.Tools, since its name index takes 182 MB. A call here never
    shows up in a web visitor's progress: runner.ProgressTools tells only the thread the visitor's question runs in."""
    cards = figures.Cards(tools, sources=earnings_sources)
    server = Server("brawlhalla-cortex", instructions=INSTRUCTIONS)
    offered = [types.Tool(name=t["function"]["name"], description=t["function"]["description"],
                          inputSchema=t["function"]["parameters"],
                          annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
               for t in tools.offered] + CARD_TOOLS
    names = {t.name for t in offered}

    @server.list_tools()
    async def list_tools():
        return offered

    async def images(found, mode=None):
        content = []
        for card in found:
            content.append(types.ImageContent(type="image", data=await renderer.draw(card, mode), mimeType="image/jpeg"))
        line = figures.summary(found)
        return content + [types.TextContent(type="text", text=line or "No card: no such players or no results.")]

    @server.call_tool()
    async def call_tool(name, arguments):
        arguments = arguments or {}
        if name not in names:
            return [types.TextContent(type="text", text=json.dumps({"error": f"there is no tool named {name!r}"}))]
        try:
            if name == "player_card":
                one = await anyio.to_thread.run_sync(cards.lifetime, int(arguments["player_id"]))
                found = [{"kind": "lifetime", "player": one, "scope": cards.scope([one])}] if one else []
                return await images(found, arguments.get("mode"))
            if name == "head_to_head_card":
                found = await anyio.to_thread.run_sync(cards.head_to_head, int(arguments["player_id"]),
                                                       int(arguments["opponent_id"]))
                return await images(found, arguments.get("mode"))
            if name == "partnership_card":
                one = await anyio.to_thread.run_sync(cards.team, int(arguments["player_id"]), int(arguments["partner_id"]))
                return await images([one] if one else [])
            if name == "leaderboard_card":
                tool, args = arguments["list"], dict(arguments.get("arguments") or {})
                out = await anyio.to_thread.run_sync(tools.call, tool, args)
                if "error" in out:
                    return [types.TextContent(type="text", text=json.dumps(out, ensure_ascii=False, default=str))]
                card = await anyio.to_thread.run_sync(cards.leaderboard, tool, args, out)
                if card is None:
                    return [types.TextContent(type="text", text="No leaderboard for this call: it needs a ranking of"
                                              " one region and mode, one event with a top, or teammates.")]
                return await images([card])
            if name == "bracket_card":
                out = await anyio.to_thread.run_sync(tools.call, "event_results", {"event": arguments["event"], "top": 8})
                found = figures.table_with(out, "event_id", "mode", "status") if "error" not in out else None
                rows = [dict(zip(found["columns"], r)) for r in found.get("rows") or []] if found else []
                pair = sorted(r["mode"] for r in rows) == ["1v1", "2v2"]  # one tournament's two events
                if len(rows) != 1 and not pair:
                    return [types.TextContent(type="text", text=json.dumps(out, ensure_ascii=False, default=str)
                                              if "error" in out else f"The name means {len(rows)} events: give one"
                                              " tournament, with its year and region (resolve_event lists them).")]
                if any(r["status"] for r in rows):
                    return [types.TextContent(type="text", text="No bracket: the event's status is"
                                              f" {next(r['status'] for r in rows if r['status'])} (a cancelled event"
                                              " wasn't held).")]
                abouts, mode = [figures.event_about(r) for r in rows], arguments.get("mode")
                card = await anyio.to_thread.run_sync(cards.bracket, abouts, mode or abouts[0]["mode"])
                if card is None:
                    return [types.TextContent(type="text", text="No bracket for this event: the data has no top 8, 6"
                                              " or 4 in the last bracket it was played in.")]
                card["background"] = random.choice(BACKGROUNDS)
                modes = [b["mode"] for b in card["brackets"]]
                drawn = [types.ImageContent(type="image", data=await renderer.draw(card, m), mimeType="image/jpeg")
                         for m in ([mode] if mode in modes else modes)]
                return drawn + [types.TextContent(type="text", text=figures.summary([card]))]
            if name == "teams_card":
                found = await anyio.to_thread.run_sync(
                    cards.teams, (int(arguments["player_id"]), int(arguments["partner_id"])),
                    (int(arguments["opponent_id"]), int(arguments["opponent_partner_id"])))
                return await images(found or [])
            out = await anyio.to_thread.run_sync(tools.call, name, arguments)
            out.pop("sql", None) if isinstance(out, dict) and name != "run_sql" else None
            return [types.TextContent(type="text", text=json.dumps(out, ensure_ascii=False, default=str))]
        except (KeyError, TypeError, ValueError) as e:
            return [types.TextContent(type="text", text=json.dumps({"error": f"bad arguments for {name}: {e}"}))]

    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)

    async def asgi(scope, receive, send):
        await manager.handle_request(scope, receive, send)

    @asynccontextmanager
    async def lifespan():
        async with manager.run():
            warming = asyncio.create_task(renderer.warm())
            try:
                yield
            finally:
                warming.cancel()
                await asyncio.gather(warming, return_exceptions=True)
                await renderer.close()

    return asgi, lifespan
