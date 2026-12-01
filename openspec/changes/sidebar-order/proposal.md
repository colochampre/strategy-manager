# Sidebar order

## The problem

The sidebar lists Panel de control, Notificaciones, Mis operaciones, Estrategias, Vincular exchange and Guía. A
section read now and then (Notificaciones) sits above the ones used every day, and a configuration action (Vincular
exchange) sits among the navigation. Nothing in the sidebar says when Notifications has something new, which only the
top row's bell shows, nor that a user still has no exchange connected.

## What the owner asked

- 2026-12-01: "Me recomendaron ordenar el sidebar de la siguiente forma: Penel de control, Mis operaciones,
  Estrategias, Notificaciones, Vincular exchange. Bajar Notificaciones porque es importante, pero normalmente es una
  sección de consulta secundaria. Adicionalmente, me recomendaron para Vincular exchange que si el usuario todavía no
  tiene ningún exchange conectado, podés mostrar un indicador de estado (como el punto de la campana de
  notificaciones) para llamar su atención. Una vez conectado, deja de ser prioritario. Además agregar el mismo punto
  del botón notificaciones de la parte superior derecha a la opción de Notificaciones del sidebar. Si la aplicación
  tiene una barra lateral persistente, dejaría Vincular exchange al final, separado visualmente del resto mediante un
  divisor. Es una acción de configuración, no una sección de navegación cotidiana."

## Proposed scope

1. **The order.** The navigation: Panel de control, Mis operaciones, Estrategias, Notificaciones, Guía. Vincular
   exchange moves to the foot, under the divider that already separates Administración, Mi cuenta and Cerrar sesión.
   The phone's menu uses the same list.
2. **Notificaciones gets the bell's dot**: the same colour, lit and cleared by the same rule.
3. **Vincular exchange gets an amber dot** (`decision`, the colour of what asks the user to act) while the user has
   no exchange connected; it goes once one is.
4. **Both dots sit in the column of the chevrons** of Estrategias and Administración; collapsed, at the icon's corner.
