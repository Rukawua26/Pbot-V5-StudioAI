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
