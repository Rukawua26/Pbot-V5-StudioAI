# research-pipeline-v2: capa de investigación con señales precomputadas

Reescribe **solo** la capa de investigación (backtesting offline) para que la señal TTF
se calcule una vez por `(símbolo, split)` y cada variante de salida sea un replay barato.
El runtime de ejecución no se toca. Paridad obligatoria contra el motor legado.

## Specs

- S1: "Reescribir solo la capa de investigación (recomendado)" — el runtime de ejecución
  (`core/execution_*`, `bot_wallet_sync`, `reconciliation`, `bot_guardian`, `trade_entry`)
  no se modifica. La capa nueva es offline y no altera comportamiento operativo.
- S2: "para no cometer los mismos errores que cometimos aquí" — la capa nueva debe
  reproducir los resultados del motor legado (`tools/stop_cost_backtest.py`) para A0/A1/A2.
  Sin paridad demostrada no hay reemplazo.
- S3: "hacer esa validación que se hizo de ocho símbolos ... tardó mucho tiempo" — un
  experimento de 8 símbolos con 3 variantes debe dejar de costar horas. La señal se
  precomputa una vez; el replay por variante no recalcula señales.
- S4: "al ir tomando lo bueno que ya tengo de acá" — se reutilizan, no se reimplementan:
  `evaluate_ttf_signal`, `compute_exit_levels`, `_simulate_exit`, `reserve_setup`,
  `OfflineParams`, `VARIANTS`, el hook de hard stop, `load_split`, `summarize_hypothesis`,
  `paired_difference` y los gates congelados de `docs/research/prereg-stop-cost.md`.
- S5: Offline puro: no descarga, no lee `.env` ni configuración de runtime, no escribe
  estado fuera de `reports/` (gitignored).
- S6: El Holdout sigue siendo decisión humana explícita de un solo uso; la capa nueva
  conserva los guards de `hypothesis_backtest.py`.
- S7: Los gates de decisión (Reglas 1-4 del preregistro) se aplican idénticos: gate de
  gross edge de A0, par A2-A1 informativo, elegibilidad con ≥100 trades + cota 99.17% > 0
  + mismo signo en ≥6/8 + mismo signo en Explore, universo de 8 obligatorio.
- S8: Ninguna variante que pase Validate queda promovida por este trabajo: la salida es
  elegibilidad, no promoción, y no se lee Holdout.

## Tasks

- T1: S1,S5 - route parent - commit: none — módulo `tools/research_pipeline.py` con esquema,
  caché parquet de señales y CLI. Sin tocar runtime.
- T2: S4,S7 - route parent - commit: none — precompute de la tabla de señales reutilizando el
  mismo camino del motor legado (resample, `evaluate_ttf_signal` con set vacío,
  `compute_exit_levels`, validación de entrada).
- T3: S4 - route parent - commit: none — replay por variante reutilizando `_simulate_exit`
  y el hook de hard stop, con el mismo orden de `reserve_setup` y `next_free_idx`.
- T4: S7 - route parent - commit: none — report y gates reutilizando `build_report`/`summarize`.
- T5: S2 - route parent + verify - commit: none — paridad por símbolo contra
  `stop_cost_backtest.backtest_symbol` en ventana acotada.
- T6: S2,S3 - route parent + verify - commit: none — paridad end-to-end contra el JSON
  oráculo de la corrida T6 y medición de rendimiento.
- T7: S5,S6 - route parent - commit: none — guards de Holdout y documentación de uso.
- T8: S3 - route worker - commit: none — capacidad `--dump-trades` para escribir las
  operaciones por trade (incluidos `mfe_r`, `mae_r`, `risk_pct`, `bars_held`) a un parquet en
  `reports/research_cache/`. Necesaria para el estudio de horizonte
  (`docs/research/prereg-horizon.md`): sin salida por trade no se puede medir MFE en % del
  precio. No cambia ninguna decisión de simulación ni el reporte agregado.
- T9: S3 - route worker - commit: none — estudio de salida contrafactual
  (`docs/research/prereg-exit-policy.md`): capturar el conjunto de entradas aceptadas de A0 y
  simular sobre él, de forma independiente, las nueve políticas registradas. Requiere un modo
  de captura de entradas en el replay (aditivo, sin alterar la paridad) y un comando nuevo que
  emita el reporte por política. No modifica el comportamiento de A0/A1/A2 ni el reporte actual.

