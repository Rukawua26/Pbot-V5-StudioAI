
        /* ===== RADAR SEARCH, FILTERING & RADAR CHART ===== */
        function radarMeta(e) {
            var res=String(e.result||''), prob=Number(e.prob||0), category='other', label='Observando', detail=res||'-', near=false;
            var adx=res.match(/ADX\s+([0-9.]+)\s+<\s+([0-9.]+)/i);
            var vol=res.match(/volumen\s+([0-9.]+)\s+<\s+([0-9.]+)/i);
            var risk=res.match(/RIESGO EXCESIVO\s*\(([0-9.]+)%\s*>\s*([0-9.]+)%\)/i);
            var agents=res.match(/solo\s+([0-9]+)\/([0-9]+)\s+agentes/i);
            if(res.includes('TIMEOUT')) { category='timeout'; label='Timeout'; detail='Sin respuesta'; }
            else if(risk) { category='risk'; label='Riesgo SL'; detail=risk[1]+'% / '+risk[2]+'%'; }
            else if(adx) { category='adx'; label='ADX bajo'; detail=Number(adx[1]).toFixed(1)+' / '+Number(adx[2]).toFixed(0); near=Number(adx[1]) >= Number(adx[2])-3; }
            else if(vol) { category='volume'; label='Volumen'; detail=Number(vol[1]).toFixed(2)+' / '+Number(vol[2]).toFixed(2); near=Number(vol[1]) >= Number(vol[2])*0.65; }
            else if(agents) { category='agents'; label='Agentes'; detail=agents[1]+' / '+agents[2]+' activos'; }
            else if(!res.includes('VETO') && !res.includes('WAIT') && (e.signal||'WAIT')!=='WAIT') { category='pass'; label='Ejecutable'; detail='Validado'; }
            return {category:category,label:label,detail:detail,near:near,score:(category==='pass'?0:near?1:category==='timeout'?4:2),prob:prob};
        }

        function handleRadarSearch(val) {
            lastRadarQuery = (val || '').trim().toUpperCase();
            var clr = document.getElementById('radar-clear-search');
            if (clr) clr.classList.toggle('hidden', !lastRadarQuery);
            renderRadar(lastRadar);
        }

        function clearRadarSearch() {
            var inp = document.getElementById('radar-search-input');
            if (inp) inp.value = '';
            lastRadarQuery = '';
            var clr = document.getElementById('radar-clear-search');
            if (clr) clr.classList.add('hidden');
            renderRadar(lastRadar);
        }

        function setRadarFilter(f) {
            radarFilter=f;
            document.querySelectorAll('[data-radar-filter]').forEach(function(b){b.classList.toggle('active',b.dataset.radarFilter===f);});
            renderRadar(lastRadar);
        }

        function renderRadarSummary(arr, metas) {
            var el=document.getElementById('radar-summary');
            if(!el)return;
            var total=arr.length, pass=0, near=0, adx=0, vol=0, agents=0, risk=0, timeout=0;
            metas.forEach(function(m){
                if(m.category==='pass')pass++;
                if(m.near)near++;
                if(m.category==='adx')adx++;
                if(m.category==='volume')vol++;
                if(m.category==='agents')agents++;
                if(m.category==='risk')risk++;
                if(m.category==='timeout')timeout++;
            });
            el.innerHTML=[
                ['text-theme',total,'Escaneadas'],['glow-green',pass,'Ejecutables'],['text-amber-400',near,'Cerca de pasar'],['text-rose-400',adx+vol+agents+risk,'Vetadas'],['text-dim',timeout,'Timeout']
            ].map(function(c){return '<div class="radar-card"><strong class="'+c[0]+'">'+c[1]+'</strong><span>'+c[2]+'</span></div>';}).join('');
        }

        function renderRadarPairChips() {
            var chipsContainer = document.getElementById('radar-chart-chips');
            if (!chipsContainer || !lastRadar.length) return;

            chipsContainer.innerHTML = lastRadar.map(function(item){
                var sym = item.symbol;
                var idx = selectedRadarPairs.indexOf(sym);
                var isSel = idx !== -1;
                var chipStyle = isSel ? radarColors[idx % radarColors.length].chipCls : '';
                return '<div class="radar-pair-chip '+chipStyle+'" onclick="toggleRadarChartPair(\''+esc(sym)+'\')">'+
                    '<span>'+(isSel?'✓ ':'+ ')+'</span><b>'+esc(sym.replace('USDT',''))+'</b>'+
                '</div>';
            }).join('');

            var selCountEl = document.getElementById('radar-chart-selected-count');
            if (selCountEl) selCountEl.textContent = selectedRadarPairs.length + ' de 4 seleccionados';
        }

        function toggleRadarChartPair(sym) {
            var idx = selectedRadarPairs.indexOf(sym);
            if (idx !== -1) {
                if (selectedRadarPairs.length > 1) {
                    selectedRadarPairs.splice(idx, 1);
                }
            } else {
                if (selectedRadarPairs.length < 4) {
                    selectedRadarPairs.push(sym);
                } else {
                    selectedRadarPairs.shift();
                    selectedRadarPairs.push(sym);
                }
            }
            renderRadarPairChips();
            renderRadarHealthChart();
        }

        function resetRadarChartPairs() {
            if (lastRadar && lastRadar.length) {
                selectedRadarPairs = lastRadar.slice(0, 4).map(function(x){ return x.symbol; });
            } else {
                selectedRadarPairs = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'LINKUSDT'];
            }
            renderRadarPairChips();
            renderRadarHealthChart();
        }

        function renderRadarHealthChart() {
            var canvas = document.getElementById('radarHealthChart');
            if (!canvas) return;

            var radarDataMap = {};
            lastRadar.forEach(function(r){ radarDataMap[r.symbol] = r; });

            var activePairs = selectedRadarPairs.filter(function(sym){ return !!radarDataMap[sym]; });
            if (!activePairs.length && lastRadar.length) {
                activePairs = lastRadar.slice(0, 3).map(function(r){ return r.symbol; });
            }

            var datasets = activePairs.map(function(sym, i){
                var item = radarDataMap[sym] || {};
                var rsi = item.rsi != null ? Math.min(100, Math.max(0, Number(item.rsi))) : 50;
                var volRel = item.volume_rel != null ? Math.min(100, Number(item.volume_rel) * 50) : 60;
                var atrVolat = item.volatility_atr != null ? Math.min(100, (Number(item.volatility_atr) / 2.5) * 100) : 55;
                var adx = item.adx != null ? Math.min(100, Number(item.adx) * 2) : 50;
                var prob = item.prob != null ? Number(item.prob) * 100 : 70;

                var color = radarColors[i % radarColors.length];
                return {
                    label: sym.replace('USDT',''),
                    data: [rsi, volRel, atrVolat, adx, prob],
                    borderColor: color.border,
                    backgroundColor: color.bg,
                    pointBackgroundColor: color.border,
                    pointBorderColor: '#fff',
                    pointHoverBackgroundColor: '#fff',
                    pointHoverBorderColor: color.border,
                    borderWidth: 2,
                    pointRadius: 3
                };
            });

            var chartLabels = ['Fuerza RSI', 'Volumen Relativo', 'Volatilidad ATR', 'Tendencia ADX', 'Convicción ML'];

            if (radarHealthChartInstance) {
                radarHealthChartInstance.data.datasets = datasets;
                radarHealthChartInstance.update();
            } else {
                radarHealthChartInstance = new Chart(canvas, {
                    type: 'radar',
                    data: {
                        labels: chartLabels,
                        datasets: datasets
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: {
                            legend: {
                                position: 'top',
                                labels: {
                                    boxWidth: 10,
                                    font: { family: "'JetBrains Mono', monospace", size: 10 },
                                    color: 'var(--text)'
                                }
                            },
                            tooltip: {
                                callbacks: {
                                    label: function(ctx) {
                                        return ' ' + ctx.dataset.label + ': ' + ctx.raw.toFixed(1) + '/100';
                                    }
                                }
                            }
                        },
                        scales: {
                            r: {
                                min: 0,
                                max: 100,
                                ticks: { display: false, stepSize: 20 },
                                grid: { color: 'rgba(255, 255, 255, 0.08)' },
                                angleLines: { color: 'rgba(255, 255, 255, 0.08)' },
                                pointLabels: {
                                    font: { family: "'JetBrains Mono', monospace", size: 9, weight: 'bold' },
                                    color: 'var(--text-dim)'
                                }
                            }
                        }
                    }
                });
            }
        }

        function renderRadar(arr) {
            var b=document.getElementById('radar-body'), c=document.getElementById('radar-count');
            lastRadar=arr||[];
            updateFavoriteBadges();
            if(!arr||!arr.length){b.innerHTML='<tr><td colspan="8" class="empty-state"><strong>Esperando radar</strong>Verifica que el bot esté activo y emitiendo señales.</td></tr>';c.textContent='(0)';renderRadarSummary([],[]);return;}
            
            var enriched=arr.map(function(e){return {entry:e,meta:radarMeta(e)};});
            renderRadarSummary(arr,enriched.map(function(x){return x.meta;}));
            renderRadarPairChips();
            renderRadarHealthChart();
            
            // Apply category / favorites filter
            enriched=enriched.filter(function(x){
                if(radarFilter==='all')return true;
                if(radarFilter==='favorites')return isFavorite(x.entry.symbol);
                if(radarFilter==='near')return x.meta.near;
                return x.meta.category===radarFilter;
            });

            // Apply symbol search query
            if (lastRadarQuery) {
                enriched = enriched.filter(function(x) {
                    return x.entry.symbol.toUpperCase().indexOf(lastRadarQuery) >= 0;
                });
            }

            enriched.sort(function(a,b){return (a.meta.score-b.meta.score) || (b.meta.prob-a.meta.prob);});
            c.textContent='('+arr.length+' escaneados' + (lastRadarQuery ? ' · ' + enriched.length + ' encontrados' : '') + ')';
            
            if(!enriched.length){
                b.innerHTML='<tr><td colspan="8" class="empty-state"><strong>No hay símbolos coincidentes</strong>Intenta buscar otro par (ej. BTC, ETH) o restablece los filtros.</td></tr>';
                return;
            }

            b.innerHTML=enriched.map(function(x,i){
                var e=x.entry,m=x.meta,sig=e.signal||'WAIT', sc=sig==='BUY'?'text-emerald-400':sig==='SELL'?'text-rose-400':'text-muted';
                var pv=e.prob>0?(e.prob*100).toFixed(1)+'%':'---', pc2=e.prob>0.7?'text-emerald-400':e.prob>0.4?'text-amber-400':'text-muted';
                var rs=e.rsi!=null?Number(e.rsi).toFixed(1):'50.0', tr=e.trend||'N/A', rc=m.category==='pass'?'text-emerald-400':m.near?'text-amber-400':m.category==='timeout'?'text-dim':'text-rose-400';
                var isFav = isFavorite(e.symbol);
                var hlSymbol = highlightMatch(e.symbol, lastRadarQuery);
                var hlLabel = highlightMatch(m.label, lastRadarQuery);
                var hlDetail = highlightMatch(m.detail, lastRadarQuery);
                return '<tr class="reason-row '+(m.near?'near-pass':'')+' '+(isFav?'row-favorite':'')+' cursor-pointer" onclick="loadCockpitPair(\''+esc(e.symbol)+'\'); switchTab(\'cockpit\');" title="Ver 3 gráficos (1H, 5M, 1M) de '+esc(e.symbol)+'">'+
                    '<td><button class="fav-star-btn '+(isFav?'active':'')+'" onclick="toggleFavorite(\''+esc(e.symbol)+'\', event)" title="'+(isFav?'Quitar de favoritos':'Marcar como favorito')+'">★</button></td>'+
                    '<td class="text-muted">'+(i+1)+'</td>'+
                    '<td class="font-bold text-theme flex items-center gap-1.5"><span class="w-1.5 h-1.5 rounded-full '+(m.category==='pass'?'bg-emerald-400':'bg-slate-500')+'"></span>'+hlSymbol+'</td>'+
                    '<td class="'+sc+' font-bold">'+esc(sig)+'</td>'+
                    '<td class="'+pc2+' font-bold">'+pv+'</td>'+
                    '<td style="text-align:center;">'+rs+'</td>'+
                    '<td class="'+(tr==='UP'?'text-emerald-400':tr==='DOWN'?'text-rose-400':'text-muted')+' font-semibold">'+esc(tr)+'</td>'+
                    '<td class="'+rc+' text-[10px]"><span class="reason-pill"><b>'+hlLabel+'</b><small>'+hlDetail+'</small></span></td>'+
                '</tr>';
            }).join('');
        }

        /* ===== CONFIGURATION (.env.example 2-COLUMN GRID) ===== */
        function fetchConfigEnv() {
            setSpinner('config', true);
            fetch(API+'/config/env').then(function(r){
                setSpinner('config', false);
                if(!r.ok)return;
                r.json().then(function(data){
                    lastConfigData = data.config || [];
                    var counts = data.counts || {};
                    if (document.getElementById('cfg-stat-total')) document.getElementById('cfg-stat-total').textContent = counts.TOTAL || 30;
                    if (document.getElementById('cfg-stat-filters')) document.getElementById('cfg-stat-filters').textContent = (counts.FILTERS_ACTIVE||11) + ' / ' + (counts.FILTERS||12);
                    if (document.getElementById('cfg-cnt-all')) document.getElementById('cfg-cnt-all').textContent = counts.TOTAL || 30;
                    if (document.getElementById('cfg-cnt-filters')) document.getElementById('cfg-cnt-filters').textContent = counts.FILTERS || 12;
                    if (document.getElementById('cfg-cnt-risk')) document.getElementById('cfg-cnt-risk').textContent = counts.RISK || 10;
                    if (document.getElementById('cfg-cnt-exec')) document.getElementById('cfg-cnt-exec').textContent = counts.EXECUTION || 5;
                    if (document.getElementById('cfg-cnt-sys')) document.getElementById('cfg-cnt-sys').textContent = counts.SYSTEM || 3;
                    renderConfigGrid();
                });
            }).catch(function(){ setSpinner('config', false); });
        }

        function setCfgFilter(cat) {
            cfgFilter = cat;
            document.querySelectorAll('[data-cfg-filter]').forEach(function(b){
                b.classList.toggle('active', b.dataset.cfgFilter === cat);
            });
            renderConfigGrid();
        }

        function handleCfgSearch(q) {
            cfgSearchQuery = (q || '').trim().toUpperCase();
            var clr = document.getElementById('cfg-clear-search');
            if (clr) clr.classList.toggle('hidden', !cfgSearchQuery);
            renderConfigGrid();
        }

        function clearCfgSearch() {
            var inp = document.getElementById('cfg-search-input');
            if (inp) inp.value = '';
            cfgSearchQuery = '';
            var clr = document.getElementById('cfg-clear-search');
            if (clr) clr.classList.add('hidden');
            renderConfigGrid();
        }

        // S8: no existe POST /config/env/toggle (no existe en el backend FastAPI). La configuracion
        // se muestra en solo lectura: el dashboard no puede afirmar que conmuto
        // una variable que el backend no sabe escribir.

        function buildEnvCardHtml(item) {
            var isAct = item.active;
            var catBadge = item.category === 'FILTERS' ? '<span class="badge badge-green">🎯 FILTRO</span>' :
                           item.category === 'RISK' ? '<span class="badge badge-amber">🛡️ RISK</span>' :
                           item.category === 'EXECUTION' ? '<span class="badge badge-red">⚡ EXEC</span>' : '<span class="badge badge-blue">🖥️ SYS</span>';
            var actBadge = isAct 
                ? '<span class="toggle-pill bg-emerald-500/20 text-emerald-400 border border-emerald-500/40">● ACTIVO</span>'
                : '<span class="toggle-pill bg-slate-500/20 text-slate-400 border border-slate-500/40">○ INACTIVO</span>';
            
            return '<div class="env-card flex flex-col justify-between">'+
                '<div>'+
                    '<div class="flex items-center justify-between gap-2 mb-2">'+
                        catBadge+
                        '<div class="flex items-center gap-1.5">'+
                            actBadge+
                        '</div>'+
                    '</div>'+
                    '<div class="font-bold mono text-xs text-theme mb-1 break-all">'+esc(item.key)+'</div>'+
                    '<p class="text-[11px] text-muted mb-2.5 leading-relaxed">'+esc(item.desc || 'Variable de control de Sniper AI.')+'</p>'+
                '</div>'+
                '<div class="flex items-center justify-between pt-2 border-t border-theme text-[10px] mono">'+
                    '<span class="text-dim">VALOR:</span>'+
                    '<span class="px-2 py-0.5 rounded font-bold '+(isAct?'text-emerald-400 bg-emerald-500/10':'text-dim bg-slate-500/10')+'">'+esc(item.value)+'</span>'+
                '</div>'+
            '</div>';
        }

        /* ===== CONFIG ACCORDION LOGIC ===== */
        var configGroupsCol1 = [
            {
                id: 'filtros_tendencia',
                title: 'Filtros de Tendencia & Momento',
                badgeCls: 'badge-green',
                matcher: function(item) {
                    var k = item.key.toUpperCase();
                    return k.includes('TREND') || k.includes('EMA') || k.includes('ADX') || k.includes('HTF') || k.includes('MOMENTUM');
                }
            },
            {
                id: 'filtros_liquidez',
                title: 'Flujo de Órdenes & Liquidez (CVD / OI)',
                badgeCls: 'badge-blue',
                matcher: function(item) {
                    var k = item.key.toUpperCase();
                    return k.includes('CVD') || k.includes('OI') || k.includes('VOLUME') || k.includes('SPREAD') || k.includes('ORDERBOOK') || k.includes('LIQUIDITY');
                }
            },
            {
                id: 'filtros_scores',
                title: 'Convicción, Umbrales & Boost',
                badgeCls: 'badge-amber',
                matcher: function(item) {
                    return true; // Fallback for other filter items
                }
            }
        ];

        var configGroupsCol2 = [
            {
                id: 'riesgo_limits',
                title: 'Límites de Riesgo, Hard SL & Drawdown',
                badgeCls: 'badge-red',
                matcher: function(item) {
                    var k = item.key.toUpperCase();
                    return item.category === 'RISK' || k.includes('SL') || k.includes('RISK') || k.includes('CIRCUIT') || k.includes('DRAWDOWN') || k.includes('TRAILING') || k.includes('CONCURRENT');
                }
            },
            {
                id: 'exec_engine',
                title: 'Motor de Ejecución & Slippage',
                badgeCls: 'badge-amber',
                matcher: function(item) {
                    var k = item.key.toUpperCase();
                    return item.category === 'EXECUTION' || k.includes('ORDER') || k.includes('SLIPPAGE') || k.includes('EXEC') || k.includes('NOTIONAL') || k.includes('TRADING') || k.includes('OPERATIONAL');
                }
            },
            {
                id: 'sys_env',
                title: 'Sistema, Telemetría & Logging',
                badgeCls: 'badge-blue',
                matcher: function(item) {
                    return true; // Fallback for other system items
                }
            }
        ];

        function toggleConfigGroup(groupId) {
            collapsedConfigGroups[groupId] = !collapsedConfigGroups[groupId];
            try {
                localStorage.setItem('sniper_collapsed_config_groups', JSON.stringify(collapsedConfigGroups));
            } catch(e){}
            var groupEl = document.getElementById('cfg-group-' + groupId);
            if (groupEl) {
                groupEl.classList.toggle('is-collapsed', !!collapsedConfigGroups[groupId]);
            }
        }

        function expandAllConfigGroups() {
            var allGroups = configGroupsCol1.concat(configGroupsCol2);
            allGroups.forEach(function(g){
                collapsedConfigGroups[g.id] = false;
                var el = document.getElementById('cfg-group-' + g.id);
                if (el) el.classList.remove('is-collapsed');
            });
            try { localStorage.setItem('sniper_collapsed_config_groups', JSON.stringify(collapsedConfigGroups)); } catch(e){}
        }

        function collapseAllConfigGroups() {
            var allGroups = configGroupsCol1.concat(configGroupsCol2);
            allGroups.forEach(function(g){
                collapsedConfigGroups[g.id] = true;
                var el = document.getElementById('cfg-group-' + g.id);
                if (el) el.classList.add('is-collapsed');
            });
            try { localStorage.setItem('sniper_collapsed_config_groups', JSON.stringify(collapsedConfigGroups)); } catch(e){}
        }

        function renderGroupedAccordion(groupsDef, sourceItems) {
            if (!sourceItems.length) {
                return '<div class="empty-state"><strong>Sin parámetros coincidentes</strong>Ajusta la búsqueda o el filtro de categorías.</div>';
            }

            var unassigned = sourceItems.slice();
            var renderedHtml = '';

            groupsDef.forEach(function(gDef, idx){
                var isLast = idx === groupsDef.length - 1;
                var matched = [];
                if (isLast) {
                    matched = unassigned;
                    unassigned = [];
                } else {
                    var remaining = [];
                    unassigned.forEach(function(item){
                        if (gDef.matcher(item)) {
                            matched.push(item);
                        } else {
                            remaining.push(item);
                        }
                    });
                    unassigned = remaining;
                }

                if (matched.length > 0) {
                    var isCollapsed = !!collapsedConfigGroups[gDef.id];
                    var actCount = matched.filter(function(i){ return i.active; }).length;
                    
                    renderedHtml += '<div class="config-accordion-group '+(isCollapsed?'is-collapsed':'')+'" id="cfg-group-'+gDef.id+'">'+
                        '<div class="config-accordion-header" onclick="toggleConfigGroup(\''+gDef.id+'\')">'+
                            '<div class="flex items-center gap-2">'+
                                '<span class="font-extrabold text-xs uppercase tracking-wider text-theme">'+gDef.title+'</span>'+
                                '<span class="badge '+gDef.badgeCls+'">'+matched.length+' Variables</span>'+
                            '</div>'+
                            '<div class="flex items-center gap-2">'+
                                '<span class="text-[10px] text-muted mono">'+actCount+' Activas</span>'+
                                '<span class="config-accordion-chevron">▼</span>'+
                            '</div>'+
                        '</div>'+
                        '<div class="config-accordion-body space-y-2.5">'+
                            matched.map(buildEnvCardHtml).join('')+
                        '</div>'+
                    '</div>';
                }
            });

            return renderedHtml || '<div class="empty-state"><strong>Sin variables en esta sección</strong></div>';
        }

        function renderConfigGrid() {
            var colFilters = document.getElementById('config-col-filters');
            var colRisk = document.getElementById('config-col-risk');
            if (!colFilters || !colRisk) return;
            
            var items = lastConfigData.slice();
            
            // Search filter
            if (cfgSearchQuery) {
                items = items.filter(function(i){
                    return i.key.toUpperCase().includes(cfgSearchQuery) || (i.desc && i.desc.toUpperCase().includes(cfgSearchQuery));
                });
            }

            // Group into Column 1 (Strategic Filters) vs Column 2 (Risk Management & Execution)
            var filterItems = items.filter(function(i){
                if (cfgFilter === 'ALL' || cfgFilter === 'FILTERS') {
                    return i.category === 'FILTERS';
                }
                return false;
            });

            var riskItems = items.filter(function(i){
                if (cfgFilter === 'ALL') {
                    return i.category === 'RISK' || i.category === 'EXECUTION' || i.category === 'SYSTEM';
                }
                return i.category === cfgFilter && i.category !== 'FILTERS';
            });

            // Update column badges
            var bCol1 = document.getElementById('col-filters-badge');
            var bCol2 = document.getElementById('col-risk-badge');
            if (bCol1) bCol1.textContent = filterItems.length + ' Variables';
            if (bCol2) bCol2.textContent = riskItems.length + ' Variables';

            // Populate Column 1 (Collapsible Accordion Groups)
            colFilters.innerHTML = renderGroupedAccordion(configGroupsCol1, filterItems);

            // Populate Column 2 (Collapsible Accordion Groups)
            colRisk.innerHTML = renderGroupedAccordion(configGroupsCol2, riskItems);
        }

        /* ===== TRADES & CSV EXPORT WITH ADVANCED PAGINATION ===== */
        var allTradesList = [];
        var tradePage = 1;
        var tradePageSize = 10;
        var tradeSearchQuery = '';
        var tradeOutcomeFilter = 'all'; // 'all', 'win', 'loss'
        var tradeSortCol = 'timestamp';
        var tradeSortDir = 'desc';

        function setTradeFilter(t) {
            tradeFilter = t;
            tradePage = 1;
            document.querySelectorAll('[data-trade-type]').forEach(function(b) {
                b.classList.toggle('active', b.dataset.tradeType === t);
            });
            fetchTrades();
        }

        function setTradeOutcomeFilter(out) {
            tradeOutcomeFilter = out;
            tradePage = 1;
            document.querySelectorAll('[data-trade-outcome]').forEach(function(b) {
                b.classList.toggle('active', b.dataset.tradeOutcome === out);
            });
            processAndRenderTrades();
        }

        function setTradePageSize(sz) {
            tradePageSize = parseInt(sz, 10) || 10;
            tradePage = 1;
            processAndRenderTrades();
        }

        function handleTradeSearch(val) {
            tradeSearchQuery = (val || '').trim().toLowerCase();
            tradePage = 1;
            var clearBtn = document.getElementById('trade-clear-search');
            if (clearBtn) clearBtn.classList.toggle('hidden', !tradeSearchQuery);
            processAndRenderTrades();
        }

        function clearTradeSearch() {
            var inp = document.getElementById('trade-search-input');
            if (inp) inp.value = '';
            handleTradeSearch('');
        }

        function sortTradesBy(col) {
            if (tradeSortCol === col) {
                tradeSortDir = tradeSortDir === 'asc' ? 'desc' : 'asc';
            } else {
                tradeSortCol = col;
                tradeSortDir = (col === 'timestamp' || col === 'pnl' || col === 'pnl_percent') ? 'desc' : 'asc';
            }
            updateSortIndicators();
            processAndRenderTrades();
        }

        function updateSortIndicators() {
            ['timestamp', 'symbol', 'pnl_percent', 'pnl'].forEach(function(col) {
                var el = document.getElementById('sort-icon-' + col);
                if (el) {
                    if (tradeSortCol === col) {
                        el.textContent = tradeSortDir === 'asc' ? '▲' : '▼';
                        el.className = 'text-cyan-400 font-bold';
                    } else {
                        el.textContent = '';
                    }
                }
            });
        }

        function fetchTrades() {
            fetch(API + '/trades?limit=500&type=' + tradeFilter).then(function(r) {
                if (!r.ok) return;
                r.json().then(function(d) {
                    allTradesList = d.trades || [];
                    processAndRenderTrades();
                });
            }).catch(function() {});
        }

        function processAndRenderTrades() {
            var filtered = allTradesList.slice();

            // 1. Filter by outcome
            if (tradeOutcomeFilter === 'win') {
                filtered = filtered.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) > 0; });
            } else if (tradeOutcomeFilter === 'loss') {
                filtered = filtered.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) < 0; });
            }

            // 2. Filter by search query
            if (tradeSearchQuery) {
                filtered = filtered.filter(function(t) {
                    var sym = (t.symbol || '').toLowerCase();
                    var r = (t.reason || t.exit_reason || '').toLowerCase();
                    var side = (t.side || '').toLowerCase();
                    return sym.includes(tradeSearchQuery) || r.includes(tradeSearchQuery) || side.includes(tradeSearchQuery);
                });
            }

            // 3. Sort
            filtered.sort(function(a, b) {
                var valA = a[tradeSortCol];
                var valB = b[tradeSortCol];
                if (tradeSortCol === 'timestamp') {
                    valA = new Date(valA || 0).getTime();
                    valB = new Date(valB || 0).getTime();
                } else if (tradeSortCol === 'pnl' || tradeSortCol === 'pnl_percent') {
                    valA = Number(valA || 0);
                    valB = Number(valB || 0);
                } else if (typeof valA === 'string') {
                    valA = valA.toLowerCase();
                    valB = (valB || '').toLowerCase();
                }
                if (valA < valB) return tradeSortDir === 'asc' ? -1 : 1;
                if (valA > valB) return tradeSortDir === 'asc' ? 1 : -1;
                return 0;
            });

            // 4. Calculate pagination
            var totalItems = filtered.length;
            var totalPages = Math.ceil(totalItems / tradePageSize) || 1;
            if (tradePage > totalPages) tradePage = totalPages;
            if (tradePage < 1) tradePage = 1;

            var startIndex = (tradePage - 1) * tradePageSize;
            var endIndex = Math.min(startIndex + tradePageSize, totalItems);
            var pageItems = filtered.slice(startIndex, endIndex);

            // 5. Render components
            renderTradeTable(pageItems);
            renderTradeChart(pageItems);
            renderTradeSummary(filtered, totalItems);
            renderTradePagination(totalItems, totalPages, startIndex, endIndex);
        }

        function renderTradePagination(totalItems, totalPages, startIndex, endIndex) {
            var infoEl = document.getElementById('trades-pagination-info');
            if (infoEl) {
                if (totalItems === 0) {
                    infoEl.textContent = 'Mostrando 0 de 0 operaciones';
                } else {
                    infoEl.textContent = 'Mostrando ' + (startIndex + 1) + ' - ' + endIndex + ' de ' + totalItems + ' operaciones (Pág ' + tradePage + ' de ' + totalPages + ')';
                }
            }

            var btnFirst = document.getElementById('trade-page-first');
            var btnPrev = document.getElementById('trade-page-prev');
            var btnNext = document.getElementById('trade-page-next');
            var btnLast = document.getElementById('trade-page-last');

            if (btnFirst) btnFirst.disabled = (tradePage <= 1);
            if (btnPrev) btnPrev.disabled = (tradePage <= 1);
            if (btnNext) btnNext.disabled = (tradePage >= totalPages);
            if (btnLast) btnLast.disabled = (tradePage >= totalPages);

            var numsContainer = document.getElementById('trade-page-numbers');
            if (numsContainer) {
                var maxButtons = 5;
                var startPage = Math.max(1, tradePage - Math.floor(maxButtons / 2));
                var endPage = Math.min(totalPages, startPage + maxButtons - 1);
                if (endPage - startPage < maxButtons - 1) {
                    startPage = Math.max(1, endPage - maxButtons + 1);
                }

                var html = '';
                for (var p = startPage; p <= endPage; p++) {
                    var activeClass = p === tradePage ? 'active' : '';
                    html += '<button class="pagination-btn ' + activeClass + '" onclick="goToTradePage(' + p + ')">' + p + '</button>';
                }
                numsContainer.innerHTML = html;
            }

            var jumpInput = document.getElementById('trade-jump-page-input');
            if (jumpInput) {
                jumpInput.max = totalPages;
                jumpInput.value = tradePage;
            }
        }

        function goToTradePage(p) {
            tradePage = p;
            processAndRenderTrades();
        }

        function prevTradePage() {
            if (tradePage > 1) {
                tradePage--;
                processAndRenderTrades();
            }
        }

        function nextTradePage() {
            var totalPages = Math.ceil(allTradesList.length / tradePageSize) || 1;
            if (tradePage < totalPages) {
                tradePage++;
                processAndRenderTrades();
            }
        }

        function goToTradeLastPage() {
            var totalPages = Math.ceil(allTradesList.length / tradePageSize) || 1;
            tradePage = totalPages;
            processAndRenderTrades();
        }

        function jumpToTradePage(val) {
            var p = parseInt(val, 10);
            if (p) {
                var totalPages = Math.ceil(allTradesList.length / tradePageSize) || 1;
                if (p >= 1 && p <= totalPages) {
                    tradePage = p;
                    processAndRenderTrades();
                } else {
                    showToast('Número de página fuera de rango (1 - ' + totalPages + ')', 'warn');
                }
            }
        }

        function exportTradesCSV() {
            var filtered = allTradesList.slice();

            // 1. Filter by outcome
            if (tradeOutcomeFilter === 'win') {
                filtered = filtered.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) > 0; });
            } else if (tradeOutcomeFilter === 'loss') {
                filtered = filtered.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) < 0; });
            }

            // 2. Filter by search query
            if (tradeSearchQuery) {
                filtered = filtered.filter(function(t) {
                    var sym = (t.symbol || '').toLowerCase();
                    var r = (t.reason || t.exit_reason || '').toLowerCase();
                    var side = (t.side || '').toLowerCase();
                    return sym.includes(tradeSearchQuery) || r.includes(tradeSearchQuery) || side.includes(tradeSearchQuery);
                });
            }

            if (!filtered.length) {
                showToast('No hay operaciones que coincidan con los filtros actuales para exportar.', 'warn');
                return;
            }

            var headers = ['ID', 'Timestamp', 'Date_UTC', 'Symbol', 'Side', 'Entry_Price', 'Exit_Price', 'PnL_Percent', 'PnL_USD', 'Size_USD', 'Exit_Reason', 'Mode', 'Confidence_Pct'];
            var csvRows = [headers.join(',')];

            filtered.forEach(function(t) {
                var d = t.timestamp ? new Date(t.timestamp).toISOString() : '';
                var row = [
                    t.id || '',
                    t.timestamp || '',
                    '"' + d + '"',
                    '"' + (t.symbol || '') + '"',
                    t.side || '',
                    t.entry_price != null ? t.entry_price : '',
                    t.exit_price != null ? t.exit_price : '',
                    t.pnl_percent != null ? t.pnl_percent : '',
                    t.pnl != null ? t.pnl : '',
                    t.size != null ? t.size : '',
                    '"' + String(t.reason || t.exit_reason || 'OTHER').replace(/"/g, '""') + '"',
                    t.is_shadow ? 'SHADOW' : 'REAL',
                    t.confidence != null ? t.confidence : ''
                ];
                csvRows.push(row.join(','));
            });

            var csvString = csvRows.join('\r\n');
            var blob = new Blob([csvString], { type: 'text/csv;charset=utf-8;' });
            var url = URL.createObjectURL(blob);
            var a = document.createElement('a');
            var nowStr = new Date().toISOString().slice(0, 10);
            var filterTag = tradeFilter + (tradeOutcomeFilter !== 'all' ? '_' + tradeOutcomeFilter : '') + (tradeSearchQuery ? '_search' : '');
            a.href = url;
            a.download = 'sniper_trades_audit_' + filterTag + '_' + nowStr + '.csv';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            showToast('Archivo CSV generado y descargado exitosamente (' + filtered.length + ' operaciones)', 'success');
        }

        function renderTradeTable(arr) {
            var b = document.getElementById('trades-table-body');
            if (!arr || !arr.length) {
                b.innerHTML = '<tr><td colspan="9" class="empty-state"><strong>Sin operaciones</strong>No se encontraron operaciones con los filtros seleccionados.</td></tr>';
                return;
            }
            b.innerHTML = arr.map(function(t) {
                var r = t.reason || t.exit_reason || 'OTHER';
                var hlSym = highlightMatch(t.symbol, tradeSearchQuery);
                var hlSide = highlightMatch(t.side, tradeSearchQuery);
                var hlReason = highlightMatch(r, tradeSearchQuery);
                return '<tr class="reason-row">' +
                    '<td class="text-muted">' + esc(fmtTs(t.timestamp)) + '</td>' +
                    '<td class="font-bold text-theme">' + hlSym + '</td>' +
                    '<td class="' + (t.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400') + '">' + hlSide + '</td>' +
                    '<td class="text-dim mono">' + (t.entry_price ? Number(t.entry_price).toFixed(2) : '-') + '</td>' +
                    '<td class="text-dim mono">' + (t.exit_price ? Number(t.exit_price).toFixed(2) : '-') + '</td>' +
                    '<td class="' + pc(t.pnl_percent) + ' font-bold">' + fmtP(t.pnl_percent || 0) + '</td>' +
                    '<td class="' + pc(t.pnl) + ' font-bold">' + fm$(t.pnl || 0) + '</td>' +
                    '<td class="text-dim text-[10px]">' + hlReason + '</td>' +
                    '<td>' + (t.is_shadow ? '<span class="badge badge-amber">SHADOW</span>' : '<span class="badge badge-red">REAL</span>') + '</td>' +
                    '</tr>';
            }).join('');
        }

        function renderTradeChart(arr) {
            var can = document.getElementById('tradeChart');
            if (!can || !arr.length) return;
            var lab = arr.map(function(t, i) { return (t.symbol ? t.symbol.replace('USDT','') : '') + ' #' + (arr.length - i); }).reverse();
            var val = arr.map(function(t) { return Number(t.pnl_percent || 0); }).reverse();
            var col = val.map(function(v) { return v >= 0 ? 'rgba(57,255,20,0.75)' : 'rgba(255,0,85,0.75)'; });
            if (tradeChartInstance) tradeChartInstance.destroy();
            tradeChartInstance = new Chart(can, {
                type: 'bar',
                data: {
                    labels: lab,
                    datasets: [{
                        label: 'PnL %',
                        data: val,
                        backgroundColor: col,
                        borderRadius: 4
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            callbacks: {
                                label: function(c) { return 'PnL: ' + c.raw.toFixed(2) + '%'; }
                            }
                        }
                    },
                    scales: {
                        x: { ticks: { color: 'var(--text-muted)', font: { family: "'JetBrains Mono', monospace", size: 9 } } },
                        y: { ticks: { color: 'var(--text-muted)', font: { family: "'JetBrains Mono', monospace", size: 9 }, callback: function(v){ return v + '%'; } } }
                    }
                }
            });
        }

        function renderTradeSummary(arr, total) {
            var el = document.getElementById('trade-summary-cards');
            if (!el) return;
            var w = arr.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) > 0; }).length;
            var l = arr.filter(function(t) { return Number(t.pnl || t.pnl_percent || 0) < 0; }).length;
            var tp = arr.reduce(function(s, t) { return s + Number(t.pnl || 0); }, 0);
            var wr = arr.length > 0 ? (w / arr.length * 100) : 0;
            el.innerHTML = '<div class="stat-card"><div class="val glow-blue">' + arr.length + '</div><div class="lbl">Ops Filtradas</div></div>' +
                '<div class="stat-card"><div class="val ' + (wr >= 50 ? 'glow-green' : 'glow-red') + '">' + wr.toFixed(1) + '%</div><div class="lbl">Win Rate</div></div>' +
                '<div class="stat-card"><div class="val ' + (tp >= 0 ? 'glow-green' : 'glow-red') + '">' + (tp >= 0 ? '+' : '') + '$' + tp.toFixed(2) + '</div><div class="lbl">PnL Acumulado</div></div>' +
                '<div class="stat-card"><div class="val glow-green">+' + w + '</div><div class="lbl">Ganadas</div></div>' +
                '<div class="stat-card"><div class="val glow-red">-' + l + '</div><div class="lbl">Perdidas</div></div>';
        }

        /* ===== ADVANCED SYSTEM LOGS & WATCHDOG ENGINE ===== */
        var logFilter = 'ALL';
        var logAutoScroll = true;
        var lastRawLogs = [];

        function setLogFilter(f) {
            logFilter = f;
            document.querySelectorAll('.log-filter-btn').forEach(function(b) {
                b.classList.toggle('active', b.dataset.logFilter === f);
            });
            renderLogs();
        }

        function toggleLogAutoScroll() {
            logAutoScroll = !logAutoScroll;
            var btn = document.getElementById('log-autoscroll-btn');
            if (btn) {
                btn.innerHTML = logAutoScroll ?
                    '<span class="w-1.5 h-1.5 rounded-full bg-emerald-400"></span> Live' :
                    '<span class="w-1.5 h-1.5 rounded-full bg-amber-400"></span> Pausado';
                btn.classList.toggle('text-muted', logAutoScroll);
                btn.classList.toggle('text-amber-300', !logAutoScroll);
            }
        }

        function parseLogLine(raw) {
            if (!raw) return null;
            var str = typeof raw === 'string' ? raw : (raw.message || raw.line || JSON.stringify(raw));
            var upper = str.toUpperCase();
            var level = 'INFO';
            var lvlClass = 'log-lvl-info';
            var textClass = 'text-sky-300';
            
            if (upper.includes('CRITICAL') || upper.includes('ERROR') || upper.includes('HALT') || upper.includes('PANIC') || upper.includes('EXCEPTION') || upper.includes('FAILED')) {
                level = 'CRITICAL';
                lvlClass = 'log-lvl-crit';
                textClass = 'text-rose-400 font-semibold';
            } else if (upper.includes('WARN') || upper.includes('WARNING') || upper.includes('VETO') || upper.includes('CIRCUIT') || upper.includes('RETRY') || upper.includes('ALERT')) {
                level = 'WARN';
                lvlClass = 'log-lvl-warn';
                textClass = 'text-amber-300';
            } else if (upper.includes('DEBUG') || upper.includes('TRACE')) {
                level = 'DEBUG';
                lvlClass = 'log-lvl-debug';
                textClass = 'text-slate-400';
            } else {
                level = 'INFO';
                lvlClass = 'log-lvl-info';
                textClass = 'text-slate-300';
            }

            var tsMatch = str.match(/^\[?(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?|\d{2}:\d{2}:\d{2})\]?\s*(.*)$/);
            var timestamp = '';
            var msg = str;
            if (tsMatch) {
                timestamp = tsMatch[1].length > 8 ? tsMatch[1].slice(11, 19) : tsMatch[1];
                msg = tsMatch[2];
            } else {
                var d = new Date();
                timestamp = d.toTimeString().slice(0, 8);
            }

            var formattedMsg = esc(msg)
                .replace(/\b(BTCUSDT|ETHUSDT|SOLUSDT|LINKUSDT|BNBUSDT|ADAUSDT|XRPUSDT|DOGEUSDT|AVAXUSDT|NEARUSDT)\b/g, '<span class="text-cyan-300 font-bold">$1</span>')
                .replace(/\b(BUY|LONG)\b/g, '<span class="text-emerald-400 font-bold">$1</span>')
                .replace(/\b(SELL|SHORT)\b/g, '<span class="text-rose-400 font-bold">$1</span>')
                .replace(/\b(SHADOW|REAL|PAPER)\b/g, '<span class="text-amber-400 font-bold">$1</span>')
                .replace(/\b(OK|SUCCESS|PASS|VALIDATED|LIVE)\b/g, '<span class="text-emerald-400 font-semibold">$1</span>')
                .replace(/\b(VETO|BLOCKED|TIMEOUT|FAILED|ERROR|HALT|PANIC)\b/g, '<span class="text-rose-400 font-bold">$1</span>')
                .replace(/([+-]?\d+(?:\.\d+)?%)/g, '<span class="mono font-semibold text-cyan-200 tabular-nums">$1</span>')
                .replace(/(\$\d+(?:\.\d+)?)/g, '<span class="mono font-semibold text-emerald-300 tabular-nums">$1</span>');

            return {
                raw: str,
                level: level,
                lvlClass: lvlClass,
                textClass: textClass,
                timestamp: timestamp,
                formattedMsg: formattedMsg
            };
        }

        function renderLogs() {
            var el = document.getElementById('mini-log');
            if (!el) return;

            var counts = { ALL: lastRawLogs.length, INFO: 0, WARN: 0, CRITICAL: 0, DEBUG: 0 };
            var parsedLogs = [];

            lastRawLogs.forEach(function(line) {
                var parsed = parseLogLine(line);
                if (parsed) {
                    counts[parsed.level] = (counts[parsed.level] || 0) + 1;
                    parsedLogs.push(parsed);
                }
            });

            var cntAll = document.getElementById('log-cnt-all');
            var cntInfo = document.getElementById('log-cnt-info');
            var cntWarn = document.getElementById('log-cnt-warn');
            var cntCrit = document.getElementById('log-cnt-crit');
            var cntDebug = document.getElementById('log-cnt-debug');
            if (cntAll) cntAll.textContent = '(' + counts.ALL + ')';
            if (cntInfo) cntInfo.textContent = '(' + counts.INFO + ')';
            if (cntWarn) cntWarn.textContent = '(' + counts.WARN + ')';
            if (cntCrit) cntCrit.textContent = '(' + counts.CRITICAL + ')';
            if (cntDebug) cntDebug.textContent = '(' + counts.DEBUG + ')';

            var filtered = parsedLogs.filter(function(item) {
                if (logFilter === 'ALL') return true;
                return item.level === logFilter;
            });

            if (!filtered.length) {
                el.innerHTML = '<div class="text-muted p-2 text-center text-xs">Sin registros para el filtro <span class="font-bold text-theme">' + esc(logFilter) + '</span></div>';
                return;
            }

            el.innerHTML = filtered.map(function(item) {
                return '<div class="log-line">' +
                    '<span class="text-muted text-[9px] mono select-none">' + esc(item.timestamp) + '</span>' +
                    '<span class="log-lvl-pill ' + item.lvlClass + '">' + item.level.slice(0, 4) + '</span>' +
                    '<span class="flex-1 break-all ' + item.textClass + '">' + item.formattedMsg + '</span>' +
                '</div>';
            }).join('');

            if (logAutoScroll) {
                el.scrollTop = el.scrollHeight;
            }
        }

        function fetchLogs() {
            fetch(API+'/logs?lines=50').then(function(r){
                if(!r.ok)return;
                r.json().then(function(d){
                    lastRawLogs = d.lines || [];
                    renderLogs();
                });
            }).catch(function(){});
        }

        /* ===== POLLING ===== */
        function pollAll() {
            fetchState(); fetchLogs(); fetchOperationalCloses();
            var activeTab = document.querySelector('.tab-btn[active]');
            if (!activeTab) return;
            var t = activeTab.dataset.tab;
            if (t === 'terminal') fetchTerminalOverview();
            if (t === 'radar') { renderRadarHealthChart(); }
            if (t === 'trades') fetchTrades();
            if (t === 'config') fetchConfigEnv();
        }

        /* ===== INIT ===== */
        setInterval(function(){ document.getElementById('clock').textContent = new Date().toTimeString().slice(0,8); }, 1000);
        applyRadarDensity();

        // Restore active tab from LocalStorage if available
        var savedActiveTab = localStorage.getItem('sniper_active_tab');
        if (savedActiveTab) {
            var targetTabBtn = document.querySelector('.tab-btn[data-tab="' + savedActiveTab + '"]');
            if (targetTabBtn) {
                targetTabBtn.click();
            }
        }

        fetchState(); fetchLogs(); fetchTerminalOverview(); fetchOperationalCloses(); fetchTrades(); fetchConfigEnv();
        setInterval(pollAll, 5000);
        refreshIcons();
        window.addEventListener('DOMContentLoaded', function() {
            refreshIcons();
        });
        window.addEventListener('load', function() {
            refreshIcons();
        });
