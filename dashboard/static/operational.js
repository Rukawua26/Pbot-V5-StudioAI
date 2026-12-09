        /* ===== VISTA OPERATIVA (S2-S7) ===== */
        // El snapshot se escribe cada 2 s: por encima de este umbral la edad se
        // marca como dato rancio en vez de presentarla como estado vivo (S7).
        var OP_STALE_STATE_S = 15;

        // Cuatro estados de proteccion (S3). Solo EXCHANGE sobrevive al apagado;
        // PROCESS es una simulacion esperada y UNVERIFIED es un incidente.
        var OP_PROTECTION = {
            EXCHANGE: { label: 'EXCHANGE', shape: '■', cls: 'op-exchange', hint: 'stop en el exchange: sobrevive a que la PC se apague' },
            PROCESS: { label: 'PROCESS', shape: '◇', cls: 'op-process', hint: 'simulacion: el stop solo vive en este proceso' },
            UNVERIFIED: { label: 'UNVERIFIED', shape: '▲', cls: 'op-unverified', hint: 'INCIDENTE: posicion real con stop local sin orden confirmada en el exchange' },
            NONE: { label: 'NONE', shape: '✕', cls: 'op-none', hint: 'sin stop usable' }
        };

        function opNumber(value) {
            if (value === null || value === undefined || value === '') return null;
            var n = Number(value);
            return isFinite(n) ? n : null;
        }

        function opDuration(seconds) {
            var total = opNumber(seconds);
            if (total === null || total < 0) return null;
            total = Math.round(total);
            var h = Math.floor(total / 3600);
            var min = Math.floor((total % 3600) / 60);
            if (h > 0) return h + 'h ' + min + 'm';
            if (min > 0) return min + 'm';
            return (total % 60) + 's';
        }

        function opMoney(value) {
            var n = opNumber(value);
            if (n === null) return null;
            return (n >= 0 ? '+$' : '-$') + Math.abs(n).toFixed(2);
        }

        function opProtection(trade) {
            var raw = String((trade && trade.sl_protected_by) || '').toUpperCase();
            return OP_PROTECTION[raw] || null;
        }

        function opMode(sessionMode, trade) {
            if (trade && trade.is_shadow) return 'SHADOW';
            return sessionMode || '—';
        }

        function opStopDistancePct(trade) {
            var entry = opNumber(trade && trade.entry_price);
            var sl = opNumber(trade && trade.sl);
            if (entry === null || sl === null || entry <= 0 || sl <= 0) return null;
            return Math.abs(entry - sl) / entry * 100;
        }

        /* ---- S6: riesgo por posicion ---------------------------------------
           `risk_usd` no vive en el trade: se calcula al entrar y se descarta. El
           riesgo se DERIVA de lo que el snapshot si expone: distancia al stop en
           precio (`entry_price` - `sl`) por la cantidad base (`amount`). Si falta
           cualquiera de los tres, o no es un positivo finito, no hay numero: un
           cero inventado se leeria como "esta posicion no arriesga nada". */
        function opRiskUsd(trade) {
            var entry = opNumber(trade && trade.entry_price);
            var sl = opNumber(trade && trade.sl);
            var amount = opNumber(trade && trade.amount);
            if (entry === null || sl === null || amount === null) return null;
            if (entry <= 0 || sl <= 0 || amount <= 0) return null;
            var risk = Math.abs(entry - sl) * amount;
            return isFinite(risk) && risk > 0 ? risk : null;
        }

        // Porcentaje del balance que consume ese riesgo. Sin `balance` no hay
        // porcentaje: se muestra el USD igual y el % como SIN DATO, nunca un
        // porcentaje de un capital que no tenemos.
        function opRiskPctOfBalance(trade, balance) {
            var risk = opRiskUsd(trade);
            var total = opNumber(balance);
            if (risk === null || total === null || total <= 0) return null;
            return (risk / total) * 100;
        }

        // Linea compacta de riesgo, en el mismo lenguaje que la de pnl/stop: cada
        // valor que no se puede derivar se dice SIN DATO, sin relleno.
        function opRiskLine(trade, balance) {
            var usd = opRiskUsd(trade);
            var pct = opRiskPctOfBalance(trade, balance);
            var usdText = usd === null ? 'riesgo SIN DATO' : 'riesgo $' + usd.toFixed(2);
            var pctText = pct === null ? '% del balance SIN DATO' : pct.toFixed(2) + '% del balance';
            return {
                usd: usd,
                pct: pct,
                text: usdText + ' · ' + pctText,
                cls: usd === null ? 'text-muted' : 'text-theme'
            };
        }

        // S4: `duration_s` es reloj de pared; el tiempo observado es ese total
        // menos lo que el bot no miro (`clock_offset_minutes`). Nunca se pinta
        // reloj de pared como si fuera observacion.
        function opObservedSplit(trade) {
            var wall = opNumber(trade && trade.duration_s);
            if (wall === null || wall <= 0) return null;
            var offsetMinutes = opNumber(trade && trade.clock_offset_minutes);
            var gapMinutes = opNumber(trade && trade.recovery_gap_minutes);
            var unobservedMinutes = offsetMinutes === null ? (gapMinutes === null ? 0 : gapMinutes) : offsetMinutes;
            var unobserved = Math.min(wall, Math.max(0, unobservedMinutes * 60));
            return { wall: wall, observed: wall - unobserved, unobserved: unobserved };
        }

        /* ---- Linea de tiempo compartida (artboard 03) ----------------------
           Todas las posiciones se dibujan contra UNA sola ventana de 24 h. Sin
           base temporal comun cada fila vuelve a ser una barra proporcional
           aislada y desaparece la idea central: ver que dos posiciones vivieron
           el MISMO apagon no se puede leer si cada fila tiene su propio reloj. */
        var OP_WINDOW_MS = 24 * 3600 * 1000;
        var OP_TICK_FRACTIONS = [0, 0.25, 0.5, 0.75, 1];

        function opClock(ms) {
            var d = new Date(ms);
            return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
        }

        // El snapshot NO publica `open_time`: la hora de apertura solo se puede
        // inferir restando `duration_s` al instante del snapshot (`ts`), o al
        // reloj del navegador si `ts` falta. Es una inferencia, no una hora
        // declarada por el bot, y se infiere para cada fila igual.
        function opWindowNowMs(state) {
            var ts = opNumber(state && state.ts);
            if (ts === null || ts <= 0) return Date.now();
            return ts > 1e12 ? ts : ts * 1000;
        }

        // Hueco agregado: el intervalo sin observacion que comparten las
        // posiciones, derivado de `recovery_gap_minutes` (duracion) y anclado en
        // `recovery_gap_at` (ambos ya en el snapshot). Es UN intervalo global y
        // no uno por fila, para que se lea identico en todas las barras.
        function opAggregateGap(positions, startMs, endMs) {
            var earliest = null;
            var latest = null;
            var affected = 0;
            (positions || []).forEach(function(t) {
                var minutes = opNumber(t && t.recovery_gap_minutes);
                if (minutes === null || minutes <= 0) return;
                var anchorRaw = t && t.recovery_gap_at;
                var anchorMs = typeof anchorRaw === 'string' ? Date.parse(anchorRaw) : NaN;
                if (!isFinite(anchorMs)) anchorMs = endMs;
                var gapStart = anchorMs - minutes * 60000;
                earliest = earliest === null ? gapStart : Math.min(earliest, gapStart);
                latest = latest === null ? anchorMs : Math.max(latest, anchorMs);
                affected += 1;
            });
            if (earliest === null) return null;
            var clippedStart = Math.max(startMs, earliest);
            var clippedEnd = Math.min(endMs, latest);
            if (clippedEnd <= clippedStart) return null;
            return {
                startMs: clippedStart,
                endMs: clippedEnd,
                affected: affected,
                spanSeconds: (clippedEnd - clippedStart) / 1000,
                left: ((clippedStart - startMs) / OP_WINDOW_MS) * 100,
                width: ((clippedEnd - clippedStart) / OP_WINDOW_MS) * 100
            };
        }

        function opSharedWindow(state, positions) {
            var endMs = opWindowNowMs(state);
            var startMs = endMs - OP_WINDOW_MS;
            return {
                startMs: startMs,
                endMs: endMs,
                pct: function(ms) { return ((ms - startMs) / OP_WINDOW_MS) * 100; },
                ticks: OP_TICK_FRACTIONS.map(function(fraction) {
                    return { left: fraction * 100, label: opClock(startMs + fraction * OP_WINDOW_MS) };
                }),
                gap: opAggregateGap(positions, startMs, endMs)
            };
        }

        function opAxisHtml(win) {
            var ticks = win.ticks.map(function(tick) {
                return '<span class="op-tick" style="left:' + tick.left.toFixed(2) + '%">' + esc(tick.label) + '</span>';
            }).join('');
            // El texto visible es la alternativa legible para lector de pantalla:
            // las marcas y la banda rayada no son los unicos portadores del dato.
            var caption = 'Ventana compartida de 24 h: ' + opClock(win.startMs) + ' a ' + opClock(win.endMs);
            if (win.gap) {
                caption += ' · sin observacion de ' + opClock(win.gap.startMs) + ' a ' + opClock(win.gap.endMs) +
                    ' (' + (opDuration(win.gap.spanSeconds) || '0s') + ') en ' + win.gap.affected +
                    (win.gap.affected === 1 ? ' posicion' : ' posiciones');
            } else {
                caption += ' · sin huecos de observacion registrados';
            }
            return '<div class="op-axis">' +
                    '<span class="op-axis-lead">posicion</span>' +
                    '<div class="op-ticks" aria-hidden="true">' + ticks + '</div>' +
                    '<span class="op-axis-lead">proteccion</span>' +
                '</div>' +
                '<p class="op-axis-caption mono">' + esc(caption) + '</p>';
        }

        function opBandLaneHtml(win) {
            if (!win.gap) return '';
            // Una sola banda para todas las filas: mismo intervalo y mismo ancho
            // de ventana, no una copia por posicion.
            return '<div class="op-band-lane" aria-hidden="true">' +
                    '<div class="op-band" style="left:' + win.gap.left.toFixed(2) + '%;width:' + win.gap.width.toFixed(2) + '%"></div>' +
                '</div>';
        }

        // Barra de la posicion dentro de la ventana compartida: `left` sale de su
        // apertura inferida y `width` de su duracion. La parte que cae dentro del
        // hueco agregado se raya; el resto es observacion solida.
        function opTimelineBar(trade, win) {
            var split = opObservedSplit(trade);
            if (!split) return null;
            var openMs = win.endMs - split.wall * 1000;
            // Mas vieja que la ventana: se recorta al borde izquierdo y se marca.
            var clamped = openMs < win.startMs;
            var left = clamped ? 0 : win.pct(openMs);
            var right = 100;
            var parts = [];
            var inBandSeconds = 0;
            var gap = win.gap;
            if (gap) {
                var bandLeft = Math.max(left, gap.left);
                var bandRight = Math.min(right, gap.left + gap.width);
                if (bandRight > bandLeft) {
                    // La banda solo UBICA el hueco; el tamano lo declara el propio
                    // trade en `clock_offset_minutes`. Rayar mas de lo que el trade
                    // reporta como no observado seria afirmar un hueco que no consta.
                    var bandSeconds = ((bandRight - bandLeft) / 100) * (OP_WINDOW_MS / 1000);
                    var visibleSeconds = Math.min(bandSeconds, split.unobserved);
                    if (visibleSeconds > 0) {
                        var cutRight = bandRight;
                        var cutLeft = Math.max(left, cutRight - (visibleSeconds / (OP_WINDOW_MS / 1000)) * 100);
                        if (cutLeft > left) parts.push({ on: true, left: left, width: cutLeft - left });
                        parts.push({ on: false, left: cutLeft, width: cutRight - cutLeft });
                        if (right > cutRight) parts.push({ on: true, left: cutRight, width: right - cutRight });
                        inBandSeconds = Math.round(visibleSeconds);
                    }
                }
            }
            if (!parts.length) parts.push({ on: true, left: left, width: right - left });

            // `clock_offset_minutes` acumula todos los huecos de la posicion; lo
            // que no cabe en la banda se dice en texto en vez de inventarle sitio.
            var straySeconds = Math.max(0, Math.round(split.unobserved - inBandSeconds));
            var aria = 'Barra de ' + opClock(openMs) + ' a ' + opClock(win.endMs) +
                (clamped ? ' (abierta antes de la ventana de 24 h: recortada al borde izquierdo)' : '') +
                ': observado ' + (opDuration(split.observed) || '0s') + ' de ' + opDuration(split.wall) + ' de reloj' +
                (inBandSeconds > 0
                    ? '; sin observar ' + opDuration(inBandSeconds) + ' dentro del hueco comun'
                    : '; sin huecos de observacion dentro de la ventana');
            var caption = 'observado ' + (opDuration(split.observed) || '0s') + ' · reloj ' + opDuration(split.wall) +
                (inBandSeconds > 0 ? ' · hueco ' + opDuration(inBandSeconds) + ' en la ventana' : ' · sin hueco en la ventana') +
                (straySeconds > 60 ? ' · ' + opDuration(straySeconds) + ' de hueco sin ubicar' : '');
            return { parts: parts, clamped: clamped, aria: aria, caption: caption };
        }

        function opBarHtml(trade, win) {
            var bar = opTimelineBar(trade, win);
            if (!bar) return '<div class="text-[10px] text-muted mono">sin tiempo de posicion registrado</div>';
            var segments = bar.parts.map(function(part) {
                return '<span class="op-seg ' + (part.on ? 'op-seg-on' : 'op-seg-off') + '" style="left:' +
                    part.left.toFixed(2) + '%;width:' + Math.max(part.width, 0).toFixed(2) + '%"></span>';
            }).join('');
            var meta = '<div class="op-track-meta">' +
                '<span class="text-[9.5px] text-muted mono">' + esc(bar.caption) + '</span>' +
                (bar.clamped ? '<span class="op-clamp">◀ antes de la ventana</span>' : '') +
            '</div>';
            // La leyenda ocupa su propia linea y la barra empieza debajo: asi el
            // texto nunca se solapa con el inicio de la barra.
            return '<div class="op-bar-cell">' + meta +
                '<div class="op-track" role="img" aria-label="' + esc(bar.aria) + '">' + segments + '</div>' +
            '</div>';
        }

        function opPositionHtml(trade, sessionMode, win, balance) {
            var protection = opProtection(trade);
            var pill = protection
                ? '<span class="op-pill ' + protection.cls + '"><span aria-hidden="true">' + protection.shape + '</span>' + protection.label + '</span>'
                : '<span class="op-pill op-pill-unknown"><span aria-hidden="true">?</span>SIN DATO</span>';
            var hint = protection ? protection.hint : 'el snapshot no informa donde vive el stop';
            var split = opObservedSplit(trade);
            var bar = split
                ? opBarHtml(trade, win)
                : '<div class="text-[10px] text-muted mono">sin tiempo de posicion registrado</div>';
            var pnl = opNumber(trade.pnl_usd);
            var pnlText = pnl === null ? 'pnl: sin dato' : 'pnl ' + opMoney(pnl);
            var pnlCls = pnl === null ? 'text-muted' : (pnl >= 0 ? 'text-emerald-400' : 'text-rose-400');
            var dist = opStopDistancePct(trade);
            var stopText = dist === null ? 'stop: sin dato' : 'stop a ' + dist.toFixed(2) + '% de la entrada';
            var risk = opRiskLine(trade, balance);
            return '<div class="op-row">' +
                '<div>' +
                    '<div class="font-bold mono text-xs">' + esc(trade.symbol || '—') + ' <span class="text-muted">' + esc(trade.side || '') + '</span></div>' +
                    '<div class="text-[10px] text-muted mono">' + esc(opMode(sessionMode, trade)) + ' · abierta ' + esc(opDuration(trade.duration_s) || 'sin dato') + '</div>' +
                '</div>' +
                '<div>' + bar + '</div>' +
                '<div class="flex flex-col gap-1 items-start">' +
                    pill +
                    '<span class="text-[10px] text-muted">' + esc(hint) + '</span>' +
                    '<span class="text-[10px] mono ' + pnlCls + '">' + esc(pnlText) + ' · ' + esc(stopText) + '</span>' +
                    '<span class="text-[10px] mono ' + risk.cls + '">' + esc(risk.text) + '</span>' +
                '</div>' +
            '</div>';
        }

        function renderOperationalVerdict(state, positions) {
            var el = document.getElementById('operational-verdict');
            if (!el) return;
            if (!state) {
                el.className = 'op-verdict op-verdict-unknown';
                el.innerHTML = '<p class="text-xs font-bold text-theme">Sin snapshot del bot todavia</p>' +
                    '<p class="text-[10px] text-muted mono mt-1">Sin datos no se afirma exposicion ni proteccion: no se asume cero.</p>';
                return;
            }
            var age = opNumber(state.state_age_s);
            var ageText = age === null ? 'sin edad' : 'hace ' + age.toFixed(0) + ' s';
            if (age !== null && age > OP_STALE_STATE_S) ageText += ' (dato rancio)';
            var sessionMode = String(state.mode || '').toUpperCase();
            var countsTail = positions.length + ' abiertas en el snapshot · estado ' + ageText;
            if (sessionMode !== 'REAL' && sessionMode !== 'PAPER') {
                el.className = 'op-verdict op-verdict-unknown';
                el.innerHTML = '<p class="text-xs font-bold text-theme">Modo sin dato: no se puede afirmar si hay exposicion real</p>' +
                    '<div class="flex flex-wrap gap-3 mt-1 text-[10px] mono text-muted"><span>' + esc('modo sin dato · ' + countsTail) + '</span></div>';
                return;
            }
            // En PAPER no existe posicion real: el stop solo puede ser PROCESS.
            var real = sessionMode === 'REAL' ? positions.filter(function(t) { return !t.is_shadow; }) : [];
            var unprotected = real.filter(function(t) { return String(t.sl_protected_by || '').toUpperCase() !== 'EXCHANGE'; });
            var lede;
            var note;
            var cls = 'op-verdict-ok';
            var names = '';
            if (sessionMode !== 'REAL') {
                lede = 'Modo ' + sessionMode + ': no hay exposicion real; los stops de la simulacion viven en el proceso';
                note = 'nada real que proteger con la PC apagada';
            } else if (!real.length) {
                lede = 'Sin posiciones reales abiertas: no hay exposicion real ahora mismo';
                note = 'nada real que proteger con la PC apagada';
            } else if (!unprotected.length) {
                lede = (real.length === 1 ? 'La unica posicion real tiene' : 'Las ' + real.length + ' posiciones reales tienen') + ' stop en el exchange';
                note = 'sobreviven a que la PC se apague';
            } else {
                lede = unprotected.length + ' de ' + real.length + (real.length === 1 ? ' posicion real' : ' posiciones reales') + ' sin stop confirmado en el exchange';
                note = 'si la PC se apaga, esas posiciones quedan sin stop';
                var hasNoStop = false;
                names = '<div class="flex flex-wrap gap-1.5 mt-1">' + unprotected.map(function(t) {
                    var p = opProtection(t);
                    if (!p || p.label === 'NONE') hasNoStop = true;
                    return '<span class="op-pill ' + (p ? p.cls : 'op-pill-unknown') + '"><span aria-hidden="true">' + (p ? p.shape : '?') + '</span>' + esc(t.symbol || '—') + ' · ' + (p ? p.label : 'SIN DATO') + '</span>';
                }).join('') + '</div>';
                cls = hasNoStop ? 'op-verdict-none' : 'op-verdict-incident';
            }
            var counts = real.length + (real.length === 1 ? ' real · ' : ' reales · ') + unprotected.length + ' sin proteccion de exchange · ' + countsTail;
            el.className = 'op-verdict ' + cls;
            el.innerHTML = '<p class="text-xs font-bold text-theme">' + esc(lede) + '</p>' + names +
                '<div class="flex flex-wrap gap-3 mt-1 text-[10px] mono text-muted"><span>' + esc(counts) + '</span><span>' + esc(note) + '</span></div>';
        }

        function renderOperationalView(state) {
            var positionsEl = document.getElementById('operational-positions');
            var modeEl = document.getElementById('operational-mode');
            var ageEl = document.getElementById('operational-state-age');
            var balanceEl = document.getElementById('operational-balance');
            var realCountEl = document.getElementById('operational-open-count');
            var shadowCountEl = document.getElementById('operational-shadow-count');
            var uptimeEl = document.getElementById('operational-uptime');
            var gapsEl = document.getElementById('operational-gaps');

            if (!state) {
                renderOperationalVerdict(null, []);
                if (positionsEl) positionsEl.innerHTML = '<div class="text-xs text-muted italic" style="opacity:0.7;">Sin snapshot del bot: no hay posiciones que mostrar.</div>';
                if (modeEl) modeEl.textContent = 'modo —';
                if (ageEl) ageEl.textContent = '—';
                if (balanceEl) balanceEl.textContent = '—';
                if (realCountEl) realCountEl.textContent = '—';
                if (shadowCountEl) shadowCountEl.textContent = '—';
                if (uptimeEl) uptimeEl.textContent = '—';
                if (gapsEl) gapsEl.textContent = '—';
                var emptyLabelEl = document.getElementById('operational-open-label');
                if (emptyLabelEl) emptyLabelEl.textContent = 'abiertas';
                return;
            }

            var sessionMode = state.mode || '';
            var real = state.active_trades || [];
            var shadow = state.shadow_trades || [];
            var positions = real.concat(shadow);

            if (modeEl) modeEl.textContent = 'modo ' + (sessionMode || 'sin dato');
            var openLabelEl = document.getElementById('operational-open-label');
            if (openLabelEl) openLabelEl.textContent = sessionMode === 'REAL' ? 'reales' : (sessionMode === 'PAPER' ? 'paper' : 'abiertas');
            var age = opNumber(state.state_age_s);
            if (ageEl) {
                ageEl.textContent = age === null ? '—' : age.toFixed(0) + ' s';
                ageEl.className = 'font-bold ' + (age !== null && age > OP_STALE_STATE_S ? 'text-rose-400' : 'text-theme');
                ageEl.title = age !== null && age > OP_STALE_STATE_S
                    ? 'Snapshot mas viejo que ' + OP_STALE_STATE_S + ' s: dato rancio, no en vivo'
                    : 'Edad del snapshot que sirve /api/v1/state';
            }
            // El balance se calcula una sola vez: la cabecera y el % de riesgo de
            // cada posicion tienen que hablar del mismo capital.
            var balance = opNumber(state.balance);
            if (balanceEl) {
                balanceEl.textContent = balance === null ? '—' : '$' + balance.toFixed(2);
            }
            // B: la sesion observada. uptime_seconds lo publica el snapshot y los
            // huecos viven por trade: un apagon se cuenta donde dejo rastro, no
            // se estima por reloj de pared.
            var uptimeMinutes = opNumber(state.uptime_seconds);
            if (uptimeEl) {
                uptimeEl.textContent = uptimeMinutes === null ? '—' : opDuration(uptimeMinutes / 60);
                uptimeEl.title = 'Tiempo con el proceso en marcha en esta sesion';
            }
            if (gapsEl) {
                var gapTrades = 0;
                var gapMinutes = 0;
                positions.forEach(function(trade) {
                    var gap = opNumber(trade && trade.recovery_gap_minutes);
                    if (gap !== null && gap > 0) {
                        gapTrades += 1;
                        gapMinutes += gap;
                    }
                });
                gapsEl.textContent = gapTrades ? gapTrades + ' · ' + opDuration(gapMinutes) : '0';
                gapsEl.className = 'font-bold ' + (gapTrades ? 'text-amber-400' : 'text-theme');
                gapsEl.title = gapTrades
                    ? 'Posiciones que sobrevivieron a un apagado, con el tiempo no observado acumulado'
                    : 'Ninguna posicion abierta registro un apagon en esta sesion';
            }
            var realTotal = opNumber(state.active_trades_count);
            var shadowTotal = opNumber(state.shadow_trades_count);
            if (realCountEl) realCountEl.textContent = realTotal === null ? String(real.length) : realTotal.toFixed(0);
            if (shadowCountEl) shadowCountEl.textContent = shadowTotal === null ? String(shadow.length) : shadowTotal.toFixed(0);

            renderOperationalVerdict(state, positions);
            if (!positionsEl) return;
            if (!positions.length) {
                positionsEl.innerHTML = '<div class="text-xs text-muted italic" style="opacity:0.7;">Sin posiciones abiertas.</div>';
                return;
            }
            // Una sola ventana para todas las filas: eje de horas + banda de
            // hueco agregado + barras posicionadas contra ese mismo eje.
            var win = opSharedWindow(state, positions);
            var html = '<div class="op-timeline">' + opAxisHtml(win) +
                '<div class="op-timeline-body">' + opBandLaneHtml(win) +
                positions.map(function(t) { return opPositionHtml(t, sessionMode, win, balance); }).join('') +
                '</div></div>';
            if ((realTotal !== null && realTotal > real.length) || (shadowTotal !== null && shadowTotal > shadow.length)) {
                html += '<div class="text-[9.5px] text-muted mono">El snapshot llega limitado a 15 posiciones por tipo: se listan las primeras.</div>';
            }
            positionsEl.innerHTML = html;
        }

        function fetchOperationalCloses() {
            fetch(API + '/trades?limit=8').then(function(r) {
                if (!r.ok) return;
                r.json().then(function(d) { renderOperationalLedger(d.trades || []); });
            }).catch(function() {});
        }

        // Duracion en lenguaje humano para la cabecera de sesion.
        function opDuration(totalMinutes) {
            var minutes = Math.max(0, Math.floor(totalMinutes || 0));
            if (minutes < 60) return minutes + ' min';
            var hours = Math.floor(minutes / 60);
            var rest = minutes % 60;
            return rest ? hours + ' h ' + rest + ' min' : hours + ' h';
        }

        // Edad del dato en lenguaje humano: un cierre de hace dos meses no puede
        // leerse como reciente cuando el bot estuvo apagado.
        function opAgeText(ts) {
            var parsed = Date.parse(ts);
            if (!isFinite(parsed)) return '';
            var seconds = (Date.now() - parsed) / 1000;
            if (seconds < 0) return ' · fecha futura';
            if (seconds < 60) return ' · hace instantes';
            if (seconds < 3600) return ' · hace ' + Math.floor(seconds / 60) + ' min';
            if (seconds < 86400) return ' · hace ' + Math.floor(seconds / 3600) + ' h';
            return ' · hace ' + Math.floor(seconds / 86400) + ' d';
        }

        function renderOperationalLedger(trades) {
            var el = document.getElementById('operational-ledger');
            if (!el) return;
            if (!trades || !trades.length) {
                el.innerHTML = '<div class="text-xs text-muted italic" style="opacity:0.7;">Sin cierres registrados.</div>';
                return;
            }
            el.innerHTML = trades.map(function(t) {
                var reason = String(t.exit_reason || '').toUpperCase();
                var reasonHtml;
                var detail;
                if (!reason) {
                    reasonHtml = '<span class="op-pill op-pill-unknown"><span aria-hidden="true">?</span>SIN DATO</span>';
                    detail = 'sin motivo de cierre registrado';
                } else if (reason === 'RECOVERY_GAP') {
                    reasonHtml = '<span class="op-reason-gap">' + esc(reason) + '</span>';
                    detail = 'hueco de monitoreo: el exchange decidio con el bot sin mirar';
                } else {
                    reasonHtml = '<span class="op-reason-exit">' + esc(reason) + '</span>';
                    detail = t.reason ? String(t.reason) : 'cierre por senal de estrategia';
                }
                var pnl = opNumber(t.pnl_percent);
                var pnlCls = pnl === null ? 'text-muted' : (pnl >= 0 ? 'text-emerald-400' : 'text-rose-400');
                var pnlText = pnl === null ? 'sin pnl' : (pnl >= 0 ? '+' : '') + pnl.toFixed(2) + '%';
                return '<div class="op-ledger-row">' +
                    '<span>' + reasonHtml + '</span>' +
                    '<b class="mono">' + esc(t.symbol || '—') + '</b>' +
                    '<span class="text-muted">' + esc(fmtTs(t.timestamp)) + esc(opAgeText(t.timestamp)) + ' · ' + esc(detail) + (t.is_shadow ? ' · shadow' : '') + '</span>' +
                    '<span class="mono ' + pnlCls + '">' + esc(pnlText) + '</span>' +
                '</div>';
            }).join('');
        }
