# Providers side by side: run 20261221-pool-models

The same agent, tools, prompt and retrieval on eval-v1, one conversation per question, seed 0 (eval/compare_providers.py). Stage 1: the names and events were looked up right. Stage 2: the results the agent saw hold the answer. Neither reads the answer's wording: judge it against the verified answer below.

| Provider | Answered | Stage 1 passed | Stage 2 passed | Steps per question | Model s per question |
|---|---|---|---|---|---|
| gemini-3.1-flash-lite | 10 of 10 | 10 | 10 | 2.7 | 3.8 |
| gemini-3.5-flash-lite | 10 of 10 | 10 | 10 | 2.8 | 4.0 |

## q02: How many majors has Raydish won?

**Verified answer (Cortex, eval-v1):** 6 official event wins, all counted as 1v1: - North America - Summer Championship 2022 (2022-07-31) - North America - Winter Championship 2023 (2023-02-05) - Trial of Ymir - North America (2024-02-18) - Trial of Heimdall - North America (NSIG) (2024-07-14) - Trial of Laufey - North America (Moose Wars) (2024-08-25) - Eternal Sports Crew Battle Championship 2026 - North America (2026-08-30), a crew battle: a team result, counted as 1v1 No 2v2 wins.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 9.6 s): Raydish has won 6 official events in total, all of which were in 1v1 (including one crew battle).
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 3.0 s): Raydish has won 6 official events (majors), all of which were in 1v1 (including 1 crew battle). They have not won any official 2v2 events.

## q04: What does Impala vs Balloonboy's history look like?

**Verified answer (Cortex, eval-v1):** Impala leads BBBalloonBoy 2-1 in 1v1 sets at official events (8-4 in games), DQs and forfeits left out: - Trial of Frigg - North America (Moose Wars), 2024-03-17: Impala won 3-0 - Trial of Skuld - North America, 2024-08-04: Impala won 3-1 - Brawlhalla World Championship Expo 2024 (BCX 2024), 2024-11-15: BBBalloonBoy won 3-2 They never met in 2v2. Both placed at 23 of the same official 1v1 events and 3 of the same 2v2 events.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 5.3 s): In 1v1 at official events, Impala has won 2 of their 3 sets against BBBalloonBoy (formerly BalloonBoy). Impala won 8 games and lost 4. They have never met in 2v2. Their 1v1 history is as follows: * Impala beat BBBalloonBoy 3–0 at Trial of Frigg - North America (Moose Wars) in March 2024. * Impala beat BBBalloonBoy 3–1 at Trial of Skuld - North America in August 2024. * BBBalloonBoy beat Impala 3–2 at Brawlhalla World Championship Expo 2024 in November 2024.
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 3.9 s): At official events in 1v1, Impala leads the head-to-head record against BBBalloonBoy (formerly BalloonBoy) with 2 wins and 1 loss across 3 sets (8 games won to 4 lost). Their individual sets: - **Trial of Frigg - North America (Moose Wars)** (2024-03-17): Impala won 3–0 - **Trial of Skuld - North America** (2024-08-04): Impala won 3–1 - **Brawlhalla World Championship Expo 2024** (2024-11-15): BBBalloonBoy won 3–2 In 2v2, Impala and BBBalloonBoy never met on opposing teams.

## q06: Who has megd played with in 2v2 tournaments, and how did they place?

