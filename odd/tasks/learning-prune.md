# learning-prune: podar lo muerto y congelar el resto

Tras el veredicto de T6 (`pbot/ttf-edge-verdict`) no hay ningún candidato con edge, así que el
aprendizaje no tiene nada que seleccionar. Se borra lo que no tiene llamadores, se congela lo
que optimiza una estrategia sin edge y se protege el activo de datos.

## Specs

- S1: "Podar lo muerto y congelar el resto (recomendado)" — borrar `rag_cache`/`get_rag_inference`
  y `optimal_threshold` (cero llamadores y cero lectores); congelar similitud y genética hasta
  que exista un candidato con edge; proteger el registro de datos.
- S2: `tools/rag_cache.py` y toda su construcción y actualización se eliminan, junto con el
  wrapper de `tools/learning.py:2785` y los tests que solo lo cubren. Evidencia de muerte:
  `get_rag_inference` (`tools/rag_cache.py:106`) tiene cero llamadores fuera de tests.
- S3: `optimal_threshold` deja de calcularse y escribirse (`tools/learning.py:1321-1331`). **No**
  se altera el esquema persistido ni se migra ninguna base existente: reescribir datos guardados
  es riesgo alto y no hace falta para dejar de computar un valor que nadie lee.
- S4: Congelado explícito: no se toca el comportamiento de `find_similar_contexts`, ni la
  evolución genética, ni la separación PAPER/SHADOW/REAL, ni ninguna decisión de trading.
- S5: Se preserva intacto el registro de outcomes netos, `trade_context_snapshots`, la
  reputación de agentes y el etiquetado de cierre incluido `RECOVERY_GAP`.
- S6: La suite completa debe quedar verde; cualquier diferencia de comportamiento observable en
  trading es un defecto, no un efecto aceptable.

## Tasks

- T1: S1,S2 - route worker - commit: none — eliminar `tools/rag_cache.py` y sus tres puntos de
  uso en `tools/learning.py` (init, actualización en cierre, wrapper), más `tests/test_rag_cache.py`.
- T2: S1,S3 - route worker - commit: none — dejar de computar y escribir `optimal_threshold`
  sin tocar el esquema ni migrar bases.
- T3: S4,S6 - route worker - commit: none — verificar que no cambió ningún comportamiento de
  trading: suite completa verde y tests de cierre/aprendizaje intactos.

## Log

- L1: Humano eligió "Podar lo muerto y congelar el resto (recomendado)" y "Medir qué horizonte
  cruza el rozamiento (recomendado)".
- L2: Fundamento del congelamiento: `docs/research/prereg-stop-cost.md` — TTF net −0,5323 R,
  captura bruta 0,0099% del precio contra 0,20% de rozamiento. El aprendizaje selecciona entre
  candidatos; no crea expectativa. Sin candidato, no hay nada que aprender.
- L3: Se preserva el etiquetado `RECOVERY_GAP`/`is_dirty` porque es el requisito para que el
  aprendizaje no ingiera artefactos de apagado cuando exista un candidato.
- L4: Efecto colateral detectado por la suite completa, no por los tests enfocados: borrar
  `core/rag_cache.py` dejo una entrada `D` (borrada, sin stage) en el indice Git, y
  `scripts/run_offline_isolated.py:source_mounts` construye su allowlist con
  `git ls-files --cached` y monta cada entrada. Al intentar montar el archivo ausente, el runner
  moria con `offline runner: [Errno 2] No such file or directory:
  '/home/miguel/Pbot-V5-StudioAI/core/rag_cache.py'` y tumbaba 4 tests de
  `tests/test_offline_isolated_runner.py`. Es un defecto de robustez del runner, no del prune: un
  borrado sin stage es un estado normal del working tree antes de commitear. Se corrigio el runner
  salteando entradas del indice que no existen en el worktree, y se agrego
  `SourceMountsTests.test_tracked_file_missing_from_the_worktree_is_skipped` para fijarlo. No se
  toco el indice ni se stageo nada. El runner es T4 de `real-stop-risk-hardening`, que sigue
  bloqueado por su propio conflicto de QA; este arreglo solo restaura la robustez del harness.
