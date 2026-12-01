# Tasks: Skipped openings

What `proposal.md` describes: a statistic of the openings a user's subscriptions did not make, in the Overview's
balance card. One branch per PR, cut from an up-to-date `main`. Runners: backend `uv run pytest`, frontend
`npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 The statistic.** L1: "al usuario le podría servir tener una estadística de la cantidad y % de operaciones
  omitidas o perdidas, ya sea por falta de capital disponible, o este tipo de superposiciones"
- **S2 Where it is drawn.** L2: "yo lo pondría dentro de la tarjeta actual de Saldo disponible, reemplazando
  Posiciones abiertas, que de todos modos se muestra inmediatamente abajo en su propia tarjeta cuando hay alguna
  posición abierta. Se pude mostrar el total de aperturas, omitidas y %. Si no entrasen todos los datos ahí sin que se
  desborde, se acotan los datos y se aclara en un tooltip que tampoco desborde"
  - The approved prototype is the spec (L4): ex1, ex2 and ex3 of
    `openspec/changes/panel-redesign/visual/project/Redesign.html`.

## Tasks

- [x] SO.0 (S2) The prototype: ex1 (the tooltip drawn open), ex2 (hidden balances) and ex3 (a phone, long figures).
  Route: inline, by the parent. Rendered with headless Edge before the owner saw it. Approved (L4).
  - The cell: "Aperturas omitidas", a dotted label; the percentage as the figure; "N de M" under it. "aperturas" was
    dropped from the sub line: on a phone "128 de 1.024 aperturas" left about 12 px of slack, "128 de 1.024" leaves
    about 70.
  - The tooltip opens leftwards from the label, with the breakdown by cause.
- [ ] SO.1 (S1, S2) The contract: what counts, the migration if any, the read model, the privacy question.
- [ ] SO.2 (S1, S2) The statistic in the panel, as the approved ex1.

## Log

- L1 (2026-11-29, owner, `manual-trading` L14): "al usuario le podría servir tener una estadística de la cantidad y %
  de operaciones omitidas o perdidas, ya sea por falta de capital disponible, o este tipo de superposiciones"
- L2 (2026-11-30, owner): "Actualmente, se pueden rechazar aperturas en modo simulación? Con respecto a dónde
  mostrarlo, yo lo pondría dentro de la tarjeta actual de Saldo disponible, reemplazando Posiciones abiertas, que de
  todos modos se muestra inmediatamente abajo en su propia tarjeta cuando hay alguna posición abierta. Se pude mostrar
  el total de aperturas, omitidas y %. Si no entrasen todos los datos ahí sin que se desborde, se acotan los datos y se
  aclara en un tooltip que tampoco desborde"
  - Answered: yes. Simulation refuses openings for capital (it reads the real pool balance minus the simulated
    reservations, `allocate_capital.py:420`), a suspension, a pair not allowed, an archived strategy and the holding
    guards. Only LIVE refuses for the key, the leverage cap and the MT.4/MT.6 overlap.
- L3 (2026-11-30, owner, on drawing the prototype that way): "Sí, armá el prototipo así"
- L4 (2026-11-30, owner, on ex1 to ex3): "Apruebo"