**Verified answer (Cortex, eval-v1):** megD has had 17 partners at official 2v2 events. The most frequent: - Raydish: 20 events, best 2nd - hardymj: 4 events, best 9th - Winged_Shell: 3 events, best 17th - bestjava and buko pandan: 2 events each, best 5th - Walshy and Moni-: 2 events each, best 7th - JuicyDiaper: 2 events, best 25th and nine more with one event each: Snowy!! (7th), Anon Alex, Cody Travis and flowerVS (9th), Ultra and warmsink26 (13th), wubz (17th), iLLu and .kira (25th).

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 4.0 s): In 2v2 tournaments at official events, megD has played with 17 partners. Their most frequent partner has been Raydish, with whom they played 20 events and achieved a best placement of 2nd. Here are megD's partners, ranked by the number of events played together: \| Partner \| Events Together \| Best Placement \| \| :--- \| :--- \| :--- \| \| Raydish \| 20 \| 2nd \| \| hardymj \| 4 \| 9th \| \| Winged_Shell \| 3 \| 17th \| \| bestjava \| 2 \| 5th \| \| buko pandan \| 2 \| 5th \| \| Moni- \| 2 \| 7th \| \| Walshy \| 2 \| 7th \| \| JuicyDiaper \| 2 \| 25th \| \| Snowy!! \| 1 \| 7th \| \| Anon Alex \| 1 \| 9th \| \| Cody Travis \| 1 \| 9th \| \| flowerVS \| 1 \| 9th \| \| Ultra \| 1 \| 13th \| \| warmsink26 \| 1 \| 13th \| \| wubz \| 1 \| 17th \| \| .kira \| 1 \| 25th \| \| iLLu \| 1 \| 25th \|
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 14.5 s): At official events in 2v2, megD has played with 17 partners across 46 events. Ordered by the most events played together, their partners and results are: 1. **Raydish**: 20 events, 3 medals (all 2nd/3rd place finishes), 9 top 8s, best placement 2nd 2. **hardymj**: 4 events, best placement 9th 3. **Winged_Shell**: 3 events, best placement 17th 4. **bestjava**: 2 events, 2 top 8s, best placement 5th 5. **buko pandan**: 2 events, 1 top 8, best placement 5th 6. **Moni-**: 2 events, 1 top 8, best placement 7th 7. **Walshy**: 2 events, 1 top 8, best placement 7th 8. **JuicyDiaper**: 2 events, best placement 25th 9. **Snowy!!**: 1 event, 1 top 8, best placement 7th 10. **Anon Alex**: 1 event, best placement 9th 11. **Cody Travis**: 1 event, best placement 9th 12. **flowerVS**: 1 event, best placement 9th 13. **Ultra**: 1 event, best placement 13th 14. **warmsink26**: 1 event, best placement 13th 15. **wubz**: 1 event, best placement 17th 16. **.kira**: 1 event, best placement 25th 17. **iLLu**: 1 event, best placement 25th

## q08: Who has the best record against marckiemoo?

**Verified answer (Cortex, eval-v1):** By 1v1 set win rate against Marckiem00 at official events, among players with at least 5 sets against them (DQs and forfeits left out): 1. V3M_T4NQUIL0: 3-2 (60%) 2. Raydish: 6-7 (46%) 3. gdsandstorm: 4-7 (36%) V3M_T4NQUIL0 is the only one of them with a winning record.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 7.1 s): By official 1v1 records at official events, among players with at least five sets against Marckiem00, V3M_T4NQUIL0 has the best win rate against them, winning three of their five sets (60% win rate).
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 4.3 s): At official events, among players with at least 5 1v1 sets against Marckiem00, the player with the best record against them is V3M_T4NQUIL0, with 3 wins and 2 losses (a 60.0% win rate across 5 sets).

## q11: What is Raydish's most dominant tournament win?

**Verified answer (Cortex, eval-v1):** By games lost across the run (fewest first, then fewest sets dropped, then most games won): the Trial of Laufey - North America (Moose Wars) (2024-08-25), where Raydish won all 9 sets, 25 games to 2: two 2-0s, then 3-0, 3-1, 3-0, 3-0, 3-0 (Bunny meow), 3-0 and 3-1 (both against BBBalloonBoy). The other wins: Trial of Heimdall (10 sets, 27-7 in games), NA Winter Championship 2023 (10 sets, 25-7), Trial of Ymir (10 sets, 27-8), NA Summer Championship 2022 (15 sets, one dropped, 37-9). The 2026 NA Crew Battle Championship win is left out: its sets are crew against crew, so not comparable.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 2.0 s): Raydish's most dominant tournament win at official events was the Trial of Laufey - North America (Moose Wars) in 2024, where they won the 1v1 event with 25 games won and only 2 games lost across 9 sets, without dropping a single set.
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 3.9 s): Raydish's most dominant official tournament win was at the **Trial of Laufey - North America (Moose Wars)** on August 25, 2024, in 1v1. Across the run, Raydish won 9 sets with 0 sets dropped, winning 25 games and losing only 2.

## q13: who won winters 2023 na 1v1

**Verified answer (Cortex, eval-v1):** Raydish won the North America - Winter Championship 2023 1v1 (2023-02-05); STING RAY was 2nd.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 2 steps, 1.3 s): Raydish won the 1v1 at the North America Winter Championship 2023.
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 2 steps, 1.2 s): Raydish won the 1v1 at the North America Winter Championship 2023 (Winters 2023 NA 1v1) at official events.

## q30: who won ceo dreamland 2020

