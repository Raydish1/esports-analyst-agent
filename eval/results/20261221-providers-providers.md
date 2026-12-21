# Providers side by side: run 20261221-providers

The same agent, tools, prompt and retrieval on eval-v1, one conversation per question, seed 0 (eval/compare_providers.py). Stage 1: the names and events were looked up right. Stage 2: the results the agent saw hold the answer. Neither reads the answer's wording: judge it against the verified answer below.

| Provider | Answered | Stage 1 passed | Stage 2 passed | Steps per question | Model s per question |
|---|---|---|---|---|---|
| anthropic | 10 of 10 | 10 | 10 | 3.2 | 5.2 |
| gemini | 10 of 10 | 10 | 10 | 2.8 | 3.4 |

## q02: How many majors has Raydish won?

**Verified answer (Cortex, eval-v1):** 6 official event wins, all counted as 1v1: - North America - Summer Championship 2022 (2022-07-31) - North America - Winter Championship 2023 (2023-02-05) - Trial of Ymir - North America (2024-02-18) - Trial of Heimdall - North America (NSIG) (2024-07-14) - Trial of Laufey - North America (Moose Wars) (2024-08-25) - Eternal Sports Crew Battle Championship 2026 - North America (2026-08-30), a crew battle: a team result, counted as 1v1 No 2v2 wins.

- **anthropic** (stage 1 pass, stage 2 pass; 3 steps, 3.5 s): Raydish has won 6 official events. All 6 are in 1v1, and none are in 2v2. I took "majors" to mean official events, since every event in the data is official. One of the six is a crew battle, the Eternal Sports Crew Battle Championship 2026 - North America, which counts as 1v1. The other five are: - North America Summer Championship 2022 - North America Winter Championship 2023 - Trial of Ymir - North America (2024) - Trial of Heimdall - North America (2024) - Trial of Laufey - North America (2024)
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 5.6 s): Raydish has won 6 official events (majors), all of which were in 1v1 (including 1 crew battle).

## q04: What does Impala vs Balloonboy's history look like?

**Verified answer (Cortex, eval-v1):** Impala leads BBBalloonBoy 2-1 in 1v1 sets at official events (8-4 in games), DQs and forfeits left out: - Trial of Frigg - North America (Moose Wars), 2024-03-17: Impala won 3-0 - Trial of Skuld - North America, 2024-08-04: Impala won 3-1 - Brawlhalla World Championship Expo 2024 (BCX 2024), 2024-11-15: BBBalloonBoy won 3-2 They never met in 2v2. Both placed at 23 of the same official 1v1 events and 3 of the same 2v2 events.

- **anthropic** (stage 1 pass, stage 2 pass; 4 steps, 6.6 s): At official events, in 1v1, Impala won 2 of their 3 sets against BBBalloonBoy (formerly BalloonBoy) and lost 1. In games, Impala won 8 and lost 4. From BBBalloonBoy's side, that is 1 set won and 2 lost. They have never faced each other in 2v2. - **Trial of Frigg – North America (Moose Wars), March 2024:** Impala won 3–0. - **Trial of Skuld – North America, August 2024:** Impala won 3–1. - **Brawlhalla World Championship Expo 2024, November 2024:** BBBalloonBoy won 3–2.
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 2.5 s): At official events in 1v1, Impala leads the head-to-head record against BBBalloonBoy (formerly BalloonBoy) with 2 wins and 1 loss across 3 sets (8 games won to 4 lost). Their individual sets: - **Trial of Frigg - North America (Moose Wars)** (2024-03-17): Impala won 3–0 - **Trial of Skuld - North America** (2024-08-04): Impala won 3–1 - **Brawlhalla World Championship Expo 2024** (2024-11-15): BBBalloonBoy won 3–2 In 2v2, Impala and BBBalloonBoy never met on opposing teams.

## q06: Who has megd played with in 2v2 tournaments, and how did they place?

**Verified answer (Cortex, eval-v1):** megD has had 17 partners at official 2v2 events. The most frequent: - Raydish: 20 events, best 2nd - hardymj: 4 events, best 9th - Winged_Shell: 3 events, best 17th - bestjava and buko pandan: 2 events each, best 5th - Walshy and Moni-: 2 events each, best 7th - JuicyDiaper: 2 events, best 25th and nine more with one event each: Snowy!! (7th), Anon Alex, Cody Travis and flowerVS (9th), Ultra and warmsink26 (13th), wubz (17th), iLLu and .kira (25th).

