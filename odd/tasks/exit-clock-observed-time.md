# exit-clock-observed-time: el decaimiento temporal mide tiempo observado

El bot corre en una PC, se prende a la mañana y se apaga a la noche. Hoy el exit engine
mide el decaimiento por reloj de pared desde `open_time`, así que toda posición que pasa
la noche sale forzada en el primer tick del guardian al arrancar. Esta feature hace que
el decaimiento cuente solo el tiempo realmente monitoreado y registra el hueco.

## Specs

- S1: "Tiempo observado: lo apagado no cuenta (recomendado)" — el tiempo en que el bot
  estuvo apagado no cuenta para time-decay ni flat-vol. La posición sigue viva con su
  stop del exchange y reanuda su reloj al arrancar. Incluye el Time Limit de duración
  máxima (`MAX_TRADE_DURATION_MINUTES`), que por el mismo reloj de pared forzaba el
  cierre de una posición restaurada en el primer tick (`core/bot_guardian.py:833-844`).
- S2: "El gap queda registrado y los cierres post-gap se etiquetan aparte" — el hueco de
  monitoreo se persiste en el trade y los cierres afectados quedan marcados para que el
  aprendizaje pueda distinguirlos de una decisión de estrategia pura.
- S3: Comportamiento previo intacto cuando no hay hueco: con offset 0 el resultado debe
  ser idéntico al actual, sin excepción. Esta es la propiedad de seguridad de la feature.
- S4: No se renombra el motivo real de una salida legítima. El etiquetado marca el
  contexto de recuperación; no inventa una causa distinta de la que ocurrió.
- S5: La etiqueta de recuperación debe existir también en REAL. Hoy el relabel
  `RECOVERY_GAP` está detrás de `if trade.get("is_shadow", False)` (`core/trade_exit.py:361`),
  así que en REAL un cierre forzado por apagado se registra como decisión normal.
- S6: Un hueco se detecta reutilizando el timestamp de última observación que ya existe
  (`last_guardian_check`) y el umbral configurable `EXIT_RECOVERY_GAP_MINUTES` (default 30,
  coherente con la comprobación de staleness de `core/trade_exit.py:376-385`).
- S7: No se agrega reloj paralelo. Un único escalar de offset por trade; nada de acumular
  por tick ni de reescribir `open_time`.
- S8: Separación de modos intacta: el cambio aplica a PAPER/SHADOW/REAL sin mezclar
  simulación con ejecución real.

## Tasks

- T1: S1,S3,S6,S7 - route worker - commit: none — `core/risk/exit_engine_v1.py`:
  `_bars_elapsed` acepta minutos observados (u offset) con default que preserva el
  comportamiento actual; ambos consumidores (time-decay y flat-vol) usan tiempo observado.
- T2: S1,S2,S6,S7 - route worker - commit: none — detección del hueco en el punto donde ya
  se actualiza `last_guardian_check`; persistencia de `clock_offset_minutes` (y minutos del
  último hueco) en el trade.
- T3: S2,S4,S5 - route worker - commit: none — propagación al cierre: marcar el trade como
  afectado por hueco y extender el etiquetado `RECOVERY_GAP`/dirty fuera de shadow-only, sin
  cambiar el `exit_reason` de salidas legítimas.
- T4: S3,S6 - route worker - commit: none — tests: offset 0 preserva exactamente el
  comportamiento previo; un hueco de N minutos no dispara time-decay al reiniciar; el
  decaimiento sí dispara cuando el tiempo observado alcanza el umbral; el hueco queda
  persistido y el cierre queda marcado en REAL y en SHADOW.
- T5: S3,S5 - route gentle-ai-verify - commit: none — verificación independiente de
  riesgo (runtime crítico, cierre de posiciones) con `Risk: item 3`.
- T6: S1,S3 - route worker - commit: none — Time Limit por tiempo observado en
  `core/bot_guardian.py:833-844`, reutilizando el mismo offset; sin offset el resultado
  es idéntico al actual. Añadido tras T5 (ver L6).
- T7: S6 - route worker - commit: none — validar y acotar `EXIT_RECOVERY_GAP_MINUTES`:
  un valor <= 0 convierte cada tick normal en un hueco, dispara el offset y desactiva
  permanentemente time-decay y flat-vol. Añadido tras T5 (ver L6).