**Verified answer (Cortex, eval-v1):** Nobody: CEO Dreamland 2020 (planned for 2020-03-13) wasn't held. It was cancelled due to COVID-19. Brawlhalla CEO Dreamland ONLINE followed on 2020-03-28 and 29: gdsandstorm won the 1v1, and gdsandstorm and Boomie the 2v2.

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 2 steps, 1.4 s): CEO Dreamland 2020 as a tournament was cancelled due to COVID-19 and did not have any results. However, the Brawlhalla CEO Dreamland ONLINE tournament was held in its place in 2020. At the Brawlhalla CEO Dreamland ONLINE: * The 1v1 winner was Sandstorm. * The 2v2 winners were Boomie and Sandstorm.
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 2 steps, 1.8 s): CEO Dreamland 2020 (the on-site event scheduled for March 2020) was not held and was cancelled due to COVID-19. However, for **Brawlhalla CEO Dreamland ONLINE** held in March 2020: - **1v1:** gdsandstorm won. - **2v2:** Boomie and gdsandstorm won.

## q37: Who has won the most official tournaments?

**Verified answer (Cortex, eval-v1):** gdsandstorm, with 48 official event wins, a tournament's 1v1 and 2v2 counted separately: 30 in 1v1 (2 of them crew battles, team results) and 18 in 2v2. Next: Boomie 44, acno? 36, TigerBrawlhalla 34 and Zivai 31.

- **gemini-3.1-flash-lite** (stage 1 n/a, stage 2 pass; 2 steps, 1.6 s): By official tournament wins, including both 1v1 and 2v2 events, the player with the most victories is sandstorm with 48 total wins (30 in 1v1, 18 in 2v2, and 2 in crew battles). Note that 1v1 and 2v2 events are counted separately, and crew battle results are counted as 1v1.
- **gemini-3.5-flash-lite** (stage 1 n/a, stage 2 pass; 2 steps, 1.8 s): gdsandstorm has won the most official tournaments, with 48 wins (30 in 1v1, 18 in 2v2, and 2 crew battles) at official events. Here are the top players by official tournament wins: 1. gdsandstorm – 48 wins (30 in 1v1, 18 in 2v2, 2 crew battles) 2. Boomie – 44 wins (12 in 1v1, 32 in 2v2, 2 crew battles) 3. acno? – 36 wins (13 in 1v1, 23 in 2v2) 4. TigerBrawlhalla – 34 wins (26 in 1v1, 8 in 2v2) 5. Zivai – 31 wins (23 in 1v1, 8 in 2v2, 1 crew battle)

## q40: who has raydish lost to the most in 1v1

**Verified answer (Cortex, eval-v1):** gdsandstorm: 10 of Raydish's 1v1 set losses at official events came against gdsandstorm (Raydish is 3-10 against them). Next: luna 8 (1-8), Marckiem00 7 (6-7) and BBBalloonBoy 6 (4-6).

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 2.6 s): In 1v1 at official events, Raydish has lost the most sets to the following players: 1. **GDSandstorm**: 10 losses 2. **Luna**: 8 losses 3. **Marckiem00**: 7 losses 4. **BBBalloonBoy**: 6 losses 5. **Mounir**: 4 losses
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 4 steps, 2.9 s): At official events in 1v1, Raydish has lost the most sets to gdsandstorm, with 10 losses (and 3 wins in 13 sets). The top 5 players Raydish has lost to the most in 1v1 are: 1. **gdsandstorm**: 10 losses (3 wins, 13 sets total) 2. **luna**: 8 losses (1 win, 9 sets total) 3. **Marckiem00**: 7 losses (6 wins, 13 sets total) 4. **BBBalloonBoy**: 6 losses (4 wins, 10 sets total) 5. **Mounir**: 4 losses (0 wins, 4 sets total)

## q45: who has earned more money, raydish or impala?

**Verified answer (Cortex, eval-v1):** Raydish's career earnings are $83,825 (Stats API, as of 2026-10-02).

- **gemini-3.1-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 2.9 s): Raydish has earned $83,825 in career earnings. Impala does not have a recorded career earnings figure, as the official records only include earnings for players who have appeared in the official Power Rankings.
- **gemini-3.5-flash-lite** (stage 1 pass, stage 2 pass; 3 steps, 2.4 s): Raydish has earned $83,825 according to the official career earnings figures (as of 2026-10-02), whereas Impala's career earnings are not recorded in the official data (earnings figures are only available for players with a PR ranking).
