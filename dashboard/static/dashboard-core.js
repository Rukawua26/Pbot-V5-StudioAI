        var API = '/api/v1'; var H = {};
        var tradeChartInstance = null, radarHealthChartInstance = null;
        var tradeFilter = 'all', radarFilter = 'all', lastRadar = [], lastRadarQuery = '';
        var cfgFilter = 'ALL', cfgSearchQuery = '', lastConfigData = [];
        var selectedRadarPairs = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'LINKUSDT'];
        var radarDensity = localStorage.getItem('sniper_radar_density') || 'compact';
        var collapsedConfigGroups = {};
        try {
            collapsedConfigGroups = JSON.parse(localStorage.getItem('sniper_collapsed_config_groups') || '{}');
        } catch(e) { collapsedConfigGroups = {}; }
        var favoritePairs = [];
        try {
            favoritePairs = JSON.parse(localStorage.getItem('sniper_favorite_pairs') || '["BTCUSDT","ETHUSDT","SOLUSDT"]');
        } catch(e) { favoritePairs = ['BTCUSDT','ETHUSDT','SOLUSDT']; }
        var radarColors = [
            { border: 'rgba(0,242,255,0.9)', bg: 'rgba(0,242,255,0.18)', chipCls: 'active' },
            { border: 'rgba(57,255,20,0.9)', bg: 'rgba(57,255,20,0.18)', chipCls: 'active-alt1' },
            { border: 'rgba(255,179,0,0.9)', bg: 'rgba(255,179,0,0.18)', chipCls: 'active-alt2' },
            { border: 'rgba(255,0,85,0.9)', bg: 'rgba(255,0,85,0.18)', chipCls: 'active-alt3' }
        ];

        function refreshIcons() {
            if (window.lucide && typeof window.lucide.createIcons === 'function') {
                try { window.lucide.createIcons(); } catch(err) { console.warn('Lucide notice:', err); }
            }
        }

        function setRadarDensity(mode) {
            radarDensity = mode;
            try { localStorage.setItem('sniper_radar_density', mode); } catch(e){}
            applyRadarDensity();
        }

        function applyRadarDensity() {
            var wrap = document.querySelector('.radar-table-wrap');
            if (wrap) {
                wrap.classList.remove('density-compact', 'density-spacious');
                wrap.classList.add('density-' + radarDensity);
            }
            var btnCompact = document.getElementById('radar-density-compact-btn');
            var btnSpacious = document.getElementById('radar-density-spacious-btn');
            if (btnCompact) btnCompact.classList.toggle('active', radarDensity === 'compact');
            if (btnSpacious) btnSpacious.classList.toggle('active', radarDensity === 'spacious');
        }

        function isFavorite(sym) {
            return favoritePairs.indexOf(sym) !== -1;
        }

        function toggleFavorite(sym, evt) {
            if (evt) { evt.stopPropagation(); }
            var idx = favoritePairs.indexOf(sym);
            if (idx === -1) {
                favoritePairs.push(sym);
                showToast('Par ' + sym.replace('USDT','') + ' añadido a Favoritos', 'success');
            } else {
                favoritePairs.splice(idx, 1);
                showToast('Par ' + sym.replace('USDT','') + ' eliminado de Favoritos', 'info');
            }
            try { localStorage.setItem('sniper_favorite_pairs', JSON.stringify(favoritePairs)); } catch(e){}
            updateFavoriteBadges();
            renderRadar(lastRadar);
        }

        function updateFavoriteBadges() {
            var cntEl = document.getElementById('radar-fav-count');
            if (cntEl) cntEl.textContent = favoritePairs.length;
            var bar = document.getElementById('radar-fav-chips-bar');
            var chips = document.getElementById('radar-fav-chips');
            if (bar && chips) {
                if (favoritePairs.length > 0) {
                    bar.classList.remove('hidden');
                    chips.innerHTML = favoritePairs.map(function(p){
                        return '<span class="fav-chip" onclick="searchFavoritePair(\''+esc(p)+'\')"><i data-lucide="star" class="w-3 h-3 text-amber-400 fill-amber-400/40 inline mr-1"></i>'+esc(p.replace('USDT',''))+'</span>';
                    }).join('');
                    refreshIcons();
                } else {
                    bar.classList.add('hidden');
                }
            }
        }

        function searchFavoritePair(sym) {
            var inp = document.getElementById('radar-search-input');
            if (inp) {
                inp.value = sym.replace('USDT','');
                handleRadarSearch(sym.replace('USDT',''));
            }
        }

        function showToast(msg, type) {
            var cont = document.getElementById('toast-container');
            if (!cont) return;
            var toast = document.createElement('div');
            var cardCls = type === 'critical' ? 'toast-crit' : type === 'warn' ? 'toast-warn' : type === 'success' ? 'toast-success' : 'toast-info';
            var iconHtml = type === 'critical' ? '<span class="text-rose-400 font-bold text-sm">🚨</span>' :
                           type === 'warn' ? '<span class="text-amber-400 font-bold text-sm">⚠️</span>' :
                           type === 'success' ? '<span class="text-emerald-400 font-bold text-sm">✅</span>' :
                           '<span class="text-cyan-400 font-bold text-sm">ℹ️</span>';
            toast.className = 'toast-card ' + cardCls;
            toast.innerHTML = '<div class="flex items-start gap-2.5">' + iconHtml + '<div><p class="text-xs font-bold leading-snug">'+esc(msg)+'</p><span class="text-[9px] text-muted mono">'+new Date().toLocaleTimeString()+'</span></div></div><button onclick="this.parentElement.remove()" class="text-muted hover:text-white mono text-xs px-1">✕</button>';
            cont.appendChild(toast);
            setTimeout(function(){
                toast.classList.add('toast-hide');
                setTimeout(function(){ if(toast.parentElement) toast.remove(); }, 250);
            }, 6000);
        }

        function setSpinner(tabId, show) {
            var sp = document.getElementById(tabId + '-spinner');
            if (sp) {
                sp.classList.toggle('hidden', !show);
            }
        }

        /* ===== TABS NAVIGATION ===== */
        document.querySelectorAll('.tab-btn').forEach(function(b) {
            b.addEventListener('click', function() {
                document.querySelectorAll('.tab-btn').forEach(function(x) { x.removeAttribute('active'); });
                document.querySelectorAll('.tab-pane').forEach(function(x) { x.removeAttribute('active'); });
                b.setAttribute('active', '');
                var tabKey = b.dataset.tab;
                try {
                    localStorage.setItem('sniper_active_tab', tabKey);
                } catch(e){}
                var pane = document.querySelector('[data-pane="' + tabKey + '"]');
                if (pane) pane.setAttribute('active', '');
                
                if (tabKey === 'terminal') { fetchState(); fetchTerminalOverview(); }
                if (tabKey === 'radar') { renderRadarHealthChart(); }
                if (tabKey === 'cockpit') { refreshCockpitLive(); }
                if (tabKey === 'trades') { if (!tradeChartInstance) fetchTrades(); }
                if (tabKey === 'config') fetchConfigEnv();

                refreshIcons();
            });
        });

        /* ===== COMMANDS ===== */
        function sendCmd(a) {
            return controlRequest(API + '/command', {method:'POST', body:JSON.stringify({action:a})})
            .then(function(response) {
                if (!response) return false;
                fetchState();
                return true;
            });
        }

        /* ===== MASTER CONTROL & ACTION MODALS ===== */
        var currentTradeToClose = null;
        var _positionsFilter = 'all';
        var _lastActiveTrades = [];
        var _lastShadowTrades = [];
        var _lastAllPositions = [];

        function getControlHeaders() {
            var headers = { 'Content-Type': 'application/json' };
            var k = localStorage.getItem('sniper_control_key') || localStorage.getItem('sniper_api_key');
            if (k) {
                headers['X-Control-API-Key'] = k;
                headers['X-API-Key'] = k;
            }
            return headers;
        }

        // Retry only an explicit authentication rejection, never an ambiguous failure.
        async function controlRequest(url, options) {
            options = Object.assign({}, options, {headers: getControlHeaders()});
            try {
                var response = await fetch(url, options);
                if (response.status === 401) {
                    var key = window.prompt('Clave de control del dashboard:');
                    if (!key || !key.trim()) throw new Error('Autorización cancelada');
                    localStorage.setItem('sniper_control_key', key);
                    options.headers = getControlHeaders();
                    response = await fetch(url, options);
                }
                if (!response.ok) throw new Error('HTTP ' + response.status);
                return response;
            } catch (error) {
                showToast('Solicitud de control fallida: ' + error.message, 'critical');
                return null;
            }
        }

        function switchTab(tabName) {
            var b = document.querySelector('.tab-btn[data-tab="' + tabName + '"]');
            if (b) b.click();
        }

        function closeModal(modalId) {
            var m = document.getElementById(modalId);
            if (m) m.classList.remove('open');
        }

        function openPanicModal() {
            var m = document.getElementById('panic-modal');
            if (m) m.classList.add('open');
        }

        function executeConfirmedPanic() {
            closeModal('panic-modal');
            sendCmd('/panic').then(function(queued) {
                if (queued) showToast('🚨 Solicitud de pánico encolada', 'critical');
            });
        }

        function openRebaseModal() {
            var m = document.getElementById('rebase-modal');
            if (m) m.classList.add('open');
        }

        function executeConfirmedRebase() {
            closeModal('rebase-modal');
            sendCmd('/rebase_capital').then(function(queued) {
                if (queued) showToast('🔄 Recalibración de base de capital encolada', 'success');
            });
        }

        function openCloseTradeModal(idx) {
            var trade = _lastAllPositions[idx];
            if (!trade) return;
            currentTradeToClose = trade;
            var symEl = document.getElementById('modal-close-symbol');
            var sideEl = document.getElementById('modal-close-side');
            var entEl = document.getElementById('modal-close-entry');
            var prcEl = document.getElementById('modal-close-price');
            var pnlEl = document.getElementById('modal-close-pnl');

            if (symEl) symEl.textContent = trade.symbol;
            if (sideEl) {
                var isBuy = (trade.side === 'BUY' || trade.side === 'LONG');
                sideEl.innerHTML = '<span class="' + (isBuy ? 'text-emerald-400' : 'text-rose-400') + '">' +
                    esc(trade.side) + '</span> <span class="text-muted text-[10px]">(' + (trade.is_shadow ? 'SHADOW' : 'REAL/PAPER') + ')</span>';
            }
            if (entEl) entEl.textContent = '$' + Number(trade.entry_price || 0).toFixed(trade.entry_price < 1 ? 4 : 2);
            if (prcEl) prcEl.textContent = '$' + Number(trade.current_price || trade.entry_price || 0).toFixed(trade.current_price < 1 ? 4 : 2);
            if (pnlEl) {
                var pn = Number(trade.pnl_pct || 0);
                var pnu = Number(trade.pnl_usd || 0);
                pnlEl.className = 'font-black text-sm ' + (pn >= 0 ? 'text-emerald-400' : 'text-rose-400');
                pnlEl.textContent = fmtP(pn) + ' (' + fm$(pnu) + ')';
            }

            var m = document.getElementById('close-trade-modal');
            if (m) m.classList.add('open');
        }

        function executeConfirmedClose() {
            if (!currentTradeToClose) return;
            var sym = currentTradeToClose.symbol;
            closeModal('close-trade-modal');
            closeTrade(sym);
        }

        function closeTrade(symbol) {
            if (!symbol) return;
            var sym = symbol.trim().toUpperCase();
            controlRequest(API + '/trade/close', {
                method: 'POST',
                body: JSON.stringify({ symbol: sym })
            }).then(function(response) {
                if (!response) return;
                showToast('Orden de cierre encolada para ' + sym, 'success');
                setTimeout(fetchState, 500);
            });
        }

        function breakevenTrade(symbol) {
            if (!symbol) return;
            var sym = symbol.trim().toUpperCase();
            controlRequest(API + '/trade/breakeven', {
                method: 'POST',
                body: JSON.stringify({ symbol: sym })
            }).then(function(response) {
                if (!response) return;
                showToast('Comando Break-Even encolado para ' + sym, 'success');
                setTimeout(fetchState, 500);
            });
        }

        function filterPositionsView(f) {
            _positionsFilter = f;
            ['all', 'real', 'shadow'].forEach(function(k) {
                var btn = document.getElementById('filter-pos-' + k);
                if (btn) {
                    if (k === f) btn.classList.add('active');
                    else btn.classList.remove('active');
                }
            });
            renderActivePositions(_lastActiveTrades, _lastShadowTrades);
        }

        function renderActivePositions(activeTrades, shadowTrades) {
            _lastActiveTrades = activeTrades || [];
            _lastShadowTrades = shadowTrades || [];

            var act = _lastActiveTrades.map(function(t){ var x = Object.assign({}, t); x.is_shadow = false; return x; });
            var shd = _lastShadowTrades.map(function(t){ var x = Object.assign({}, t); x.is_shadow = true; return x; });
            _lastAllPositions = act.concat(shd);

            var cntReal = act.length;
            var cntShadow = shd.length;
            var cntAll = _lastAllPositions.length;

            var elTotal = document.getElementById('ops-total-trades-cnt');
            var elFilterAll = document.getElementById('ops-filter-cnt-all');
            var elFilterReal = document.getElementById('ops-filter-cnt-real');
            var elFilterShadow = document.getElementById('ops-filter-cnt-shadow');
            if (elTotal) elTotal.textContent = cntAll;
            if (elFilterAll) elFilterAll.textContent = cntAll;
            if (elFilterReal) elFilterReal.textContent = cntReal;
            if (elFilterShadow) elFilterShadow.textContent = cntShadow;

            // Compute floating totals and margin
            var totalMargin = 0;
            var totalFloatingUsd = 0;
            _lastAllPositions.forEach(function(t) {
                var lev = Number(t.leverage || 10);
                var sz = Number(t.size || t.amount || 0);
                var en = Number(t.entry_price || 0);
                var notional = sz > 50 ? sz : (sz * en);
                totalMargin += (lev > 0 ? notional / lev : notional);
                totalFloatingUsd += Number(t.pnl_usd || 0);
            });

            var elMargin = document.getElementById('ops-margin-in-use');
            if (elMargin) elMargin.textContent = '$' + totalMargin.toFixed(2);

            var elFpnl = document.getElementById('ops-floating-pnl');
            if (elFpnl) {
                elFpnl.textContent = (totalFloatingUsd >= 0 ? '+' : '') + '$' + totalFloatingUsd.toFixed(2);
                elFpnl.className = 'font-bold ' + (totalFloatingUsd >= 0 ? 'text-emerald-400' : 'text-rose-400');
            }

            var displayed = _lastAllPositions.filter(function(t) {
                if (_positionsFilter === 'real') return !t.is_shadow;
                if (_positionsFilter === 'shadow') return t.is_shadow;
                return true;
            });

            var grid = document.getElementById('active-positions-grid');
            if (!grid) return;

            if (!displayed.length) {
                grid.innerHTML = '<div class="p-8 text-center bg-inset rounded-xl border border-theme text-muted text-xs flex flex-col items-center justify-center space-y-2">' +
                    '<i data-lucide="inbox" class="w-8 h-8 text-slate-600"></i>' +
                    '<p class="font-bold text-slate-400 text-sm">Sin posiciones abiertas (' + esc(_positionsFilter.toUpperCase()) + ')</p>' +
                    '<p class="text-[11px] text-slate-500 max-w-md">El motor de escaneo está analizando los 30 pares de futuros en segundo plano buscando setups de alta probabilidad (RRR &ge; 1.8).</p>' +
                    '<button onclick="sendCmd(\'/scan\')" class="mt-2 btn-ctrl text-xs px-3 py-1 flex items-center gap-1 cursor-pointer">' +
                    '<i data-lucide="zap" class="w-3.5 h-3.5 text-amber-400"></i> Disparar Escaneo Inmediato' +
                    '</button>' +
                    '</div>';
                refreshIcons();
                return;
            }

            grid.innerHTML = displayed.map(function(t) {
                var sym = esc(t.symbol);
                var isBuy = (t.side === 'BUY' || t.side === 'LONG');
                var sideCls = isBuy ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' : 'bg-rose-500/15 text-rose-300 border-rose-500/30';
                var modeBadge = t.is_shadow ? '<span class="px-1.5 py-0.2 rounded text-[9px] font-extrabold bg-purple-500/20 text-purple-300 border border-purple-500/30">SHADOW</span>' :
                    '<span class="px-1.5 py-0.2 rounded text-[9px] font-extrabold bg-cyan-500/20 text-cyan-300 border border-cyan-500/30">LIVE</span>';

                var en = Number(t.entry_price || 0);
                var cp = Number(t.current_price || en);
                var sl = Number(t.sl || 0);
                var tp = Number(t.tp || 0);
                var pnlPct = Number(t.pnl_pct || 0);
                var pnlUsd = Number(t.pnl_usd || 0);
                var lev = Number(t.leverage || 10);
                var sz = Number(t.size || t.amount || 0);
                var dur = t.duration_s != null ? (Math.floor(t.duration_s / 60) + 'm ' + (t.duration_s % 60) + 's') : '--';

                var peak = Number(t.peak_pnl || Math.max(pnlPct, 0));
                var mae = Math.min(pnlPct < 0 ? pnlPct : 0, -0.01);
                var mfe = Math.max(peak, pnlPct, 0.01);
                var totalRange = mfe - mae;
                var currentPosPct = Math.max(0, Math.min(100, ((pnlPct - mae) / totalRange) * 100));

                var globalIdx = _lastAllPositions.indexOf(t);

                return '<div class="p-3.5 rounded-xl border border-theme bg-slate-900/90 shadow-md hover:border-cyan-500/40 transition-all space-y-2.5">' +
                    '<div class="flex flex-wrap items-center justify-between gap-2">' +
                    '<div class="flex items-center gap-2">' +
                    '<span class="font-black text-sm mono text-white">' + sym + '</span>' +
                    '<span class="px-2 py-0.5 rounded text-[10px] font-black border ' + sideCls + '">' + (isBuy ? '▲ LONG' : '▼ SHORT') + '</span>' +
                    modeBadge +
                    '<span class="text-[9.5px] mono text-slate-400 font-bold">' + lev + 'x</span>' +
                    '</div>' +
                    '<div class="flex items-center gap-2 text-xs mono">' +
                    '<span class="text-[10px] text-muted">Duración: <b class="text-slate-300">' + dur + '</b></span>' +
                    '<div class="text-right">' +
                    '<span class="font-black text-sm ' + (pnlPct >= 0 ? 'text-emerald-400' : 'text-rose-400') + '">' + fmtP(pnlPct) + '</span>' +
                    '<span class="text-[10px] text-slate-400 ml-1.5">(' + fm$(pnlUsd) + ')</span>' +
                    '</div>' +
                    '</div>' +
                    '</div>' +

                    '<div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[10.5px] mono bg-black/25 p-2 rounded-lg border border-white/5">' +
                    '<div><span class="text-muted block text-[9px] uppercase">Entrada</span><span class="text-slate-200 font-bold">$' + (en < 1 ? en.toFixed(4) : en.toFixed(2)) + '</span></div>' +
                    '<div><span class="text-muted block text-[9px] uppercase">Precio Actual</span><span class="text-white font-bold">$' + (cp < 1 ? cp.toFixed(4) : cp.toFixed(2)) + '</span></div>' +
                    '<div><span class="text-muted block text-[9px] uppercase">Hard SL</span><span class="text-rose-400 font-bold">' + (sl ? '$' + (sl < 1 ? sl.toFixed(4) : sl.toFixed(2)) : 'NO SL') + '</span></div>' +
                    '<div><span class="text-muted block text-[9px] uppercase">Take Profit</span><span class="text-emerald-400 font-bold">' + (tp ? '$' + (tp < 1 ? tp.toFixed(4) : tp.toFixed(2)) : 'TRAIL') + '</span></div>' +
                    '</div>' +

                    '<div class="space-y-1">' +
                    '<div class="flex items-center justify-between text-[9px] mono text-muted">' +
                    '<span class="text-rose-400">MAE (Drawdown): ' + mae.toFixed(2) + '%</span>' +
                    '<span class="text-cyan-300 font-bold">Excursión Operativa</span>' +
                    '<span class="text-emerald-400">MFE (Peak): +' + mfe.toFixed(2) + '%</span>' +
                    '</div>' +
                    '<div class="w-full h-1.5 bg-slate-800 rounded-full overflow-hidden relative">' +
                    '<div class="h-full bg-gradient-to-r from-rose-500 via-amber-400 to-emerald-500 rounded-full" style="width: 100%;"></div>' +
                    '<div class="absolute top-0 bottom-0 w-2 bg-white rounded-full shadow-md -ml-1" style="left: ' + currentPosPct + '%;"></div>' +
                    '</div>' +
                    '</div>' +

                    '<div class="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-white/5">' +
                    '<div class="flex items-center gap-1.5">' +
                    '<span class="text-[9.5px] text-muted mono">Sizing: <b class="text-slate-300">$' + sz.toFixed(0) + '</b></span>' +
                    (t.confidence ? '<span class="px-1.5 py-0.2 rounded text-[9px] mono bg-cyan-500/10 text-cyan-300 border border-cyan-500/20">' + Number(t.confidence).toFixed(0) + '% conv</span>' : '') +
                    '</div>' +
                    '<div class="flex items-center gap-2">' +
                    '<button onclick="breakevenTrade(\'' + sym + '\')" class="btn-ctrl text-[10.5px] px-2.5 py-1 flex items-center gap-1 cursor-pointer hover:border-amber-400 hover:text-amber-300" title="Mover Stop Loss al precio de entrada">' +
                    '<i data-lucide="shield-check" class="w-3.5 h-3.5 text-amber-400"></i> Break-Even' +
                    '</button>' +
                    '<button onclick="openCloseTradeModal(' + globalIdx + ')" class="btn-danger text-[10.5px] px-2.5 py-1 flex items-center gap-1 cursor-pointer font-bold" title="Cerrar posición al precio actual">' +
                    '<i data-lucide="x-circle" class="w-3.5 h-3.5"></i> Cerrar Posición' +
                    '</button>' +
                    '</div>' +
                    '</div>' +
                    '</div>';
            }).join('');

            refreshIcons();
        }

        function renderQuickRadar(radarList) {
            var elCnt = document.getElementById('quick-radar-cnt');
            if (elCnt) elCnt.textContent = radarList ? radarList.length : 0;

            var tbody = document.getElementById('quick-radar-body');
            if (!tbody) return;

            if (!radarList || !radarList.length) {
                tbody.innerHTML = '<tr><td colspan="7" class="py-6 text-center text-muted text-[11px] italic">' +
                    'Escaneando pares de futuros Binance en segundo plano...' +
                    '</td></tr>';
                return;
            }

            var topItems = radarList.slice(0, 10);
            tbody.innerHTML = topItems.map(function(item) {
                var sym = esc(item.symbol || '');
                var prc = Number(item.price || 0);
                var meta = radarMeta(item);
                var dist = item.dist != null ? (Number(item.dist).toFixed(2) + '%') : '--';
                var rrr = item.rrr != null ? (Number(item.rrr).toFixed(2) + ' : 1') : '--';
                var adxStr = item.adx != null ? ('ADX ' + Number(item.adx).toFixed(1)) : 'ADX --';
                var volStr = item.volume != null ? ('Vol ' + Number(item.volume).toFixed(1) + 'x') : '';

                var tagCls = meta.category === 'pass' ? 'badge-green' : meta.near ? 'badge-yellow' : 'badge-gray';

                return '<tr class="hover:bg-white/[0.02] transition-colors">' +
                    '<td class="py-2 px-2 font-bold text-white flex items-center gap-1.5">' +
                    '<i data-lucide="trending-up" class="w-3.5 h-3.5 text-cyan-400"></i>' +
                    sym +
                    '</td>' +
                    '<td class="py-2 px-2 font-bold text-slate-200">$' + (prc < 1 ? prc.toFixed(4) : prc.toFixed(2)) + '</td>' +
                    '<td class="py-2 px-2 text-slate-400">' + dist + '</td>' +
                    '<td class="py-2 px-2 text-slate-400">' + adxStr + ' ' + volStr + '</td>' +
                    '<td class="py-2 px-2 font-bold text-amber-400">' + rrr + '</td>' +
                    '<td class="py-2 px-2">' +
                    '<span class="badge ' + tagCls + '">' + esc(meta.label) + '</span>' +
                    '<span class="text-[9px] text-muted block truncate max-w-[180px]">' + esc(meta.detail) + '</span>' +
                    '</td>' +
                    '<td class="py-2 px-2 text-right">' +
                    '<button onclick="sendCmd(\'/scan\'); showToast(\'Re-evaluando ' + sym + '\', \'info\');" class="btn-ctrl text-[10px] px-2 py-0.5 cursor-pointer hover:text-cyan-300">' +
                    '⚡ Evaluar' +
                    '</button>' +
                    '</td>' +
                    '</tr>';
            }).join('');

            refreshIcons();
        }

        /* ===== THEME ===== */
        function toggleTheme() {
            var h=document.documentElement, c=h.getAttribute('data-theme')||'dark', n=c==='dark'?'light':'dark';
            h.setAttribute('data-theme',n); localStorage.setItem('sniper-theme',n);
            var btn = document.getElementById('theme-btn');
            if (btn) {
                btn.innerHTML = n === 'dark' ? '<i data-lucide="moon" class="w-4 h-4 text-theme"></i>' : '<i data-lucide="sun" class="w-4 h-4 text-theme"></i>';
                refreshIcons();
            }
            tradeChartInstance=null; radarHealthChartInstance=null;
            renderRadarHealthChart();
        }

        /* ===== UTILS ===== */
        function fmtTs(t) { if(!t)return'-'; try{return new Date(t).toLocaleString('es',{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}catch(e){return String(t).slice(0,16)} }
        function fmtP(v) { var n=Number(v); return (n>=0?'+':'')+n.toFixed(2)+'%'; }
        function fm$(v) { var n=Number(v); return (n>=0?'+':'')+'$'+n.toFixed(2); }
        function pc(v) { var n=Number(v); return n>0?'glow-green':n<0?'glow-red':''; }
        function esc(v) { return String(v == null ? '' : v).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];}); }
        function highlightMatch(text, query) {
            var safeText = esc(text);
            if (!query) return safeText;
            var q = String(query).trim();
            if (!q) return safeText;
            var escapedQ = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
            try {
                var regex = new RegExp('(' + escapedQ + ')', 'gi');
                return safeText.replace(regex, '<span class="search-highlight">$1</span>');
            } catch(e) {
                return safeText;
            }
        }

        /* ===== EXPORT LOGS JSON ===== */
        function exportLogsJSON() {
            fetch(API + '/logs?lines=100').then(function(r) {
                if (!r.ok) throw new Error('Error al consultar /logs');
                return r.json();
            }).then(function(data) {
                var lines = data.lines || [];
                var now = new Date().toISOString();
                var stateObj = {
                    mode: document.getElementById('mode-display') ? document.getElementById('mode-display').textContent : '—',
                    balance: document.getElementById('balance-display') ? document.getElementById('balance-display').textContent : '$0.00',
                    daily_pnl: document.getElementById('pnl-display') ? document.getElementById('pnl-display').textContent : '0.00%',
                    status: document.getElementById('status-label') ? document.getElementById('status-label').textContent : 'Activo'
                };
                var exportData = {
                    app: 'Sniper AI Futures Bot',
                    version: 'v118-PRO',
                    exported_at: now,
                    lines_count: lines.length,
                    system_state: stateObj,
                    logs: lines.map(function(line, idx) {
                        var level = line.indexOf('ERROR') !== -1 || line.indexOf('HALT') !== -1 ? 'ERROR' : line.indexOf('WARN') !== -1 ? 'WARN' : line.indexOf('OK') !== -1 || line.indexOf('active') !== -1 ? 'INFO' : 'DEBUG';
                        return {
                            id: idx + 1,
                            level: level,
                            message: line
                        };
                    })
                };
                var jsonStr = JSON.stringify(exportData, null, 2);
                var blob = new Blob([jsonStr], { type: 'application/json;charset=utf-8;' });
                var url = URL.createObjectURL(blob);
                var a = document.createElement('a');
                var dateStr = now.slice(0, 19).replace(/[:T]/g, '-');
                a.href = url;
                a.download = 'sniper_system_logs_' + dateStr + '.json';
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(url);
                showToast('Logs del sistema exportados a JSON', 'success');
            }).catch(function(err) {
                console.error('Error exportando logs:', err);
                var el = document.getElementById('mini-log');
                var domLines = el ? Array.from(el.children).map(function(c){ return c.textContent; }) : [];
                if (!domLines.length) {
                    alert('No hay logs disponibles para exportar.');
                    return;
                }
                var exportData = {
                    app: 'Sniper AI Futures Bot',
                    version: 'v118-PRO',
                    exported_at: new Date().toISOString(),
                    lines_count: domLines.length,
                    logs: domLines
                };
                var jsonStr = JSON.stringify(exportData, null, 2);
                var blob = new Blob([jsonStr], { type: 'application/json;charset=utf-8;' });
                var url = URL.createObjectURL(blob);
                var a = document.createElement('a');
                a.href = url;
                a.download = 'sniper_system_logs_' + new Date().toISOString().slice(0,10) + '.json';
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(url);
                showToast('Logs del sistema exportados a JSON', 'success');
            });
        }

        // S8: el panel terminal ya no pide /terminal/overview (ni velas, blotters,
        // latencia o heatmap: esas vistas se retiraron). La nota declara el alcance
        // real del panel en vez de pedir una ruta que no existe.
        function fetchTerminalOverview() {
            var note = document.getElementById('terminal-data-note');
            if (note) note.classList.remove('hidden');
        }

        /* ===== TRIPLE TIMEFRAME (3-TF) COCKPIT ENGINE ===== */
        var activeCockpitSymbol = 'BTC/USDT';
        var cockpitCache = {};

        function loadCockpitPair(symbol) {
            if (!symbol) return;
            activeCockpitSymbol = symbol.toUpperCase().replace('-', '/');
            var sel = document.getElementById('cockpit-pair-select');
            if (sel) sel.value = activeCockpitSymbol;
            var tag = document.getElementById('cockpit-selected-symbol');
            if (tag) tag.textContent = activeCockpitSymbol;
            refreshCockpitLive();
        }

        function refreshCockpitLive() {
            var symbol = activeCockpitSymbol || 'BTC/USDT';
            var clean = symbol.replace('/', '-');
            fetch(API + '/ttf_candles/' + encodeURIComponent(clean), { headers: getControlHeaders() })
                .then(function(res) {
                    if (!res.ok) throw new Error('HTTP ' + res.status);
                    return res.json();
                })
                .then(function(data) {
                    if (!data || !data.symbol) return;
                    cockpitCache[symbol] = data;
                    renderCockpitData(data);
                })
                .catch(function(err) {
                    console.warn('⚠️ Error fetching 3-TF candles:', err);
                });
        }

        function renderCockpitData(data) {
            if (!data) return;
            
            // 1. Update Badges
            var b1h = document.getElementById('cockpit-badge-1h');
            var r1h = document.getElementById('cockpit-reason-1h');
            if (b1h && data.bias_1h) {
                var b = data.bias_1h.bias || 'NEUTRAL';
                b1h.textContent = b;
                b1h.className = 'text-[10px] font-black mono px-1.5 py-0.5 rounded border ' +
                    (b === 'BUY' ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' :
                     b === 'SELL' ? 'bg-rose-500/20 text-rose-400 border-rose-500/30' :
                     'bg-slate-500/20 text-slate-400 border-slate-500/30');
                if (r1h) r1h.textContent = data.bias_1h.reason || '--';
            }

            var b5m = document.getElementById('cockpit-badge-5m');
            var r5m = document.getElementById('cockpit-reason-5m');
            if (b5m && data.structure_5m) {
                var v = data.structure_5m.valid_setup;
                b5m.textContent = v ? 'VALID SETUP' : 'WAITING';
                b5m.className = 'text-[10px] font-black mono px-1.5 py-0.5 rounded border ' +
                    (v ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' : 'bg-slate-500/20 text-slate-400 border-slate-500/30');
                if (r5m) r5m.textContent = data.structure_5m.reason || '--';
            }

            var b1m = document.getElementById('cockpit-badge-1m');
            var r1m = document.getElementById('cockpit-reason-1m');
            if (b1m && data.trigger_1m) {
                var t = data.trigger_1m.triggered;
                b1m.textContent = t ? 'READY (' + (data.trigger_1m.side || 'BUY') + ')' : 'WAITING';
                b1m.className = 'text-[10px] font-black mono px-1.5 py-0.5 rounded border ' +
                    (t ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30' : 'bg-slate-500/20 text-slate-400 border-slate-500/30');
                if (r1m) r1m.textContent = data.trigger_1m.reason || '--';
            }

            // Verdict Tag
            var vTag = document.getElementById('cockpit-verdict-tag');
            var vExp = document.getElementById('cockpit-verdict-explain');
            if (vTag && data.bias_1h && data.structure_5m && data.trigger_1m) {
                var isReady = data.bias_1h.bias !== 'NEUTRAL' && data.structure_5m.valid_setup && data.trigger_1m.triggered;
                if (isReady) {
                    vTag.textContent = 'EJECUTABLE (' + data.trigger_1m.side + ')';
                    vTag.className = 'text-[10px] font-black mono px-1.5 py-0.5 rounded bg-emerald-500/30 text-emerald-300 border border-emerald-400/40';
                    if (vExp) vExp.textContent = '3 Marcos Alineados → Orden Disparada';
                } else {
                    vTag.textContent = 'EN ESPERA (NEUTRAL)';
                    vTag.className = 'text-[10px] font-black mono px-1.5 py-0.5 rounded bg-slate-500/30 text-slate-300 border border-slate-400/40';
                    if (vExp) vExp.textContent = data.trigger_1m.reason || data.structure_5m.reason || data.bias_1h.reason;
                }
            }

            // 2. Render Canvas Charts with delayed redraw for smooth layout transition
            function redrawAll() {
                drawSingleCockpitCanvas('cockpitCanvas1H', data.candles_1h, { emaColor: '#eab308' });
                drawSingleCockpitCanvas('cockpitCanvas5M', data.candles_5m, { emaColor: '#06b6d4' });
                drawSingleCockpitCanvas('cockpitCanvas1M', data.candles_1m, { emaColor: '#10b981', drawAntiChasingBand: true });
            }
            redrawAll();
            setTimeout(redrawAll, 50);
            setTimeout(redrawAll, 150);
        }

        function drawSingleCockpitCanvas(canvasId, candles, options) {
            var canvas = document.getElementById(canvasId);
            if (!canvas || !candles || !candles.length) return;

            var dpr = window.devicePixelRatio || 1;
            var rect = canvas.getBoundingClientRect();
            var width = rect.width > 0 ? rect.width : (canvas.parentElement ? canvas.parentElement.clientWidth : 300);
            var height = rect.height > 0 ? rect.height : (canvas.parentElement ? canvas.parentElement.clientHeight : 220);
            if (width <= 0) width = 300;
            if (height <= 0) height = 220;

            canvas.width = width * dpr;
            canvas.height = height * dpr;

            var ctx = canvas.getContext('2d');
            ctx.scale(dpr, dpr);

            var w = width;
            var h = height;
            var topPadding = 12;
            var bottomPadding = 18;
            var rightPadding = 45;
            var chartH = h - topPadding - bottomPadding;

            ctx.clearRect(0, 0, w, h);

            var minPrice = Infinity;
            var maxPrice = -Infinity;

            candles.forEach(function(c) {
                if (c.low < minPrice) minPrice = c.low;
                if (c.high > maxPrice) maxPrice = c.high;
                if (c.ema50 && c.ema50 < minPrice) minPrice = c.ema50;
                if (c.ema50 && c.ema50 > maxPrice) maxPrice = c.ema50;
            });

            var priceRange = (maxPrice - minPrice) || 1;
            var pricePadding = priceRange * 0.05;
            minPrice -= pricePadding;
            maxPrice += pricePadding;
            priceRange = maxPrice - minPrice;

            function getY(p) {
                return topPadding + chartH - ((p - minPrice) / priceRange) * chartH;
            }

            var numCandles = candles.length;
            var plotWidth = w - rightPadding - 5;
            var candleGap = plotWidth / numCandles;
            var bodyWidth = Math.max(2, candleGap * 0.65);

            // Grid lines
            ctx.lineWidth = 1;
            ctx.strokeStyle = 'rgba(255, 255, 255, 0.04)';
            for (var i = 0; i <= 4; i++) {
                var pVal = minPrice + (priceRange / 4) * i;
                var py = getY(pVal);
                ctx.beginPath();
                ctx.moveTo(5, py);
                ctx.lineTo(w - rightPadding, py);
                ctx.stroke();

                ctx.fillStyle = '#64748b';
                ctx.font = '8.5px monospace';
                ctx.textAlign = 'left';
                ctx.fillText(pVal.toFixed(1), w - rightPadding + 4, py + 3);
            }

            // Anti-Chasing Corridor on 1M
            if (options && options.drawAntiChasingBand) {
                var lastCandle = candles[candles.length - 1];
                var lastEma = lastCandle.ema50 || lastCandle.close;
                var upperY = getY(lastEma * 1.006);
                var lowerY = getY(lastEma * 0.994);
                ctx.fillStyle = 'rgba(16, 185, 129, 0.07)';
                ctx.fillRect(5, upperY, plotWidth, Math.abs(lowerY - upperY));
                ctx.strokeStyle = 'rgba(16, 185, 129, 0.25)';
                ctx.setLineDash([2, 2]);
                ctx.strokeRect(5, upperY, plotWidth, Math.abs(lowerY - upperY));
                ctx.setLineDash([]);
            }

            // Candlesticks
            candles.forEach(function(c, idx) {
                var cx = 5 + idx * candleGap + candleGap / 2;
                var isBull = c.close >= c.open;
                var color = isBull ? '#10b981' : '#f43f5e';

                // Wicks
                ctx.strokeStyle = color;
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(cx, getY(c.high));
                ctx.lineTo(cx, getY(c.low));
                ctx.stroke();

                // Body
                var bodyTop = getY(Math.max(c.open, c.close));
                var bodyBot = getY(Math.min(c.open, c.close));
                var bHeight = Math.max(1.5, bodyBot - bodyTop);

                ctx.fillStyle = color;
                ctx.fillRect(cx - bodyWidth / 2, bodyTop, bodyWidth, bHeight);
            });

            // EMA 50
            var emaColor = (options && options.emaColor) || '#eab308';
            ctx.lineWidth = 1.8;
            ctx.strokeStyle = emaColor;
            ctx.beginPath();
            var started = false;
            candles.forEach(function(c, idx) {
                if (!c.ema50) return;
                var cx = 5 + idx * candleGap + candleGap / 2;
                var cy = getY(c.ema50);
                if (!started) { ctx.moveTo(cx, cy); started = true; }
                else { ctx.lineTo(cx, cy); }
            });
            if (started) ctx.stroke();
        }

        /* ===== SIDEBAR: STATE ===== */
        function fetchState() {
            fetch(API+'/state').then(function(r){if(!r.ok){if(typeof renderOperationalView==='function')renderOperationalView(null);return;}r.json().then(function(s){
                var m=s.mode||'', mLabel=m||'—', e=document.getElementById('mode-display');
                e.textContent=mLabel; e.className='text-xs px-2 py-0.5 rounded font-bold mono '+(m==='REAL'?'bg-rose-500/20 text-rose-400 border border-rose-500/30':'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30');
                document.getElementById('mode-label').textContent=mLabel;
                document.getElementById('balance-display').textContent='$'+(s.balance||0).toFixed(2);
                
                var p=s.daily_pnl_pct||0, pe=document.getElementById('pnl-display'), pBox=document.getElementById('pnl-box');
                if (window._lastDailyPnl != null && p > window._lastDailyPnl) {
                    // Positive gain: trigger flash animation
                    pe.classList.remove('pnl-flash-green');
                    if (pBox) pBox.classList.remove('pnl-box-flash');
                    void pe.offsetWidth; // Force reflow
                    pe.classList.add('pnl-flash-green');
                    if (pBox) pBox.classList.add('pnl-box-flash');
                }
                window._lastDailyPnl = p;
                pe.textContent=(p>=0?'+':'')+p.toFixed(2)+'%';
                pe.className=(p>=0?'glow-green':'glow-red') + (pe.classList.contains('pnl-flash-green') ? ' pnl-flash-green' : '');
                
                var ps=s.is_paused, h=s.halt_system_active, st='<span class="text-emerald-400 font-bold">ACTIVO</span>';
                if(h) st='<span class="text-rose-400 font-bold">HALT</span>';
                else if(ps) st='<span class="text-amber-400 font-bold">PAUSADO</span>';
                document.getElementById('status-label').innerHTML=st;
                document.getElementById('real-count').textContent=s.active_trades_count||0;
                document.getElementById('shadow-count').textContent=s.shadow_trades_count||0;
                document.getElementById('scanner-pairs').textContent=s.scanner_pairs||0;
                var t=s.telemetry||{};
                document.getElementById('shadow-wr').textContent=(t.shadow_win_rate||0).toFixed(1)+'%';
                var opsModeBadge = document.getElementById('live-ops-mode-badge');
                if (opsModeBadge) {
                    opsModeBadge.textContent = m ? m + ' LIVE' : 'MODO SIN DATO';
                    opsModeBadge.className = 'px-2 py-0.5 rounded text-[9px] font-extrabold ' + (m==='REAL' ? 'bg-rose-500/20 text-rose-300 border border-rose-500/40' : 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40');
                }
                var cfgMode = document.getElementById('cfg-stat-mode');
                if (cfgMode) cfgMode.textContent = m ? m + ' LIVE' : '—';
                // Unica fuente real de precios por simbolo: el propio snapshot.
                var statePrices = {};
                (s.active_trades||[]).concat(s.shadow_trades||[]).forEach(function(trade){
                    var price = Number(trade && trade.current_price);
                    if (trade && trade.symbol && price > 0) statePrices[trade.symbol] = price;
                });
                if (Object.keys(statePrices).length) {
                    window._currentMarketPrices = Object.assign(window._currentMarketPrices || {}, statePrices);
                }
                renderOperationalView(s);
                renderRadar(s.radar||[]);
                renderSideTrades('real-trades-list',s.active_trades||[],false);
                renderSideTrades('shadow-trades-list',s.shadow_trades||[],true);
                renderActivePositions(s.active_trades||[], s.shadow_trades||[]);
                renderQuickRadar(s.radar||[]);
            })}).catch(function(){if(typeof renderOperationalView==='function')renderOperationalView(null);});
        }

        function renderSideTrades(id, arr, sh) {
            var el=document.getElementById(id);
            if(!arr||!arr.length){el.innerHTML='<div class="text-xs text-muted italic" style="opacity:0.6;">Sin posiciones</div>';return;}
            el.innerHTML=arr.map(function(t){
                var pn=Number(t.pnl_pct||0), en=Number(t.entry_price||0), sz=Number(t.size||0), cf=Number(t.confidence||0);
                return '<div class="p-1.5 rounded-lg" style="background:rgba(0,0,0,0.25);border:1px solid var(--border);">'+
                    '<div class="flex justify-between gap-2 text-xs"><span>'+esc(t.symbol)+' <b class="'+(t.side==='BUY'?'text-emerald-400':'text-rose-400')+'">'+esc(t.side)+'</b></span><span class="'+(pn>=0?'glow-green':'glow-red')+'">'+pn.toFixed(2)+'%</span></div>'+
                    '<div class="flex justify-between text-[9px] text-muted mt-0.5"><span>$'+(en?en.toFixed(2):'-')+'</span><span>$'+sz.toFixed(0)+' | '+cf.toFixed(0)+'% conv</span></div></div>';
            }).join('');
        }