- T8: S1,S2,S4,S6,S7 - route worker - commit: none — cerrar los advisories no
  bloqueantes de la revision independiente de `d691d61` con un test por hallazgo:
  hueco caducable para el relabel (`RECOVERY_GAP`), suelo del umbral, persistencia del
  sello con throttle, guarda de omision sin hueco fantasma, aviso de saneado visible,
  `datetime` en el parseo del cierre y verificacion de los helpers de procedencia.
  Regla elegida por hallazgo en L9. Añadido tras L8.

## Log

- L1: Pregunta del humano: el bot corre en la PC, se prende a la mañana y se apaga a la
  noche; todo debe considerar ese modo. Pidió arreglar el reloj de las salidas.
- L2: Defecto verificado: `core/risk/exit_engine_v1.py:48-54` calcula
  `(utc_now() - open_time) // 60`; con `EXIT_TIME_DECAY_BARS=4` (`core/config/manager.py:248`)
  y `EXIT_FLAT_TIME_DECAY_BARS=3` (`:261`), una posición restaurada tras 12 h supera ambos
  umbrales en el primer tick y sale etiquetada `TIME_DECAY_*`.
- L3: Segundo defecto verificado: el relabel `RECOVERY_GAP` y el `is_dirty` viven dentro de
  `if trade.get("is_shadow", False)` (`core/trade_exit.py:361-386`); en REAL no existe.
- L4: Humano eligió "Tiempo observado: lo apagado no cuenta (recomendado)".
- L5: Riesgo declarado: runtime crítico, afecta cuándo se cierran posiciones y qué datos
  entran al aprendizaje. Requiere test-first y verificación independiente (T5).
- L6: T5 verificación independiente: PASS en los 8 specs. Paridad S3 con 3432 casos y 0
  diferencias; ambos consumidores reciben el offset; 10000 ticks normales sin acumulación;
  revertir el cambio rompe 17 tests de 33 (guards reales); el etiquetado REAL no alcanza
  la colocación de órdenes ni la garantía de HARD SL. Confirmado que `last_guardian_check`
  no tenía ningún writer en el repo (`git grep HEAD` → solo un read en trade_exit.py:366).
  Hallazgo que amplía el alcance: el cierre por Time Limit seguía en reloj de pared
  (`core/bot_guardian.py:833-844`), así que una posición restaurada se cerraba igual en el
  primer tick por esa vía; el síntoma reportado en L1 persistía. Por eso se agregan T6 y
  T7. Advisories registrados: el baseline del hueco sobre-cuenta tras un crash duro (la
  posición vive más, nunca menos: dirección segura) y `EXIT_RECOVERY_GAP_MINUTES <= 0`
  envenena el reloj (T7). Se incorporó a tests el probe durable del verificador
  (`tests/test_exit_clock_observed_time_verifier.py`, 6 tests con matriz de paridad).
- L7: T6/T7 implementados y el umbral se sanea también en `core/trade_exit.py` (una línea,
  aplicada por el padre). 101 tests enfocados OK. Queda pendiente la verificación
  independiente de T6/T7: la primera delegación se perdió porque el proceso padre fue
  interrumpido a mitad de vuelo, así que no cuenta como verificación hecha.
- L8: Corrida del oráculo por el motor legado abortada: deadlock el 2026-12-06 07:12 por
  suspensión del sistema (`Operation 'suspend' finished`). El padre quedó en
  `futex_do_wait`, los 3 workers idle al 0% CPU y `explore: ADAUSDT` fue toda la salida en
  9 h 05 m. Sin OOM y sin reinicio (uptime 17 h). Conclusión: el motor legado no sobrevive
  a la operación real de esta máquina. La corrida se relanza con `tools/research_pipeline.py`
  (`--split validate --workers 2`), cuya paridad ya está demostrada, y la nota de ejecución
  quedó anexada a `docs/research/prereg-stop-cost.md` sin tocar ninguna regla congelada.
