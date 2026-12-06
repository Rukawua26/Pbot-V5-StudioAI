# dashboard-operational-view: contenido antes que estetica

El dashboard no se define por como se ve sino por que preguntas operativas responde.
Esta feature fija ese contenido primero y recien despues produce direcciones visuales.

## Specs

- S1: "Contenido operativo primero, despues las direcciones (recomendado)" — la vista se
  define por las preguntas que responde, no por su apariencia. Ninguna direccion visual se
  elige antes de que el contenido este fijado.
- S2: **Modo sin ambiguedad.** Hoy `mode` en el snapshot solo puede ser `REAL` o `PAPER`
  (`core/state_snapshot.py:132,180`); SHADOW es un flag por trade (`:176`), nunca un valor de
  modo, y la UI tiene "SHADOW" escrito a mano (`dashboard/static/index.html:1140`). La vista
  debe mostrar el modo real de cada posicion y de la sesion, sin etiquetas fijas.
- S3: **Proteccion visible.** Distinguir un stop que vive en el exchange de una comprobacion
  en proceso. El id solo no alcanza: SHADOW falsifica `sl_exchange_order_id` como
  `shadow-sl-<hex>` (`core/execution_adapters.py:307-338`). El indicador combina modo y id, con
  **cuatro** estados y no tres: `EXCHANGE`, `PROCESS` (simulacion SHADOW/PAPER, esperado),
  `UNVERIFIED` (modo real, stop local pero sin orden confirmada en el exchange: **incidente**) y
  `NONE` (sin stop usable). `PROCESS` y `UNVERIFIED` no pueden compartir etiqueta: una es
  normal y la otra es una emergencia que hay que ver gritar. Solo `EXCHANGE` sobrevive a que
  el proceso se apague.
- S4: **Recuperacion visible.** Por posicion abierta: tiempo observado contra reloj de pared,
  y si hubo hueco de monitoreo. Requiere agregar `clock_offset_minutes`,
  `recovery_gap_minutes` y `recovery_gap_at` al whitelist por trade del snapshot
  (`core/state_snapshot.py:154-176`); hoy solo existen en memoria (`core/bot_guardian.py:85-88`).
- S5: **Cierre visible.** `exit_reason` incluido `RECOVERY_GAP` ya se persiste
  (`core/trade_exit.py:387-392,455`) y llega por `/api/v1/trades`; la vista debe separar un
  cierre por recuperacion de una decision de estrategia.
- S6: **Riesgo visible.** Por posicion: riesgo en % y en USD, y distancia al stop. Hoy el
  riesgo se calcula transitoriamente (`core/trade_entry.py:1008`, `final_risk_usd`) y se
  descarta; la distancia al stop es derivable de `entry_price`/`sl` que ya se exponen.
- S7: **Frescura honesta.** El bot escribe el snapshot atomicamente cada 2 s a
  `/dev/shm/sniper_state.json` (`core/state_snapshot.py:11,245-261`) y el API lo lee por
  request devolviendo `state_age_s` (`tools/dashboard_api_server.py:288-296`). La vista debe
  mostrar esa edad y nunca presentar datos rancios como si fueran en vivo.
- S8: **Sin endpoints inexistentes.** El HTML llama `/api/v1/terminal/overview`
  (`index.html:3146`), `/api/v1/terminal/prices` (`:3670`) y `POST /config/env/toggle`
  (`:5985`), que no existen en el backend FastAPI: solo en `server.js:806,1273,1261`. Tambien
  conmuta a un panel `consensus` sin `data-pane` (`:2549`). Toda vista nueva usa endpoints
  reales; los muertos se corrigen o se eliminan.
- S9: **Sin build.** El dashboard se sirve como archivo estatico
  (`tools/dashboard_api_server.py:53-55,181-195`). No se introduce paso de build, bundler ni
  framework nuevo.
- S10: **Alcance incremental.** Esta feature agrega la vista operativa y corrige lo que hoy
  miente; no reescribe las 6813 lineas de `index.html`. La poda del resto de la superficie de
  producto es una decision aparte.

## Tasks

- T1: S1-S10 - route parent - commit: none — DONE: contenido operativo fijado en este
  documento, derivado del inventario real del transporte (`/dev/shm` + cola de comandos) y no
  de suposiciones.
- T2: S4,S6 - route worker - commit: none — agregar al whitelist del snapshot los campos
  faltantes por trade (`clock_offset_minutes`, `recovery_gap_minutes`, `recovery_gap_at`,
  `sl_exchange_order_id`) y un indicador de proteccion; sin tocar el formato de
  `/api/v1/state`.
