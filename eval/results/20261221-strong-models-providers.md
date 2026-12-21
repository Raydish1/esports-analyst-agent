# Providers side by side: run 20261221-strong-models

The same agent, tools, prompt and retrieval on eval-v1, one conversation per question, seed 0 (eval/compare_providers.py). Stage 1: the names and events were looked up right. Stage 2: the results the agent saw hold the answer. Neither reads the answer's wording: judge it against the verified answer below.

| Provider | Answered | Stage 1 passed | Stage 2 passed | Steps per question | Model s per question |
|---|---|---|---|---|---|
| gemini-3-flash-preview | 3 of 3 | 3 | 3 | 2.7 | 9.5 |
| gemini-3.6-flash | 0 of 3 | 3 | 0 | 0.0 | 0.0 |
| gemini-3.8-flash | 2 of 3 | 3 | 2 | 2.3 | 190.8 |
| gemini-4-hydrogen | 2 of 3 | 3 | 2 | 1.7 | 166.4 |
| gemini-helium | 3 of 3 | 3 | 3 | 2.7 | 104.5 |

## q02: How many majors has Raydish won?

**Verified answer (Cortex, eval-v1):** 6 official event wins, all counted as 1v1: - North America - Summer Championship 2022 (2022-07-31) - North America - Winter Championship 2023 (2023-02-05) - Trial of Ymir - North America (2024-02-18) - Trial of Heimdall - North America (NSIG) (2024-07-14) - Trial of Laufey - North America (Moose Wars) (2024-08-25) - Eternal Sports Crew Battle Championship 2026 - North America (2026-08-30), a crew battle: a team result, counted as 1v1 No 2v2 wins.

- **gemini-3-flash-preview** (stage 1 pass, stage 2 pass; 3 steps, 14.8 s): Raydish has won 6 official events, all in 1v1 (including one crew battle): * **Summer Championship 2022** (NA 1v1) * **Winter Championship 2023** (NA 1v1) * **Trial of Ymir** (2024 NA 1v1) * **Trial of Heimdall** (2024 NA 1v1) * **Trial of Laufey** (2024 NA 1v1) * **Eternal Sports Crew Battle Championship 2026** (NA Crew Battle)
- **gemini-3.6-flash** (stage 1 n/a, stage 2 fail; 0 steps, 0 s): (no answer: request error at step 1: <urlopen error Gemini API 503: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.>)
- **gemini-3.8-flash** (stage 1 n/a, stage 2 fail; 0 steps, 0 s): (no answer: request error at step 1: <urlopen error Gemini API 503: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.>)
- **gemini-4-hydrogen** (stage 1 pass, stage 2 pass; 3 steps, 320.4 s): Raydish has won **6** official events (counting "majors" as official events across both 1v1 and 2v2): **6 in 1v1** and **0 in 2v2**. One of those 1v1 wins is a crew battle (a team result counted as 1v1). His 6 official wins, oldest first: 1. North America Summer Championship 2022 (1v1) 2. North America Winter Championship 2023 (1v1) 3. Trial of Ymir – North America 2024 (1v1) 4. Trial of Heimdall – North America (NSIG) 2024 (1v1) 5. Trial of Laufey – North America (Moose Wars) 2024 (1v1) 6. Eternal Sports Crew Battle Championship 2026 – North America (1v1, crew battle)
- **gemini-helium** (stage 1 pass, stage 2 pass; 3 steps, 90.5 s): Raydish has won **6 official events** (all in 1v1; 0 in 2v2), counting crew battles as 1v1 (1 of those 6 wins is a crew battle, a team result). Note that "majors" refers to official events. His 6 wins, oldest first: 1. North America Summer Championship 2022 (1v1) 2. North America Winter Championship 2023 (1v1) 3. Trial of Ymir - North America (1v1) 4. Trial of Heimdall - North America (NSIG) (1v1) 5. Trial of Laufey - North America (Moose Wars) (1v1) 6. Eternal Sports Crew Battle Championship 2026 - North America (1v1, crew battle) *(In total, Raydish has 98 official event results: 55 in 1v1 and 43 in 2v2.)*