- L9: T8. 14 advisories de la revision de `d691d61`, regla elegida por hallazgo:
  1. `R3-gap-relabel-permanence` + `R4-002` (causa: `core/bot_guardian.py` escribia
     `recovery_gap_minutes` en la deteccion y `core/trade_exit.py:387` lo leia como
     permanente): la etiqueta se acota a la **ventana de observacion posterior al hueco**
     — se mantiene mientras el trade acumule menos de un umbral de tiempo observado desde
     `recovery_gap_at`. Referencia = `last_guardian_check`, no reloj de pared, para que un
     segundo apagado no cuente como observacion; como `recovery_gap_at` se reescribe en
     cada hueco, la diferencia entre ambos sellos es exactamente el tiempo observado tras
     el hueco. Se descarto limpiar el campo en el guardian porque el estado persistido
     seguiria envenenando un cierre tras reinicio. `core/trade_helpers.py:
     exit_recovery_gap_is_current`.
  2. `R3-threshold-no-floor` + `R4-003` (causa: `exit_recovery_gap_threshold_minutes`
     aceptaba cualquier positivo, y `tests/test_guardian_recovery_gap_clock.py` fijaba
     0.5 min como si fuera valido): suelo `EXIT_RECOVERY_GAP_MIN_MINUTES=5.0` aplicado en
     el punto de comparacion, muy por encima del ritmo del loop, con un aviso unico. El
     default de 30 min no cambia. El test que usaba 0.5 pasa a 12 min porque describia la
     misconfiguracion.
  3. `R1-gap-overcount-after-hard-crash` + `R3-open-time-baseline-overcount` + `R4-001`
     (causa: el sello solo se persistia al detectar hueco): se persiste cada
     `OBSERVATION_PERSIST_MINUTES=15` min por trade abierto. 15 min acota el sobre-conteo
     de un crash duro a ese tramo y cuesta 4 escrituras por hora por trade (frente a 720/h
     si fuera por tick); se guarda `last_guardian_check_persisted_at` para que el throttle
     sobreviva al reinicio. Test existente del verificador (10000 ticks sin escritura)
     pasa a exigir escrituras acotadas: el cambio de comportamiento es exactamente T8/3.
  4. `R3-phantom-gap-skip-path` (causa: `_observe_trade_clock` estaba despues de las
     guardas de omision): la observacion se sella al tocar el trade, antes de las guardas.
     Un trade omitido (p.ej. `PARTIAL_FILL`) sigue vigilado y no acumula tiempo fantasma; un
     apagado real si se acumula. La persistencia se salta para trades en cierre, para no
     resucitar una fila que el cierre esta borrando.
  5. `R1-silent-threshold-fallback` (causa: sustitucion silenciosa por el default): un
     aviso visible y unico (`print` + metrica `config_sanitized`) por valor y motivo.
  6. `R3-datetime-passthrough-parse`: NO reproducible. `parse_datetime_utc`
     (`core/time_utils.py`) ya acepta `datetime` y lo normaliza a UTC, asi que
     `core/trade_exit.py:_trade_datetime` no degrada a `None`. Se añade un test que fija
     la propiedad (no habia RED posible); sin cambio de codigo.
  7. `R1-dead-stop-provenance-helpers` + `R3-unused-sl-protection-helpers`: no hay codigo
     muerto. `core/state_snapshot.py:174-178` consume `exit_clock_offset_minutes`,
     `exit_recovery_gap_minutes`, `exit_recovery_gap_at`, `sl_exchange_order_id` y
     `sl_protection_source` (que usa los `SL_PROTECTION_*`), y el campo del dashboard es
     `sl_protected_by`. No se borra nada; se añade un probe que escribe el snapshot y
     verifica los cinco campos.
  8. `R4-004` (`core/bot_guardian.py:89-93`) y `R4-005` (`core/trade_exit.py:377-383`):
     sus textos llegaron omitidos por el limite del transporte. Leidas esas lineas, su
     defecto evidente es el mismo que los items 1 y 4 (sello permanente en el bloque de
     escritura del hueco; staleness calculado con la misma ventana) y queda cerrado por
     esas correcciones; ademas el log del hueco ahora imprime el umbral aplicado, que era
     lo unico invisible de esas lineas.
  Tests: 7 nuevos — 5 con RED reproducido (items 1,2,3,4,5) y 2 pines donde el defecto
  no existia (items 6 y 7). 58 tests enfocados OK en los cinco modulos del cambio; 50 en
  `tests.test_trade_exit`, `tests.test_exit_engine_v1` y `tests.test_bot_guardian_hard_sl`.
  `tests/test_guardian_time_limit_parity_verifier.py` quedo ajustado al suelo en el mismo
  cambio: `test_thresholds_below_the_floor_are_raised` espera `EXIT_RECOVERY_GAP_MIN_MINUTES`
  para 0.5/1/4.9 y `VALID` empieza en 5, asi que el arbol entregado ya no afirma que 0.5 y
  1 min sean umbrales validos (corregido en L10; la nota anterior pedia un ajuste que ya
  estaba hecho).