- **anthropic** (stage 1 pass, stage 2 pass; 6 steps, 17.5 s): At official events, megD has played 2v2 with 17 different partners. That covers 46 results in 2v2, with no wins. Their best placement is 2nd, which they reached twice. Their 2v2 medals are two 2nds and one 3rd, and they have 15 top 8s in 2v2. Partners, most events together first, with the results of megD and that partner as a team: \| Partner \| Events together \| Medals together \| Top 8s together \| Best together \| \|---\|---\|---\|---\|---\| \| Raydish \| 20 \| 3 \| 9 \| 2nd \| \| hardymj \| 4 \| 0 \| 0 \| 9th \| \| Winged_Shell \| 3 \| 0 \| 0 \| 17th \| \| bestjava \| 2 \| 0 \| 2 \| 5th \| \| buko pandan \| 2 \| 0 \| 1 \| 5th \| \| Moni- \| 2 \| 0 \| 1 \| 7th \| \| Walshy \| 2 \| 0 \| 1 \| 7th \| \| JuicyDiaper \| 2 \| 0 \| 0 \| 25th \| \| Snowy!! \| 1 \| 0 \| 1 \| 7th \| \| Anon Alex \| 1 \| 0 \| 0 \| 9th \| \| Cody Travis \| 1 \| 0 \| 0 \| 9th \| \| flowerVS \| 1 \| 0 \| 0 \| 9th \| \| Ultra \| 1 \| 0 \| 0 \| 13th \| \| warmsink26 \| 1 \| 0 \| 0 \| 13th \| \| wubz \| 1 \| 0 \| 0 \| 17th \| \| .kira \| 1 \| 0 \| 0 \| 25th \| \| iLLu \| 1 \| 0 \| 0 \| 25th \| Raydish is by far megD's main partner. They played 20 of megD's 46 2v2 events together, from the Worlds Expo 2022 to the Autumn Championship NA 2026. All 3 of megD's 2v2 medals came with Raydish: - **2nd:** North America Autumn Championship 2023 - **2nd:** Autumn Championship NA 2026 - **3rd:** DreamHack San Diego 2023 Their other results together include 4th at the Worlds Expo 2023, 4th at the Summer Doubles Championship NA 2024 and 4th at the Spring Championship NA 2026.
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 3.2 s): In official 2v2 events, megD has played with 17 different partners: 1. **Raydish**: 20 events, 3 medals (all silver or bronze), 9 top 8s, best placement 2nd 2. **hardymj**: 4 events, best placement 9th 3. **Winged_Shell**: 3 events, best placement 17th 4. **bestjava**: 2 events, 2 top 8s, best placement 5th 5. **buko pandan**: 2 events, 1 top 8, best placement 5th 6. **Moni-**: 2 events, 1 top 8, best placement 7th 7. **Walshy**: 2 events, 1 top 8, best placement 7th 8. **JuicyDiaper**: 2 events, best placement 25th 9. **Snowy!!**: 1 event, 1 top 8, best placement 7th 10. **Anon Alex**: 1 event, best placement 9th 11. **Cody Travis**: 1 event, best placement 9th 12. **flowerVS**: 1 event, best placement 9th 13. **Ultra**: 1 event, best placement 13th 14. **warmsink26**: 1 event, best placement 13th 15. **wubz**: 1 event, best placement 17th 16. **.kira**: 1 event, best placement 25th 17. **iLLu**: 1 event, best placement 25th

## q08: Who has the best record against marckiemoo?

**Verified answer (Cortex, eval-v1):** By 1v1 set win rate against Marckiem00 at official events, among players with at least 5 sets against them (DQs and forfeits left out): 1. V3M_T4NQUIL0: 3-2 (60%) 2. Raydish: 6-7 (46%) 3. gdsandstorm: 4-7 (36%) V3M_T4NQUIL0 is the only one of them with a winning record.