- T3: S2,S3,S4,S5,S7 - route worker - commit: none — DONE. Seccion `#operational-view` siempre
  visible arriba del panel con pestañas: veredicto de peor caso nombrando las posiciones REAL no
  protegidas por EXCHANGE con `state_age_s`, pill de proteccion con los cuatro estados (etiqueta +
  glifo + borde, nunca solo color), barra observado/no observado calculada como `duration_s` menos
  `clock_offset_minutes`, y libro de cierres con `exit_reason` separando `RECOVERY_GAP`. Modo por
  posicion derivado del snapshot. Estado roncio visible, coleccion vacia honesta, valores faltantes
  como "SIN DATO". **S6 COMPLETA del lado cliente** (antes parcial, ver L14): `dashboard/static/operational.js`
  deriva el riesgo por posicion como `abs(entry_price - sl) * amount` (funciones `opRiskUsd`,
  `opRiskPctOfBalance`, `opRiskLine`) y lo muestra en USD y como % del `balance` del snapshot;
  renderiza "SIN DATO" si falta un insumo o no es un numero finito positivo, y conserva el valor USD
  cuando solo falta el balance. Prueba con fixture: entry 91240.50, sl 89880.0, amount 0.011,
  balance 1247.80 da $14.97 y 1.20% del balance, igual que el artboard. **Salvedad conocida**: el %
  usa el balance ACTUAL del snapshot, no el balance al momento de entrar.
- T4: S8 - route worker - commit: none — DONE. Eliminado el label "SHADOW" fijo en cuatro sitios
  (`#mode-display`, `#cfg-stat-mode`, export fallback, `s.mode||'SHADOW'`); el modo se deriva del
  snapshot. Eliminadas las tres llamadas a rutas inexistentes (`/api/v1/terminal/overview`,
  `/api/v1/terminal/prices`, `POST /config/env/toggle`) y los dos conmutadores muertos de
  `consensus`. No se inventaron datos: el panel de configuracion queda de solo lectura y el panel
  terminal muestra una nota en vez de placeholders falsos. `tools/dashboard_api_server.py` NO se
  toco. **Guarda nueva**: `tests/test_dashboard_client_contract.py` (4 tests) lee las rutas reales
  del app FastAPI y falla si el cliente llama a una que no existe, si vuelve a haber un label de
  modo fijo, o si la vista operativa deja de referenciar sus campos.
- T7: S6 - route parent - commit: none — SUPERADA (ver L14): no hizo falta ningun cambio de backend;
  la derivacion en el cliente cubre S6. Historial: se planteo capturar `risk_usd` en el dict del
  trade al entrar (`core/trade_entry.py`) por ser runtime de entrada y no proyeccion.
- T5: S1 - route parent - commit: none — direcciones visuales como artboards en `design/`,
  elegir una, recien despues implementar.
- T6: S9,S10 - route gentle-ai-verify - commit: none — verificacion de que la vista muestra
  datos reales (no inventados) y de que el snapshot no cambia de forma.

## Log

- L1: "ahora la aprte visual del bot la podemos mejorar o esperamos que termine el job".
- L2: Humano eligio "Contenido operativo primero, despues las direcciones (recomendado)".
  Restriccion vigente: un backtest usa 2 workers de CPU; solo se hace trabajo de I/O. No se
  levanta el API server ni se corre ningun build durante la corrida.
- L3: Inventario read-only del transporte: el server NO importa el bot; lee
  `/dev/shm/sniper_state.json` por request y escribe comandos como archivos JSON en
  `/dev/shm/sniper_cmd` que el bot reclama por rename. Agregar un campo cuesta una linea en el
  whitelist de `core/state_snapshot.py`; `/api/v1/state` no cambia.
- L4: Tres hallazgos que justifican la feature: (a) el modo SHADOW no existe como valor de
  modo y la UI lo escribe a mano; (b) parte del JS llama endpoints que solo existen en
  `server.js`, no en el backend que realmente sirve; (c) el tiempo mostrado por posicion es
  reloj de pared, justo lo que el fix `exit-clock-observed-time` dejo de usar para decidir.
- L5: Auth del dashboard verificada: la cookie de control se emite solo intercambiando
  `X-Control-API-Key`, comparada con `hmac.compare_digest`, con `SNIPER_CONTROL_API_KEY` de
  16+ caracteres (`tools/dashboard_api_server.py:37-46,159-175,197-210`). El agujero del
  audit de 2026-11-01 esta cerrado; invertir aca no es invertir sobre algo inseguro.
- L6: T2 implementado por worker: 14 tests, 5 claves nuevas en el whitelist por trade, forma
  del snapshot congelada por 3 tests. Leidos con los saneadores existentes, sin calcular ni
  persistir nada nuevo.
