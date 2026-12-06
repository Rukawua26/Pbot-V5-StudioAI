# Pre-registración: política de salida contrafactual (offline)

Estado: REGISTRADA antes de observar ningún resultado. Reglas congeladas; cambiarlas exige una
nueva registración. Los resultados se anexan abajo, nunca se editan en las reglas.

## Motivación (medida, no supuesta)

`prereg-horizon.md` mostró que TTF **sí ve excursión favorable** y que la pierde: MFE mediana
0,3106% del precio contra una captura realizada de 0,0139%, y un oráculo (salir exactamente en el
MFE) con mediana **+0,296 R**. Pero el oráculo no es alcanzable, y la mediana de MAE (0,3367%)
supera la de MFE (0,3106%), así que tampoco está probado que "mejorar la salida" alcance.

Pregunta registrada, aislada del ruido: **con el conjunto de entradas ya aceptado y fijo, ¿alguna
política de salida alcanzable deja la expectativa neta por encima de cero?**

## Diseño que evita el sesgo de supervivencia

El error que este registro prohíbe repetir: mirar el resultado agrupado por `bars_held`, donde una
operación que llegó a N velas es una que no tocó el stop; eso selecciona por resultado.

Procedimiento:

1. Se corre la variante **A0** exactamente como está registrada y se captura su **conjunto de
   entradas aceptadas** (símbolo, `entry_idx`, lado, precio de entrada con slippage, `sl`, `tp`,
   tiempo de señal, tiempo de entrada). El conjunto de entradas es el de A0 y **queda fijo**: cada
   política se evalúa sobre esas mismas entradas, en el mismo orden.
2. Cada entrada se simula **de forma independiente** bajo cada política. No hay ocupación
   (`next_free_idx`), ni reserva de setups, ni reentradas: una entrada no altera a otra. Así el
   resultado de una política no está condicionado por la supervivencia bajo otra.
3. El stop estructural de A0 sigue **activo en todas las políticas** (SL primero cuando SL y TP se
   tocan en la misma vela). Ninguna política puede desactivar el stop.
4. El rozamiento se carga en **ambos lados** con el modelo registrado: fee 0,05% por lado,
   slippage 0,05% por lado.

## Políticas (exactamente nueve, sin grilla adicional)

- **P0 baseline**: la salida de A0 sin cambios (SL estructural + TP estructural + trailing + límite
  de tiempo). Es el ancla de paridad: P0 debe reproducir A0 operation por operación.
- **T15, T30, T60, T120, T240**: salida por tiempo fijo a N velas de 1 m; TP desactivado, trailing
  desactivado, SL activo.
- **R1, R2, R3**: TP a 1,0 / 2,0 / 3,0 veces el riesgo inicial; trailing desactivado, sin salida
  por tiempo, SL activo.

## Reglas de decisión

- **R‑SEL (selección, Explore)**: una política califica si tiene **≥ 100 operaciones**, `net_R`
  medio **> 0** y cota inferior bootstrap **99,17%** > 0. Como se evalúan ocho políticas candidatas,
  **solo la mejor por `net_R` puede avanzar**; la selección en Explore es exploratoria y no se
  repite.
- **R‑CONF (confirmación, Validate, un solo intento)**: la política seleccionada se evalúa **una
  vez** sobre el split de Validate, con su propio conjunto de entradas A0 de ese split. Requiere
  ≥ 100 operaciones, `net_R` > 0 y cota inferior 99,17% > 0. Si falla, queda **rechazada** y no se
  prueba otra política en Validate.
- **R‑NULL**: si ninguna política califica en R‑SEL, se concluye que **la salida no es la palanca**
  y la línea TTF se cierra definitivamente. No se abre otra familia de señales a partir de esto.
- **R‑PARITY**: P0 debe reproducir A0 operación por operación (campos de precio, motivo y R) con
  tolerancia 1e-9. Si P0 no reproduce, el estudio no es válido y no se aplica ninguna regla.
- **R‑UNIV**: universo de 8 símbolos obligatorio. **Holdout no se lee.**

## Qué se reporta

Por política: operaciones, winrate, gross R, cost R, net R, profit factor, cota inferior 99,17%,
captura media en % del precio, y la distribución de `bars_held`. Más el ancla de paridad P0 vs A0.