- **anthropic** (stage 1 pass, stage 2 pass; 3 steps, 3.8 s): Among players with at least 5 official 1v1 sets against Marckiem00 (formerly ECHO \| Marckiemoo), **V3M_T4NQUIL0** has the best record. They have won 3 of 5 sets (60%). The next best are: - **Raydish:** 6 wins and 7 losses in 13 sets (46.2%). - **gdsandstorm:** 4 wins and 7 losses in 11 sets (36.4%). - **Mounir:** 2 wins and 5 losses in 7 sets (28.6%). - **yüz:** 3 wins and 9 losses in 12 sets (25%). I read "best record" as the highest win rate. Only players with at least 5 sets against Marckiem00 count, and DQs and forfeits are left out.
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 2.4 s): At official events, among players with at least 5 1v1 sets against Marckiem00, the player with the best record against them is V3M_T4NQUIL0, with 3 wins and 2 losses (a 60.0% win rate across 5 sets).

## q11: What is Raydish's most dominant tournament win?

**Verified answer (Cortex, eval-v1):** By games lost across the run (fewest first, then fewest sets dropped, then most games won): the Trial of Laufey - North America (Moose Wars) (2024-08-25), where Raydish won all 9 sets, 25 games to 2: two 2-0s, then 3-0, 3-1, 3-0, 3-0, 3-0 (Bunny meow), 3-0 and 3-1 (both against BBBalloonBoy). The other wins: Trial of Heimdall (10 sets, 27-7 in games), NA Winter Championship 2023 (10 sets, 25-7), Trial of Ymir (10 sets, 27-8), NA Summer Championship 2022 (15 sets, one dropped, 37-9). The 2026 NA Crew Battle Championship win is left out: its sets are crew against crew, so not comparable.

- **anthropic** (stage 1 pass, stage 2 pass; 3 steps, 4.0 s): Raydish's most dominant win at official events (1v1 and 2v2 both counted) was the Trial of Laufey - North America (Moose Wars) on 2024-08-25, in 1v1. They won all 9 sets, 25 games to 2, and dropped no sets. I ranked dominance by the fewest games lost, then the fewest sets dropped, then the most games won. Next best were two more 1v1 wins: - **Trial of Heimdall - North America (NSIG), 2024-07-14:** 10 sets, no sets dropped, games 27–7. - **North America - Winter Championship 2023:** 10 sets, no sets dropped, games 25–7.
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 2.7 s): Raydish's most dominant official tournament win was at the **Trial of Laufey - North America (Moose Wars)** on August 25, 2024, in 1v1. Across the run, Raydish won 9 sets with 0 sets dropped, winning 25 games and losing only 2.

## q13: who won winters 2023 na 1v1

**Verified answer (Cortex, eval-v1):** Raydish won the North America - Winter Championship 2023 1v1 (2023-02-05); STING RAY was 2nd.

- **anthropic** (stage 1 pass, stage 2 pass; 2 steps, 1.8 s): Raydish won the 1v1 at the North America Winter Championship 2023, an official event held on 2023-02-05. I took "winters 2023 na 1v1" to mean that event.
- **gemini** (stage 1 pass, stage 2 pass; 2 steps, 1.5 s): Raydish won the 1v1 at the North America Winter Championship 2023 (Winters 2023 NA 1v1) at official events.

## q30: who won ceo dreamland 2020

**Verified answer (Cortex, eval-v1):** Nobody: CEO Dreamland 2020 (planned for 2020-03-13) wasn't held. It was cancelled due to COVID-19. Brawlhalla CEO Dreamland ONLINE followed on 2020-03-28 and 29: gdsandstorm won the 1v1, and gdsandstorm and Boomie the 2v2.

- **anthropic** (stage 1 pass, stage 2 pass; 2 steps, 2.2 s): CEO Dreamland 2020 as first scheduled (1v1, 2020-03-13) was cancelled because of COVID-19, so it has no winner. The event that followed was Brawlhalla CEO Dreamland ONLINE, and gdsandstorm won both of its events at official events: - **1v1 (2020-03-29):** gdsandstorm won. - **2v2 (2020-03-28):** Boomie and gdsandstorm won as a team.
- **gemini** (stage 1 pass, stage 2 pass; 2 steps, 3.3 s): CEO Dreamland 2020 (the in-person tournament scheduled for March 2020) was cancelled due to COVID-19 and was not held. However, the replacement online event, **Brawlhalla CEO Dreamland ONLINE**, took place in March 2020, and its winners were: - **1v1:** Sandstorm - **2v2:** Boomie and Sandstorm

## q37: Who has won the most official tournaments?