## q04: What does Impala vs Balloonboy's history look like?

**Verified answer (Cortex, eval-v1):** Impala leads BBBalloonBoy 2-1 in 1v1 sets at official events (8-4 in games), DQs and forfeits left out: - Trial of Frigg - North America (Moose Wars), 2024-03-17: Impala won 3-0 - Trial of Skuld - North America, 2024-08-04: Impala won 3-1 - Brawlhalla World Championship Expo 2024 (BCX 2024), 2024-11-15: BBBalloonBoy won 3-2 They never met in 2v2. Both placed at 23 of the same official 1v1 events and 3 of the same 2v2 events.

- **gemini-3-flash-preview** (stage 1 pass, stage 2 pass; 3 steps, 9.0 s): In 1v1 at official events, Impala won 2 and lost 1 of their 3 sets against BBBalloonBoy (formerly BalloonBoy). Impala won 8 games to BBBalloonBoy's 4. Their sets were: * **Trial of Frigg - North America (Moose Wars)**: Impala won 3–0. * **Trial of Skuld - North America**: Impala won 3–1. * **BCX 2024**: BBBalloonBoy won 3–2. The two have never met on opposite teams in 2v2. Their history as partners is also there to ask for.
- **gemini-3.6-flash** (stage 1 n/a, stage 2 fail; 0 steps, 0 s): (no answer: request error at step 1: <urlopen error Gemini API 503: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.>)
- **gemini-3.8-flash** (stage 1 pass, stage 2 pass; 4 steps, 378.8 s): At official events, **Impala** and **BBBalloonBoy (formerly BalloonBoy)** have met in 3 official 1v1 sets, with Impala leading the head-to-head **2–1** in sets (8–4 in games): - **Trial of Frigg NA 2024:** Impala won 3–0 - **Trial of Skuld NA 2024:** Impala won 3–1 - **BCX 2024 (1v1):** BBBalloonBoy won 3–2 In 2v2, their teams have never faced each other at official events, nor have they ever competed as teammates.
- **gemini-4-hydrogen** (stage 1 n/a, stage 2 fail; 0 steps, 0 s): (no answer: request error at step 1: <urlopen error Gemini API 503: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.>)
- **gemini-helium** (stage 1 pass, stage 2 pass; 3 steps, 192.3 s): At official events, **Impala** and **BBBalloonBoy (formerly BalloonBoy)** have played 3 sets against each other in 1v1 (with DQs, forfeits, and ties left out), and have never met on opposite teams in 2v2. Impala leads the 1v1 head-to-head **2–1** in sets (**8–4** in games): * **Trial of Frigg NA (Moose Wars):** Impala won 3–0 * **Trial of Skuld NA:** Impala won 3–1 * **BCX 2024:** BBBalloonBoy won 3–2

## q13: who won winters 2023 na 1v1

**Verified answer (Cortex, eval-v1):** Raydish won the North America - Winter Championship 2023 1v1 (2023-02-05); STING RAY was 2nd.

- **gemini-3-flash-preview** (stage 1 pass, stage 2 pass; 2 steps, 4.8 s): Raydish won the 1v1 at the North America Winter Championship 2023.
- **gemini-3.6-flash** (stage 1 n/a, stage 2 fail; 0 steps, 0 s): (no answer: request error at step 1: <urlopen error Gemini API 503: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.>)
- **gemini-3.8-flash** (stage 1 pass, stage 2 pass; 3 steps, 193.7 s): **Raydish** won the North America Winter Championship 2023 1v1.
- **gemini-4-hydrogen** (stage 1 pass, stage 2 pass; 2 steps, 178.8 s): Raydish won the North America Winter Championship 2023 in 1v1 (official events, 1v1).
- **gemini-helium** (stage 1 pass, stage 2 pass; 2 steps, 30.6 s): **Raydish** won the official **North America Winter Championship 2023** in 1v1.
