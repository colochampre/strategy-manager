# Tasks: Manual trading beside the system

What `proposal.md` agreed, built in the order the owner chose on 2026-11-28 (L3): the guide's prototype, then the alert routing, then the automatic booking of a shared close. One branch per PR, cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend `npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 A guide section.** Proposal item 1, widened by L3:
  - "Los avisos de subcuenta serían una recomendación de cómo usar la app de estrategias, que van a ir junto con otras recomendaciones y recordatorios/avisos, como por ejemplo un recordatorio para actualizar fechas de vencimiento de alertas de TradingView para usuarios con planes inferiores a premium. Como no va a ser un único aviso, conviene pensarlo como una seccion que abarque variaos aspectos que ayuden al usuario"
  - The sub-account advice (L2): "recomendarles la subcuenta, o en su defecto, evitar operar los pares de estrategias con posiciones abiertas, debido a estos problemas que se pueden generar, con la debida explicación del comportamiento de los exchanges en esas situaciones. Habrá que decidir donde proveer estos avisos y recomendaciones de manera cómoda en el panel. Si un aviso o recomendación corresponde a uno o algunos exchange en particular, también aclararlo."
  - A sub-account is recommended, never required (proposal item 1).
  - Prototype first; the approved prototype is the spec.
  - TradingView, read 2026-11-28: a standard alert lives at most two months (Basic one month, Essential and Plus two); open-ended alerts are for Premium and Ultimate only; no source says TradingView warns before an alert expires. Sources: https://www.tradingview.com/support/solutions/43000520149-introduction-to-tradingview-alerts/, https://www.tradingview.com/support/solutions/43000688759-i-upgraded-to-the-premium-plan-but-my-alerts-still-expiring-in-2-months/, https://www.tradingview.com/pricing/.
- **S2 Reconciliation still reads the whole pool.** Proposal item 2. An invariant of S3, not a change.
- **S3 The alert is routed by whether the system ever touched the symbol.** Proposal item 3, as agreed there on 2026-11-27.
- **S4 A full close shared by several allocations is booked automatically.** Proposal item 4, as agreed there on 2026-11-27.

## Tasks

- [ ] MT.0 (S1) The guide's prototype: ex17 in `openspec/changes/panel-redesign/visual/project/Redesign.html`, beside the panel's other screens. Route: inline, by the parent. Rendered with headless Edge before the owner sees it.
  - Drafted 2026-11-28: a Guide entry in the sidebar; a Reminders card (the TradingView alert expiry dates an author enters, with a notice 7 days before and on the day); the recommendations by topic, foldable, each naming the exchanges it applies to. Rendered with headless Edge at 1400 and 1600 px. Waiting on the owner.
- [ ] MT.1 (S1) The guide in the panel, as the approved ex17. Waits on MT.0's approval.
- [ ] MT.2 (S2, S3) The alert routing. Contract first, from a mapping of `reconciliation/` and `notifications/`.
- [ ] MT.3 (S4) The automatic booking of a shared close. Contract first.

## Log

- L1 (2026-11-12 and 2026-11-27, owner): the words quoted in `proposal.md`, "What the owner decided".
- L2 (2026-11-27, owner): "Vamos a tener que recordar con respecto a los usuarios, entre otras cosas, recomendarles la subcuenta, o en su defecto, evitar operar los pares de estrategias con posiciones abiertas, debido a estos problemas que se pueden generar, con la debida explicación del comportamiento de los exchanges en esas situaciones. Habrá que decidir donde proveer estos avisos y recomendaciones de manera cómoda en el panel. Si un aviso o recomendación corresponde a uno o algunos exchange en particular, también aclararlo."
- L3 (2026-11-28, owner, on the order proposed after `panel-redesign` closed: the sub-account advice's prototype, then the alert routing, then the automatic booking): "Si, dale con ese orden. Los avisos de subcuenta serían una recomendación de cómo usar la app de estrategias, que van a ir junto con otras recomendaciones y recordatorios/avisos, como por ejemplo un recordatorio para actualizar fechas de vencimiento de alertas de TradingView para usuarios con planes inferiores a premium. Como no va a ser un único aviso, conviene pensarlo como una seccion que abarque variaos aspectos que ayuden al usuario"