**Verified answer (Cortex, eval-v1):** gdsandstorm, with 48 official event wins, a tournament's 1v1 and 2v2 counted separately: 30 in 1v1 (2 of them crew battles, team results) and 18 in 2v2. Next: Boomie 44, acno? 36, TigerBrawlhalla 34 and Zivai 31.

- **anthropic** (stage 1 n/a, stage 2 pass; 2 steps, 3.9 s): By official wins (1st places) in both modes, the player with the most is **gdsandstorm**, with 48. That is 30 in 1v1 and 18 in 2v2. Their total also includes 2 crew battle wins, which count as 1v1. The top 5 are: 1. gdsandstorm: 48 (30 in 1v1, 18 in 2v2) 2. Boomie: 44 (12 in 1v1, 32 in 2v2) 3. acno?: 36 (13 in 1v1, 23 in 2v2) 4. TigerBrawlhalla: 34 (26 in 1v1, 8 in 2v2) 5. Zivai: 31 (23 in 1v1, 8 in 2v2) A tournament's 1v1 and 2v2 are separate events, so a player who wins both gets two wins. Taking 1v1 alone, gdsandstorm also leads these five with 30 wins. Boomie's wins are mostly 2v2.
- **gemini** (stage 1 n/a, stage 2 pass; 2 steps, 4.7 s): gdsandstorm has won the most official tournaments (events), with 48 wins at official events (30 in 1v1, 18 in 2v2, and 2 in crew battles). Here are the top players by official tournament wins: 1. gdsandstorm – 48 wins (30 1v1, 18 2v2, 2 crew battles) 2. Boomie – 44 wins (12 1v1, 32 2v2, 2 crew battles) 3. acno? – 36 wins (13 1v1, 23 2v2) 4. TigerBrawlhalla – 34 wins (26 1v1, 8 2v2) 5. Zivai – 31 wins (23 1v1, 8 2v2, 1 crew battle)

## q40: who has raydish lost to the most in 1v1

**Verified answer (Cortex, eval-v1):** gdsandstorm: 10 of Raydish's 1v1 set losses at official events came against gdsandstorm (Raydish is 3-10 against them). Next: luna 8 (1-8), Marckiem00 7 (6-7) and BBBalloonBoy 6 (4-6).

- **anthropic** (stage 1 pass, stage 2 pass; 3 steps, 4.2 s): In 1v1 sets at official events, Raydish has lost most often to **gdsandstorm**, who has beaten Raydish 10 times and lost to them 3 times in 13 sets. The next most are: - **luna:** 8 wins, 1 loss (9 sets). - **Marckiem00:** 7 wins, 6 losses (13 sets). - **BBBalloonBoy:** 6 wins, 4 losses (10 sets). - **Mounir:** 4 wins, 0 losses (4 sets). I read "lost to the most" as the most set losses to one opponent. DQs and forfeits aren't counted.
- **gemini** (stage 1 pass, stage 2 pass; 4 steps, 4.5 s): By official 1v1 sets at official events, the player Raydish has lost to the most is gdsandstorm, with 10 losses (and 3 wins against them across 13 sets). Here are the top 5 players Raydish has lost to the most in 1v1: 1. **gdsandstorm**: 10 losses, 3 wins (13 sets) 2. **luna**: 8 losses, 1 win (9 sets) 3. **Marckiem00**: 7 losses, 6 wins (13 sets) 4. **BBBalloonBoy**: 4 losses, 6 wins (10 sets) 5. **Mounir**: 4 losses, 0 wins (4 sets)

## q45: who has earned more money, raydish or impala?

**Verified answer (Cortex, eval-v1):** Raydish's career earnings are $83,825 (Stats API, as of 2026-10-02).

- **anthropic** (stage 1 pass, stage 2 pass; 4 steps, 4.0 s): Raydish has earned more, going by the figures available. His career earnings are $83,825 (Stats API figure as of 2026-10-02). Impala has no earnings figure recorded, so I can't compare an amount for him. A missing figure doesn't mean he earned nothing. The data only has earnings for players with a Power Rankings entry.
- **gemini** (stage 1 pass, stage 2 pass; 3 steps, 3.2 s): Raydish has earned more money. According to the official career earnings figures from the Stats API (as of 2026-10-02), Raydish has recorded career earnings of $83,825. Impala does not have a recorded career earnings figure in the official data (earnings figures are only present for players with a PR ranking).