- L7: El padre corrigio la spec de S3: el worker implemento fielmente el enunciado de tres
  estados, pero eso ponia a SHADOW (simulacion normal) y a REAL sin id de exchange
  (incidente) bajo la misma etiqueta `PROCESS`. Se agrega `UNVERIFIED` para el modo real con
  stop local y sin orden confirmada, y la UI solo puede tratar `EXCHANGE` como protegido con
  el proceso apagado. S6 sigue pendiente: `risk_usd` no vive en el trade, asi que exponerlo
  exige calcular o persistir algo nuevo; queda para una unidad aparte.
- L8: Direcciones visuales escritas en `design/dashboard-operativo/`: `01-guard-board.html`
  (veredicto primero, tabla ordenada por gravedad), `02-position-dossier.html` (ficha por
  posición con riel de cierres) y `03-observation-timeline.html` (línea de tiempo de 24 h que
  hace visible el tiempo no observado). Escenario idéntico y coherente en los tres: sesión
  REAL, 4 abiertas cubriendo EXCHANGE/PROCESS/UNVERIFIED, apagado 20:15→07:30 (11 h 15 m) y
  una posición cerrada con RECOVERY_GAP. Sin tocar `dashboard/static/index.html`. Artboards
  autocontenidos, solo system fonts, cero CDN, WCAG AA y `prefers-reduced-motion` respetado.
  Recomendación del padre pendiente de elección del humano.
- L9: Humano eligio la direccion **03 Línea de observación** sobre la recomendacion del padre
  (01 Tablero de guardia). Se acepta la eleccion y se cierra su unica carencia: el artboard 03
  no respondia "¿estoy expuesto?" de un vistazo, asi que se le incorporo arriba el veredicto de
  peor caso con el conteo de posiciones sin proteccion y la frescura, sin quitarle la identidad
  de linea de tiempo. Tradeoff del manifiesto actualizado. Las otras dos siguen como
  alternativas, no se borran. `dashboard/static/index.html` sigue sin tocarse: la implementacion
  real (T3/T4) espera la decision sobre las preguntas de aprendizaje y de coste.
- L10: Humano eligio implementar el dashboard. T3/T4 entregados sobre `dashboard/static/index.html`
  (447 inserciones, 51 borrados, diff localizado a la vista nueva y a las correcciones) mas la
  guarda `tests/test_dashboard_client_contract.py`. El RED de la guarda contra el archivo previo
  nombro las tres rutas muertas (`/api/v1/terminal/overview`, `/api/v1/terminal/prices`,
  `/config/env/toggle`) y los cuatro labels de modo fijos. **No verificado visualmente**: no se
  abrio navegador, no se levanto el servidor ni el bot; layout, temas, responsive, iconos y
  proporciones de la barra quedan sin comprobar, y los estados se ejercitaron solo con instantaneas
  sinteticas en node. S6 parcial: falta riesgo USD/% (T7). Nota de proceso: las entradas L8 y L9 se
  habian escrito por error en un archivo homonimo (`dashboard-operativo-view.md`); se restauraron
  aca y el huerfano se elimino.
- L11: Eje temporal compartido de 24 h implementado en `operational.js`/`operational.css`: una sola
  banda agregada de no observacion para todas las filas, barras posicionadas contra la ventana
  compartida y clamp para posiciones de mas de 24 h. Tres defectos visuales se encontraron SOLO con
  un render de Chromium headless, ningun test los detecto: la ultima etiqueta del eje chocaba con el
  encabezado "PROTECCION", el caption quedaba debajo de la barra y el borde de la banda tachaba el
  texto del caption. Los tres corregidos. Costos declarados: la caja de la banda todavia cruza la
  linea del caption, pero cero pixeles de banda se pintan sobre el texto (recorte opaco); y por
  debajo de 1100px la banda pierde sus bordes de 1px.
- L12: Borrado de codigo muerto en `index.html` guiado por una auditoria por panel: 19 funciones JS
  muertas y cuatro paneles sin boton de pestaña (blocked, executed, equity, intelligence), mas los
  modales de correlacion y CSS huerfano. El panel `config` se conservo porque SI tiene boton de
  pestaña (la auditoria del padre erro y el worker lo corrigio). Superficie de control completa
  conservada (pause, resume, scan, sync wallet, rebase, recover halt, panic, close position,
  breakeven). `index.html` paso de 6848 a 3917 lineas, y a 3820 tras un barrido de CSS.
- L13: La suite completa detecto que `tests/test_dashboard_auth.py` exigia que la UI llamara a
  `/intelligence/generate`, cuyo unico llamador vivia en el panel borrado. La expectativa obsoleta se
  retiro y se invirtio (la UI no debe llamarlo fuera de `controlRequest`), sin debilitar las
  aserciones de auth. Suite tras el fix: 1729 tests OK.
- L14: S6 cerrada del lado cliente (ver T3); T7 superada.
- L15: Se borraron las alternativas no elegidas 01-guard-board y 02-position-dossier por pedido del humano; queda solo 03 (implementada). design/ nunca se habia commiteado, asi que el borrado es definitivo.