## Log

- L1: "Quiero saber exactamente cuáles son los puntos. donde estaba fallando. Si podemos mejorarlos o reorganizarlos. o si hay alguna posibilidad De empezar todo desde cero y solamente ir tomando The key Lo que no. Es útil. ¿Cuál de esas formas sería la mejor? Porque quizás hacer esa validación que se hizo de ocho símbolos Pues eh, tarde mucho tiempo. Y entonces Creo que sería mejor hacer algo nuevo para no cometer los mismos errores que cometimos aquí. ¿Me entiendes la idea de lo que... quiero hacer Entonces cuál sería la mejor solución para esto, la mejor forma. continuar o empieza desde cero No importaría que me tome quizás un poco más de tiempo. Al empezar desde cero entre comillas porque... al ir tomando lo bueno que ya tengo de acá estaría Yeah. No introduciendo los mismos errores, sino... estructurando mucho mejor las cosas. que cuando inicialmente inicié este proyecto."
- L2: Diagnóstico entregado. Causa raíz: sin caché de indicadores; `stop_cost_backtest.py:93-130`
  re-invoca el motor TTF completo por variante; `--split validate` re-ejecuta Explore
  (`:299`) → 8 símbolos × 2 splits × 3 variantes = 48 barridos 1m por experimento.
  Hallazgo arquitectónico: ningún archivo de `core/` importa un backtest (0 hits), así que la
  capa de investigación es una hoja de un solo sentido y se puede reescribir sin tocar runtime.
- L3: Usuario eligió "Reescribir solo la capa de investigación (recomendado)": congelar runtime,
  reescribir el pipeline con precompute + tabla de eventos, validar por paridad contra el JSON
  de la corrida T6 en curso. Autoriza editar código y verificar local; **no** autoriza commit,
  rama, push ni PR (regla del proyecto en `AGENTS.md`).
- L4: Separación verificada como exacta: `evaluate_ttf_signal` documenta "No input/state
  mutation or I/O" (`core/strategy/triple_tf/pipeline.py:66`) y `consumed_setups` tiene un
  único efecto, suprimir `d.side` cuando el `setup_key` ya se consumió (`:145-146`). Por eso
  precomputar con set vacío y replicar la supresión en el replay es equivalente, no aproximado.
- L5: Oráculo en curso: T6 `--split validate --workers 3` detached, PID 953797, escribe
  `reports/stop_cost/validate.json`. Ese JSON es la referencia de paridad end-to-end (T6).
- L9: T6 entregado: la corrida legada murio dos veces por suspension del sistema (deadlock de
  multiprocessing), asi que el experimento completo se corrio con este pipeline: 16 symbol-splits
  en 2 h 23 m, universo 8/8, paridad trade-a-trade demostrada. Veredicto TTF REJECTED. Detalle en
  `pbot/ttf-edge-verdict` y en el prereg.
- L10: Se agrega T8 (`--dump-trades`) porque el siguiente experimento registrado
  (`docs/research/prereg-horizon.md`) mide MFE en % del precio y necesita salida por trade, no
  solo agregados.
- L11: T9 entregado y ejecutado. `--exit-study` con captura de entradas (aditiva: `replay_variant`
  gana `collect_entries`, la paridad legada sigue intacta y el test original de 200 s pasa). Ancla
  P0↔A0 con 17 campos, `max_abs_delta = 0.0` en 3050/3050 operaciones. **R-SEL: ninguna de las
  nueve politicas califica** (mejor R2 con net -0.4755 R); R-CONF no se ejecuto porque no habia
  nada que confirmar. **R-NULL se cumple**: la salida no es la palanca y la linea TTF se cierra.
  Dato estructural: `cost R` es 0.5387 en las nueve politicas (varianza nula) porque depende solo
  de la distancia de stop fijada al entrar; la salida solo puede mover `gross R`, y el mejor
  `gross R` alcanzable es +0.0632, 8.5x por debajo del coste. Detalle en
  `docs/research/prereg-exit-policy.md`.
