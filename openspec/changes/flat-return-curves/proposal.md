# Flat return curves

## The problem

The Overview's compounded-return chart draws a point for each UTC day with a close. A window whose first close comes
after its start, or whose last close comes before today, leaves the curve short of both edges while the axis goes on.
It shows most in 7D. The 30-day sparkline already carries the last value to today, but on the left it climbs in a
diagonal from 0% at the window's start to its first close, across days when nothing happened.

## What the owner asked

- 2026-12-01: "Los gráficos cuando llevan días sin operar, siguen aumentando fechas en su eje y dejan la curva en el
  camino sin completar por la derecha (no llegan al borde). Se puede hacer que la curva se planche durante el tiempo
  que no operó? Se nota mucho en la temporalidad 7D, cuando del lado izquierdo no hubo operaciones que coincidan con
  el comienzo del eje horizontal"

## Proposed scope

1. **Both ends drawn flat, in both charts** (the compounded-return chart and the balance card's sparkline):
   - from the window's start at 0%, the base the window is measured against (`sliceAndRebase`), to the day before
     its first close;
   - from the last close to today, at the last value.
2. **The drawdown line follows the same rule.**
3. **Nothing is invented.** The return is realized: with no close it does not change, so a flat line is what
   happened.
