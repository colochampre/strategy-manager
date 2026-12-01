# Tasks: Flat return curves

What `proposal.md` describes: the days with no close drawn flat at both ends of a return chart's window. One branch
per PR, cut from an up-to-date `main`. Runner: frontend `npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 The curve reaches both edges, flat where nothing closed.** L1: "Los gráficos cuando llevan días sin operar,
  siguen aumentando fechas en su eje y dejan la curva en el camino sin completar por la derecha (no llegan al borde).
  Se puede hacer que la curva se planche durante el tiempo que no operó? Se nota mucho en la temporalidad 7D, cuando
  del lado izquierdo no hubo operaciones que coincidan con el comienzo del eje horizontal"
  - L2, on the left end: 0% from the window's start to the day before its first close. L3: the sparkline too.
  - The approved prototype is the spec (L4): ex21 of `openspec/changes/panel-redesign/visual/project/Redesign.html`.

## Tasks

- [x] FC.0 (S1) The prototype: ex21, the 7D chart and the sparkline, with closes only on 28, 29 and 30 November.
  Route: inline, by the parent. Rendered with headless Edge before the owner saw it. Approved (L4).
- [ ] FC.1 (S1) Both charts drawn flat at both ends, as the approved ex21.

## Log

- L1 (2026-12-01, owner): "Los gráficos cuando llevan días sin operar, siguen aumentando fechas en su eje y dejan la
  curva en el camino sin completar por la derecha (no llegan al borde). Se puede hacer que la curva se planche durante
  el tiempo que no operó? Se nota mucho en la temporalidad 7D, cuando del lado izquierdo no hubo operaciones que
  coincidan con el comienzo del eje horizontal"
- L2 (2026-12-01, owner, on the assistant's proposal to start the window flat): "Desde el inicio de la ventana, decis
  de poner valor fijo en 0%?"
  - Answered: yes. The window is measured against its last value before the start (`sliceAndRebase`), so 0% there is
    the window's base, not an invented value.
- L3 (2026-12-01, owner): "El minigráfico de 30D si aplana la curva del lado derecho. De ahí saqué la idea. No se cómo
  maneje el lado izquierdo porque no tiene ejes"
  - Checked: the sparkline starts at 0% at the window's start, then runs in a diagonal to its first close
    (`Sparkline.tsx`). The same rule applies to it.
- L4 (2026-12-01, owner, on ex20 and ex21): "Apruebo el de gráficos."