- L10: Cierre de los 9 advisories de la revision de `5aa19d2` (6 hallazgos). Cinco son
  defectos reales del arbol entregado (hallazgos 3, 4, 5 y 6 de esta lista, mas el `bot.db_lock`
  sin fallback que arrastraba el hallazgo 2). Dos afirmaciones de la revision no reproducen:
  el log nunca imprimio `umbral=0.0` y `nullcontext` ya estaba importado. Se corrigen el codigo
  muerto y la nota de L9, y cada afirmacion queda fijada con test:
  1. `R2-001`+`R3-001`: el log `RECOVERY_GAP` ya imprimia el umbral aplicado, porque la
     asignacion saneada vivia dentro de `if baseline is not None` y el log solo se emite con
     hueco detectado. Se elimina el arranque muerto `gap_threshold = 0.0` calculandolo
     siempre antes de la comparacion, y se fija con test el texto del log con umbral
     configurado (6.5 min) y con umbral saneado al suelo.
  2. `R4-nullcontext-fallback-unverified`: `nullcontext` ya estaba importado; el defecto real
     de esa rama era otro — el bloque del hueco usaba `with bot.db_lock` sin fallback, asi
     que un bot sin `db_lock` reventaba. Ambas escrituras pasan a un unico
     `_persist_observation` con `getattr(bot, "db_lock", None) or nullcontext()`. Test con
     bot sin `db_lock` (RED: `AttributeError`) y con `db_lock=None`.
  3. `R4-silent-baseline-persist-degradation`: el marcador se estampaba antes de escribir y
     la escritura no se inspeccionaba. Ahora se estampa solo tras escritura confirmada
     (`True` o retorno void; `False` y excepcion son fallo), con aviso+metrica acotados
     (`OBSERVATION_PERSIST_FAILED` / `guardian_observation_persist_failed`, uno por trade y
     15 min) para no inundar el log con la DB caida. Tests de fallo por retorno `False`, por
     excepcion repetida (un solo aviso) y de camino feliz (PRESERVE).
  4. `R4-closing-gap-marker-stamp-without-save`: en la rama del hueco el sello se estampaba
     antes de la guarda de cierre. El sello va con la escritura; un trade en cierre registra
     el hueco en memoria y no estampa. Test con `status=EXIT_SENT` (RED: marcador presente).
  5. `R2-002`+`R3-003`: `exit_recovery_gap_is_current` caia a `utc_now()` sin sello de
     observacion, asi que el propio apagado caducaba la etiqueta. Ahora un
     `last_guardian_check` ausente/vacio/no parseable conserva la etiqueta, igual que el
     `recovery_gap_at` corrupto, y el docstring lo dice. Test por `close_trade` con sello
     ausente, vacio y corrupto (RED: `is_dirty=0`).
  6. `R1-stale-odd-exception-note`+`R3-002`: nota de L9 corregida (el verificador de paridad
     ya lista 0.5/1/4.9 como casos elevados al suelo).
  Tests: 8 nuevos en `tests/test_guardian_recovery_gap_clock.py` (5 con RED) y 1 en
  `tests/test_trade_exit_recovery_gap.py` (RED con 3 subtests). Ningun test existente se
  debilito ni cambio de semantica.
- L11: T8, correccion nativa unica del hallazgo critico `R3-failed-save-retry-stalls`
  (corroborado). Causa: tras una escritura fallida el marcador `last_guardian_check_persisted_at`
  (correctamente) no avanza, asi que `_observation_persist_due` seguia vencido y el guardian
  reintentaba el `save` sincronico en cada tick bajo `db_lock`, retrasando los chequeos de
  proteccion. Regla: calendario de reintento aparte, en memoria (`_OBSERVATION_PERSIST_RETRY_AT`,
  por trade), sobre el reloj del tick (`now_dt`, no pared ni monotono, para que el test lo
  controle sin sleeps), con la cadencia existente `OBSERVATION_PERSIST_MINUTES`; se limpia con
  la primera escritura confirmada. El marcador exitoso no cambia ante fallo; la observacion
  (`last_guardian_check`) y el hueco siguen avanzando en cada tick; el fallo por `False` y
  por excepcion pasan ambos por el calendario. Sin config publica nueva. RED: 60 intentos en 60
  ticks (`AssertionError: 60 not less than or equal to 5`); GREEN: 41 tests OK en
  `tests.test_guardian_recovery_gap_clock` + `tests.test_trade_exit_recovery_gap`. El test
  existente de excepcion repetida avanza 16 min por intento (conserva sus asserts de
  marcador, un aviso y una metrica). Fuera de alcance, no tocados: lag del snapshot del
  marcador y excepciones de callbacks de telemetria. Pendiente: validacion independiente/nativa
  de T8.