## Resultados

Pendiente. Sin datos observados al momento de registrar.

## Resultados (2026-12-06): Explore completo, 8 símbolos, nueve políticas

Corrida: `python -m tools.research_pipeline --split explore --workers 2 --exit-study --json`,
1 m 13 s con la caché de señales caliente. 3050 entradas aceptadas de A0, idénticas para las nueve
políticas.

**R‑PARITY: CUMPLIDA.** `P0` reproduce A0 en 3050/3050 operaciones, con 17 campos comparados,
tolerancia 1e-9 y `max_abs_delta = 0.0`. El estudio es válido.

| política | n | WR% | gross R | cost R | net R | PF | cota 99,17% | captura % |
|---|---|---|---|---|---|---|---|---|
| P0 (A0) | 3050 | 31,93 | +0,0360 | 0,5387 | −0,5027 | 0,409 | −0,5560 | 0,0120 |
| T15 | 3050 | 19,93 | +0,0168 | 0,5387 | −0,5219 | 0,178 | −0,5555 | 0,0047 |
| T30 | 3050 | 23,67 | +0,0307 | 0,5387 | −0,5081 | 0,289 | −0,5528 | 0,0083 |
| T60 | 3050 | 25,51 | +0,0120 | 0,5387 | −0,5267 | 0,356 | −0,5825 | −0,0022 |
| T120 | 3050 | 24,69 | +0,0165 | 0,5387 | −0,5222 | 0,441 | −0,5927 | −0,0014 |
| T240 | 3050 | 21,25 | +0,0109 | 0,5388 | −0,5279 | 0,498 | −0,6160 | −0,0017 |
| R1 | 3050 | 44,75 | +0,0298 | 0,5387 | −0,5090 | 0,344 | −0,5526 | 0,0081 |
| **R2** | 3050 | 30,95 | **+0,0632** | 0,5387 | **−0,4755** | 0,510 | −0,5364 | **0,0231** |
| R3 | 3050 | 22,79 | +0,0462 | 0,5387 | −0,4926 | 0,546 | −0,5667 | 0,0126 |

### Aplicación de las reglas

- **R‑SEL: NINGUNA política califica.** Ninguna alcanza `net_R > 0`; la mejor (R2) queda en
  −0,4755 R y todas las cotas inferiores 99,17% son negativas.
- **R‑CONF: no aplica.** Sin política seleccionada, no hay nada que confirmar en Validate y no se
  ejecutó. Un solo intento no gastado.
- **R‑NULL: SE CUMPLE.** Se concluye que **la salida no es la palanca** y la línea TTF se cierra
  definitivamente. No se abre otra familia de señales a partir de este resultado.

### El dato estructural que cierra la pregunta

`cost R` es **0,5387 en las nueve políticas**, con variación nula (0,5387 → 0,5388). Es una
consecuencia aritmética: el coste por operación depende solo de la distancia de stop fijada al
entrar, no de cómo se sale. Por lo tanto **la política de salida solo puede mover el `gross R`**, y
el mejor `gross R` alcanzado por una política alcanzable es **+0,0632** (R2, objetivo a 2 R), que
está **8,5 veces por debajo** del coste.

Para empatar haría falta un `gross R` ≈ 0,54, o sea capturar ~0,20% del precio por operación. La
mejor captura alcanzable medida es **0,0231%**: un factor de ~9.

Y esto cierra la aparente contradicción con `prereg-horizon.md`: la excursión favorable media era
0,422% del precio, pero el oráculo que la cobraba no es alcanzable. La mejor política **real** de
nueve captura 0,0231%, es decir ~5% de esa excursión media. El movimiento existía y no era cobrable.

### Conclusión

TTF queda cerrado como línea de investigación. La salida no es la palanca, el stop no es la palanca
(`prereg-stop-cost.md`: A1/A2 nunca se activaron) y el horizonte no está habilitado
(`prereg-horizon.md`: R2 exige ≥0,40% de captura y la real es 0,0139%). El rozamiento de ~0,20% del
precio contra capturas alcanzables de ~0,02% es la restricción dominante de todo el enfoque de 1
minuto con fees taker.
