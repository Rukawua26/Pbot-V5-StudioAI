# Known Bugs — Prevención de Regresiones
> Antes de modificar cualquier archivo listado aquí, verificar reglas preventivas.
> Máximo 10 entradas. Lo antiguo (>30 días) se archiva en `known-bugs-archive.md`.

| :--- | :--- | :--- | :--- | :--- |
| 2026-11-03 | Timeout de fill parcial nunca cancelaba y wallet sync terminaba en HALT | `partial_fill_started_at` aware (`utc_now_iso`) restado de `datetime.now()` naive: `TypeError` | `core/bot_wallet_sync.py` | Comparar siempre en UTC aware; timestamps naive legacy se interpretan como hora local. |
| 2026-11-03 | Reparacion de SL dejaba la posicion REAL sin proteccion si fallaba el reemplazo | `_ensure_hard_sl_attached` cancelaba el SL insuficiente antes de colocar el nuevo | `core/bot_wallet_sync.py` | Colocar y validar el nuevo SL (clientOrderId nuevo) antes de cancelar el viejo; si falla, el viejo sigue en el libro. |
| 2026-11-03 | Cantidad local desactualizada si la posicion cambiaba sin mover el precio medio | `sync_wallet` solo sincronizaba `amount` cuando cambiaba `entry` | `core/bot_wallet_sync.py` | El exchange manda: sincronizar `amount`/`size_usd` siempre que difieran. |
| 2026-12-06 | Test de regresion de seguridad en verde sin entrar nunca al guard que decia cubrir | El test mockeaba el exchange ccxt crudo (`exchange.fetch_balance`) en vez de `bot.execution.fetch_balance`, que es el callable que valida el guard de credenciales PAPER; sin API keys configuradas el guard ni se ejecutaba y los asserts eran tautologias | `tests/test_bot_security_runtime.py` | Mockear el callable real que ejecuta el guard (`bot.execution.*`), no el exchange ccxt, y afirmar con `assert_called` que se entro al guard. Corregido en la misma unidad (M4). |
