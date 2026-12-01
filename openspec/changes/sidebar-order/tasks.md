# Tasks: Sidebar order

What `proposal.md` describes: the sidebar's order, Vincular exchange in the foot, and a dot on Notificaciones and on
Vincular exchange. One branch per PR, cut from an up-to-date `main`. Runner: frontend `npm test`; strict TDD.

## Specs

The owner's words are quoted as written.

- **S1 The order.** L1: "Me recomendaron ordenar el sidebar de la siguiente forma: Penel de control, Mis operaciones,
  Estrategias, Notificaciones, Vincular exchange. Bajar Notificaciones porque es importante, pero normalmente es una
  sección de consulta secundaria." and "Si la aplicación tiene una barra lateral persistente, dejaría Vincular
  exchange al final, separado visualmente del resto mediante un divisor. Es una acción de configuración, no una
  sección de navegación cotidiana." and "No mencioné las nuevas opciones Mis operaciones y Guia, porque la
  recomendacion fue previa a su implementación, asique consideralas para el orden también."
- **S2 The dots.** L1: "para Vincular exchange que si el usuario todavía no tiene ningún exchange conectado, podés
  mostrar un indicador de estado (como el punto de la campana de notificaciones) para llamar su atención. Una vez
  conectado, deja de ser prioritario. Además agregar el mismo punto del botón notificaciones de la parte superior
  derecha a la opción de Notificaciones del sidebar."
  - L3: "que queden alineados los puntos de notificacion y vincular exchange con las flechitas de despliegue de
    Estrategias y Administración"
- The approved prototype is the spec (L4): ex20 of `openspec/changes/panel-redesign/visual/project/Redesign.html`.

## Tasks

- [x] SB.0 (S1, S2) The prototype: ex20, the sidebar expanded and collapsed with both dots lit. Route: inline, by the
  parent. Rendered with headless Edge before the owner saw it; the dots' centres measured on the chevrons' (240 px).
  Approved (L4).
- [x] SB.1 (S1, S2) The sidebar as the approved ex20, on desktop and in the phone's menu. Route: inline, by the
  parent.
  - `useNavigation()` lists Overview, My trades, Strategies, Notifications and Guide, and hands Link exchange to the
    foot, above the Administration group. The drawer draws the same body.
  - Notifications' dot comes from `useUnseenKinds()`, the bell's own rule moved into a hook both use, in the bell's
    `DOT_TONE`. Link exchange's dot is amber (`bg-decision`) while `GET /credentials` lists no `STORED` key, and is
    not drawn until that answer arrives.
  - The shell now reads `GET /credentials` once, for that dot. Two guards moved with it, each with the reason: the
    amber allow-list gains `shared/layout/Sidebar.tsx`, and My account's test pins one read of the keys, the
    sidebar's, instead of none (the page itself still asks for none).
  - RED on assertions for the order, both dots and their placement. The two "no dot" cases passed at once and were
    proven by lighting both dots always: both went red.
  - The tests that pinned the old order were updated to it (`Shell`, `AppShell`, `AdminNavigation`, `NavTrades`).
  - Gate: `npm run lint` clean; `npm test` 192 files, 4558 tests passed.
  - Rendered on the fixture panel with no key and a Safety unseen: both dots' centres at x 215, the chevrons' x 215;
    collapsed, at the icon's corner; as ex20.
  - Rebased onto `main` after PR #178: the prototype conflicted where ex20 and ex21 were both added, and was rebuilt
    as `main` plus the same 85 lines of ex20, which now follows ex21. Gate after it: `npm run lint` clean, `npm test`
    193 files, 4563 tests passed.
  - PR #179 merged 2026-12-01 with a merge commit, `bae0a99fedf3`.
  - Deployed 2026-12-01 by the owner (`panel_bae0a99fedf3.sh`), frontend only, no migration and no restart: the
    checkout pulled as `strategy`, then the panel bundle published (pps.6), archive SHA-256
    `dea992442eaeec06194d8d98d14c792fbdd1c4f4aa0993d5b6593cf152f05242`. The VPS printed `OK`, `readable`, and
    `bae0a99fedf3` for the bundle, the checkout and the served `build.txt`.

## Log

- L1 (2026-12-01, owner): "Me recomendaron ordenar el sidebar de la siguiente forma: Penel de control, Mis
  operaciones, Estrategias, Notificaciones, Vincular exchange. Bajar Notificaciones porque es importante, pero
  normalmente es una sección de consulta secundaria. Adicionalmente, me recomendaron para Vincular exchange que si el
  usuario todavía no tiene ningún exchange conectado, podés mostrar un indicador de estado (como el punto de la
  campana de notificaciones) para llamar su atención. Una vez conectado, deja de ser prioritario. Además agregar el
  mismo punto del botón notificaciones de la parte superior derecha a la opción de Notificaciones del sidebar. Si la
  aplicación tiene una barra lateral persistente, dejaría Vincular exchange al final, separado visualmente del resto
  mediante un divisor. Es una acción de configuración, no una sección de navegación cotidiana. Qué opinas? Cambiarías
  o agregarías algo? No mencioné las nuevas opciones Mis operaciones y Guia, porque la recomendacion fue previa a su
  implementación, asique consideralas para el orden también."
  - The assistant's answer: Guía last in the navigation, as reference; Vincular exchange in the existing foot, over
    the divider, rather than a second divider; the exchange's dot in amber (`decision`), so it does not read as
    "unread".
- L2 (2026-12-01, owner): "Sí, armá los dos prototipos, por favor"
- L3 (2026-12-01, owner, on ex20): "En el de sidebar haría un pequeño ajuste: que queden alineados los puntos de
  notificacion y vincular exchange con las flechitas de despliegue de Estrategias y Administración"
- L4 (2026-12-01, owner, on the adjusted ex20): "Apruebo"
