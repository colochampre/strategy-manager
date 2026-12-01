# Skipped openings

Split out of `manual-trading` (its L14), where MT.6 refused a same-side overlap at the opening.

## The problem

An opening that reaches a user's subscription can end without a position: no capital available in the pool, an
overlap with another strategy's position on the pair, a suspension, a pair the strategy does not allow. Each one is a
`signal_deliveries` row with status `REJECTED` and an `outcome_reason`, and the user sees it one at a time in
Notifications. Nothing tells them how often it happens.

## What the owner asked

- 2026-11-29: "al usuario le podría servir tener una estadística de la cantidad y % de operaciones omitidas o
  perdidas, ya sea por falta de capital disponible, o este tipo de superposiciones"
- 2026-11-30, on where: "yo lo pondría dentro de la tarjeta actual de Saldo disponible, reemplazando Posiciones
  abiertas, que de todos modos se muestra inmediatamente abajo en su propia tarjeta cuando hay alguna posición
  abierta. Se pude mostrar el total de aperturas, omitidas y %. Si no entrasen todos los datos ahí sin que se
  desborde, se acotan los datos y se aclara en un tooltip que tampoco desborde"

## Proposed scope

1. **The Overview's balance card (ex1).** Its fourth cell, Open positions, becomes "Aperturas omitidas". The figure is
   the percentage, and under it "N de M". The dotted label opens a tooltip leftwards. The tooltip says how many
   openings reached the user's subscriptions in the pool, how many did not happen, and why, by cause:
   - lack of available capital;
   - an overlap with another strategy;
   - other causes.
2. **The same range as the card's other cells.** The whole history, per pool.
3. **The causes, from the refusal codes.**
   - Capital: `NO_AVAILABILITY`, `INSUFFICIENT_AVAILABILITY`, `REQUEST_BELOW_MIN_ORDER_SIZE` and
     `PARTIAL_BELOW_MIN_ORDER_SIZE`.
   - Overlap: `SAME_SIDE_POSITION_HELD` and `OPPOSITE_POSITION_HELD`.
   - Other: every other refusal of an opening.
4. **Counts, not money.** The eye that hides balances leaves the cell as it is (ex2).

## Open questions

- Whether simulated openings count. Simulation refuses openings too: for capital, a suspension, a pair not allowed,
  an archived strategy and the holding guards. Only LIVE refuses for the key, the leverage cap and the MT.4/MT.6
  overlap. A rejected delivery does not record the mode it was decided in.
- How an opening is told from a close on a delivery. The signal's type says it, but a reverse carries both halves.
- Privacy: the statistic shows the user's own data in a new way. That may need the policy and its version bumped.
