# Pre-registración: horizonte contra rozamiento (offline)

Estado: REGISTRADA antes de observar ningún resultado. Reglas congeladas; cambiarlas
exige una nueva registración. Los resultados se anexan abajo, nunca se editan en las reglas.

## Motivación (medida, no supuesta)

Veredicto de `prereg-stop-cost.md` (2026-12-06): TTF net −0,5323 R, gross +0,0268 R, mediana
de distancia de stop 0,368% del precio. De ahí:

- captura bruta = 0,0268 × 0,368% = **0,0099% del precio por trade**
- rozamiento = 0,05% fee + 0,05% slippage por lado, ambos lados = **0,20% del precio por trade**
- ratio 20 : 1

Como `net_R = (captura − rozamiento) / distancia_stop` y el numerador es **negativo**, ninguna
distancia de stop puede dar `net_R > 0`. Tampoco el fee maker: 0,14% de rozamiento contra
0,01% de captura sigue siendo 14 : 1.

Pregunta registrada: **¿existe un horizonte de retención en el que esta familia de señales
capture ≥ 0,40% del precio por trade, es decir el doble del rozamiento?**

## Datos, splits y costos

Idénticos a `prereg-stop-cost.md`: 8 símbolos, datos 1m, Explore 2025-05..2026-02, Validate
2026-03..2026-06, fee 0,05% por lado, slippage 0,05% por lado, SL primero cuando SL y TP se
tocan en la misma vela. Sin cambios de señales ni de parámetros.

## Qué se mide

Sobre las operaciones ya aceptadas, en Explore (diagnóstico):

1. **MFE por trade** (excursión máxima favorable) en R y convertida a **% del precio** usando el
   `risk_pct` de esa misma operación. Distribución: min, p25, mediana, p75, max. También la
   distribución de MFE de las operaciones ganadoras.
2. **MFE en % del precio agrupada por `bars_held`**, para ver si la excursión crece con el tiempo
   de retención.
3. **MAE por trade** (excursión máxima adversa) en % del precio, misma forma.

## Reglas de decisión (congeladas)

- **R1**: si la **mediana de MFE en % del precio** de todas las operaciones es < 0,20% (el
  rozamiento), ninguna política de salida puede superar el rozamiento en esta familia de señales,
  sea cual sea el horizonte. Conclusión: la familia TTF no tiene excursión explotable; se deja de
  buscar horizontes.
- **R2**: si la mediana de MFE está entre 0,20% y 0,40%, la familia tiene excursión dentro de la
  banda de rozamiento; solo un horizonte en el que alguna variante capture ≥ 0,40% con ≥ 100
  operaciones y cota inferior bootstrap de (captura − 0,20%) > 0 en Validate habilita seguir.
- **R3**: si la mediana de MFE ≥ 0,40%, queda autorizado un estudio de horizonte (timeframe de
  disparo 5m / 15m / 1H) como preregistro **separado**. Este preregistro no promueve nada por sí
  mismo.
- **R4**: universo de 8 símbolos obligatorio. Explore solo es diagnóstico. **Holdout no se lee.**

## Nota epistemológica (por qué esto es decisivo)

El MFE es la excursión máxima que ocurrió: es una **cota superior** de lo que cualquier salida
podría capturar, un oráculo que conoce el mejor momento de salida. Si incluso ese oráculo no
cruza el rozamiento, ninguna estrategia de salida ni de horizonte puede hacerlo. Eso convierte
una pregunta abierta en un veredicto cerrado con una sola corrida de Explore.

## Resultados

Pendiente. Sin datos observados al momento de registrar.

## Resultados (2026-12-06): Explore completo, 8 símbolos

Corrida: `python -m tools.research_pipeline --split explore --dump-trades --workers 2`, con la
caché de señales caliente del run de T6 (menos de un minuto; solo replays). 3050 operaciones en
A0, 3091 en A1, 3055 en A2. Conversión usada: `MFE % del precio = mfe_r × risk_pct`.

A0, Explore (n = 3050):

| métrica | min | p25 | mediana | p75 | max | media |
|---|---|---|---|---|---|---|
| MFE % del precio | 0,0000 | 0,0592 | **0,3106** | 0,6592 | 5,9941 | 0,4220 |
| MFE % (solo ganadoras) | 0,2868 | 0,6210 | 0,7923 | 1,0334 | 5,9941 | 0,8874 |
| MAE % del precio | 0,0500 | 0,2026 | **0,3367** | 0,4805 | 2,2588 | 0,3675 |
| oráculo net R (salir en el MFE) | −0,8321 | −0,3380 | **+0,2959** | 1,1416 | 4,4722 | +0,4587 |

Operaciones con MFE ≥ 0,20% (rozamiento): 58,9%. Con MFE ≥ 0,40%: 43,0%.

MFE mediana por tramo de `bars_held` (A0): 1‑5 velas 0,0000% (oráculo −0,559 R); 6‑15 0,0594%
(−0,326); 16‑30 0,1914% (−0,021); **31‑60 0,4197% (+0,576)**; 61‑120 0,5038% (+0,737); 121‑240
0,4860% (+0,638); 241‑480 0,5237% (+0,706); +480 0,3911% (+0,540).

### Aplicación de las reglas congeladas

- **R1: NO dispara.** La mediana de MFE (0,3106%) está por encima del rozamiento (0,20%).
- **R2: SÍ aplica.** La mediana cae en la banda 0,20%–0,40%. La regla exige, para habilitar
  seguir, un horizonte en el que alguna variante **capture ≥ 0,40% con ≥ 100 operaciones** y cota
  inferior bootstrap de (captura − 0,20%) > 0 en Validate. La captura realizada hoy es
  **0,0139% del precio** (media `gross_r` 0,036 × mediana `risk_pct` 0,368%): ningún variante se
  acerca. **Ningún horizonte queda habilitado con esta evidencia.**
- **R3: NO dispara** (0,3106% < 0,40%), así que este preregistro no autoriza el estudio de
  timeframe de disparo.
- **R4: cumplida.** Universo 8/8. Explore es diagnóstico. **Holdout no se leyó.**

### Hallazgo que este preregistro no anticipó

La excursión favorable media es **0,422% del precio** y la captura realizada media es **0,0139%**:
la política de salida devuelve **~97% de la excursión que ve**. Y la mediana de MAE (0,3367%)
**supera** la mediana de MFE (0,3106%): en el caso típico el precio se mueve más en contra que a
favor. Las dos lecturas son compatibles con el mismo dato: hay movimiento a favor, pero **no
persiste**, y el motor de salidas lo entrega.

**Trampa metodológica identificada, que este registro no resuelve.** La tabla por `bars_held` está
condicionada a la supervivencia: una operación que llegó a 31 velas es una que no tocó el stop, así
que su MFE mayor no prueba que "aguantar más captura más". Para testear eso hace falta un
preregistro nuevo que, **sobre el mismo conjunto de entradas aceptadas**, simule salidas
contrafactuales (tiempo fijo a N velas, objetivos más lejanos) sin condicionar por supervivencia.

### Conclusión de este preregistro

TTF sigue **rechazado**: no hay variante que capture lo que la regla exige. Pero el motivo cambió
de "no hay excursión" a "la excursión existe, es del tamaño del rozamiento, y la salida la
devuelve". Ese es un objetivo de investigación distinto y más prometedor que cambiar de familia de
señales, y **no está autorizado por este documento**.
