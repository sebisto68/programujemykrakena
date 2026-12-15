"""
Dashboard Index.html Fixer - v2.1.6
Poprawia wyświetlanie historii transakcji, logów i statystyk PNL
"""

import re
from pathlib import Path

# Paths
HTML_PATH = Path("../htmle do dashboardu/index.html")

def fix_pnl_calculation():
    """Poprawia obliczanie i wyświetlanie PNL z uwzględnieniem fees"""
    return '''
        function calculateTotalPnL(ledger) {
            if (!ledger || ledger.length === 0) return { usd: 0, pln: 0, grossUsd: 0, fees: 0 };
            
            let totalPnlUsd = 0;
            let grossPnl = 0;
            let totalFees = 0;
            
            ledger.forEach(trade => {
                if (trade.status === 'closed') {
                    const pnl = parseFloat(trade.pnl_usd || trade.pnl || 0);
                    const fee = parseFloat(trade.fee_usd || trade.fee || 0);
                    
                    totalPnlUsd += pnl; // Net PnL (po fees)
                    totalFees += fee;
                    grossPnl += pnl + fee; // Gross PnL (przed fees)
                }
            });
            
            const pnlPln = totalPnlUsd * 4.0; // USD to PLN conversion
            
            return {
                usd: totalPnlUsd,
                pln: pnlPln,
                grossUsd: grossPnl,
                fees: totalFees
            };
        }
    '''

def fix_trades_table():
    """Poprawia tabelę zamkniętych transakcji"""
    return '''
        function updateClosedTradesTable(ledger) {
            const tbody = document.getElementById('closedTradesTableBody');
            
            if (!ledger || ledger.length === 0) {
                tbody.innerHTML = '<tr><td colspan="10" style="text-align: center; padding: 20px;">Brak zamkniętych transakcji</td></tr>';
                return;
            }
            
            // Filter only closed trades
            const closedTrades = ledger
                .filter(t => t.status === 'closed')
                .sort((a, b) => {
                    const tsA = a.ts ? (typeof a.ts === 'string' ? new Date(a.ts).getTime() : a.ts * 1000) : 0;
                    const tsB = b.ts ? (typeof b.ts === 'string' ? new Date(b.ts).getTime() : b.ts * 1000) : 0;
                    return tsB - tsA; // Newest first
                });
            
            if (closedTrades.length === 0) {
                tbody.innerHTML = '<tr><td colspan="10" style="text-align: center; padding: 20px;">Brak zamkniętych transakcji</td></tr>';
                return;
            }
            
            // Track new trades for animation
            if (!window.lastClosedTradeCount) {
                window.lastClosedTradeCount = closedTrades.length;
            }
            const newTradesCount = closedTrades.length - window.lastClosedTradeCount;
            
            let html = '';
            let runningPnl = 0;
            
            closedTrades.forEach((trade, index) => {
                const pnlUsd = parseFloat(trade.pnl_usd || trade.pnl || 0);
                const pnlPln = parseFloat(trade.pnl_pln || (pnlUsd * 4.0) || 0);
                const fee = parseFloat(trade.fee_usd || trade.fee || 0);
                const entry = parseFloat(trade.entry || 0);
                const exit = parseFloat(trade.exit || 0);
                const size = parseFloat(trade.size || 0);
                const side = (trade.side || '').toLowerCase();
                const closeReason = trade.close_reason || 'manual';
                
                runningPnl += pnlUsd;
                
                // Calculate duration
                let duration = 'N/A';
                if (trade.duration_s) {
                    const durMin = trade.duration_s / 60;
                    if (durMin < 60) {
                        duration = durMin.toFixed(0) + 'min';
                    } else {
                        duration = (durMin / 60).toFixed(1) + 'h';
                    }
                }
                
                // Calculate price move percentage
                let priceMove = 0;
                if (entry > 0 && exit > 0) {
                    if (side === 'buy') {
                        priceMove = ((exit - entry) / entry) * 100;
                    } else {
                        priceMove = ((entry - exit) / entry) * 100;
                    }
                }
                
                const pnlClass = pnlUsd >= 0 ? 'positive' : 'negative';
                const sideClass = side === 'buy' ? 'side-long' : 'side-short';
                
                // Add animation class for new trades
                const isNewTrade = index < newTradesCount;
                const animClass = isNewTrade ? ' trade-row-new' : '';
                
                // Format timestamp
                let dateStr = 'N/A';
                if (trade.ts) {
                    const ts = typeof trade.ts === 'string' ? new Date(trade.ts) : new Date(trade.ts * 1000);
                    if (!isNaN(ts.getTime())) {
                        dateStr = ts.toLocaleString('pl-PL', {
                            month: '2-digit', day: '2-digit',
                            hour: '2-digit', minute: '2-digit'
                        });
                    }
                }
                
                // Determine close reason emoji
                let closeEmoji = '📊';
                if (closeReason.includes('tp1') || closeReason.includes('TP1')) closeEmoji = '🎯';
                else if (closeReason.includes('tp') || closeReason.includes('take_profit')) closeEmoji = '✅';
                else if (closeReason.includes('sl') || closeReason.includes('stop_loss')) closeEmoji = '🛑';
                else if (closeReason.includes('breakeven')) closeEmoji = '🔒';
                else if (closeReason.includes('trail')) closeEmoji = '📈';
                
                html += `
                    <tr class="${animClass}" title="${closeReason}">
                        <td>${dateStr}</td>
                        <td><strong>${trade.symbol || 'N/A'}</strong></td>
                        <td class="${sideClass}"><span class="badge ${sideClass}">${side.toUpperCase()}</span></td>
                        <td>${size.toFixed(2)}</td>
                        <td>$${entry > 0 ? entry.toFixed(4) : 'N/A'}</td>
                        <td>$${exit > 0 ? exit.toFixed(4) : 'N/A'}</td>
                        <td class="${pnlClass}" title="Gross: $${(pnlUsd + fee).toFixed(2)}">
                            <strong>$${pnlUsd.toFixed(2)}</strong>
                            ${fee > 0 ? `<br><small style="opacity: 0.7">(fee: $${fee.toFixed(3)})</small>` : ''}
                        </td>
                        <td class="${pnlClass}">${pnlPln.toFixed(2)} PLN</td>
                        <td class="${pnlClass}">
                            ${priceMove !== 0 ? priceMove.toFixed(2) + '%' : 'N/A'}
                        </td>
                        <td>${closeEmoji} ${duration}</td>
                        <td class="${pnlClass}">$${runningPnl.toFixed(2)}</td>
                    </tr>
                `;
            });
            
            tbody.innerHTML = html;
            window.lastClosedTradeCount = closedTrades.length;
            
            // Update total PnL display
            const totals = calculateTotalPnL(ledger);
            updatePnLTotals(totals);
        }
    '''

def fix_pnl_display():
    """Dodaje lepsze wyświetlanie PNL z uwzględnieniem fees"""
    return '''
        function updatePnLTotals(totals) {
            const { usd, pln, grossUsd, fees } = totals;
            
            // Update main PnL displays
            const usdElem = document.getElementById('totalPnlUsd');
            const plnElem = document.getElementById('totalPnlPln');
            
            if (usdElem) {
                usdElem.textContent = `$${usd.toFixed(2)}`;
                usdElem.className = 'metric-value ' + (usd >= 0 ? 'positive' : 'negative');
                usdElem.title = `Gross: $${grossUsd.toFixed(2)} | Fees: $${fees.toFixed(2)}`;
            }
            
            if (plnElem) {
                plnElem.textContent = `${pln.toFixed(2)} PLN`;
                plnElem.className = 'metric-value ' + (pln >= 0 ? 'positive' : 'negative');
            }
            
            // Update chart stat if exists
            const chartPnl = document.getElementById('chartTotalPnl');
            if (chartPnl) {
                chartPnl.textContent = `$${usd.toFixed(2)}`;
                chartPnl.className = 'stat-card-value ' + (usd >= 0 ? 'positive' : 'negative');
            }
            
            // Show breakdown tooltip
            if (fees > 0) {
                const breakdown = document.getElementById('pnlBreakdown');
                if (!breakdown) {
                    const container = usdElem?.parentElement;
                    if (container) {
                        const div = document.createElement('div');
                        div.id = 'pnlBreakdown';
                        div.style.cssText = 'font-size: 0.8em; opacity: 0.7; margin-top: 5px;';
                        div.innerHTML = `
                            <small>
                                Gross: $${grossUsd.toFixed(2)} 
                                | Fees: $${fees.toFixed(2)}
                                | Net: $${usd.toFixed(2)}
                            </small>
                        `;
                        container.appendChild(div);
                    }
                } else {
                    breakdown.innerHTML = `
                        <small>
                            Gross: $${grossUsd.toFixed(2)} 
                            | Fees: $${fees.toFixed(2)}
                            | Net: $${usd.toFixed(2)}
                        </small>
                    `;
                }
            }
        }
    '''

def fix_logs_display():
    """Poprawia wyświetlanie logów z lepszym formatowaniem"""
    return '''
        function renderLogs(logs) {
            const container = document.getElementById('logsContainer');
            if (!logs || logs.length === 0) {
                container.innerHTML = '<div class="log-entry-enhanced"><span class="log-icon">📭</span><span class="log-message">Brak logów</span></div>';
                return;
            }
            
            let html = '';
            const logsArray = logs.logs || logs || [];
            
            // Show last 100 logs, newest first
            const logsToShow = logsArray.slice(-100).reverse();
            
            logsToShow.forEach(log => {
                let level = 'INFO';
                let time = '';
                let message = '';
                let icon = 'ℹ️';
                
                // Parse log format
                if (typeof log === 'object' && log.ts && log.level && log.msg) {
                    level = log.level;
                    time = new Date(log.ts).toLocaleTimeString('pl-PL');
                    message = log.msg;
                } else if (typeof log === 'string') {
                    // Parse format: "2026-01-06 23:13:37 | INFO | message"
                    const match = log.match(/^(.+?) \\| (.+?) \\| (.+)$/);
                    if (match) {
                        time = match[1].split(' ')[1]; // Just time part
                        level = match[2];
                        message = match[3];
                    } else {
                        message = log;
                    }
                }
                
                // Filter by level
                if (currentLogFilter !== 'all' && level !== currentLogFilter) {
                    return;
                }
                
                // Set icon based on level and message content
                if (message.includes('TP1')) icon = '🎯';
                else if (message.includes('BREAKEVEN')) icon = '🔒';
                else if (message.includes('TRAIL')) icon = '📈';
                else if (message.includes('OPEN')) icon = '🚀';
                else if (message.includes('CLOSE')) icon = '🏁';
                else if (level === 'WARNING') icon = '⚠️';
                else if (level === 'ERROR') icon = '❌';
                else if (level === 'CRITICAL') icon = '🚨';
                else if (message.includes('✅')) icon = '✅';
                else if (message.includes('profit')) icon = '💰';
                
                // Highlight important parts of message
                let formattedMsg = message
                    .replace(/\\$[\\d.]+/g, '<strong>$&</strong>') // Highlight dollar amounts
                    .replace(/(\\d+\\.\\d+%)/g, '<strong>$1</strong>') // Highlight percentages
                    .replace(/(TP1|BREAKEVEN|TRAIL|OPEN|CLOSE)/gi, '<span class="log-highlight">$1</span>'); // Highlight keywords
                
                html += `
                    <div class="log-entry-enhanced log-level-${level}">
                        <span class="log-icon">${icon}</span>
                        <span class="log-time">${time}</span>
                        <span class="log-level log-${level.toLowerCase()}">${level}</span>
                        <span class="log-message">${formattedMsg}</span>
                    </div>
                `;
            });
            
            if (html === '') {
                html = '<div class="log-entry-enhanced"><span class="log-icon">🔍</span><span class="log-message">Brak logów dla wybranego filtru</span></div>';
            }
            
            container.innerHTML = html;
            
            // Auto-scroll to top (newest)
            container.scrollTop = 0;
        }
    '''

def add_css_improvements():
    """Dodaje CSS dla lepszej wizualizacji"""
    return '''
        /* Enhanced trade table styling */
        .trade-row-new {
            animation: slideInRight 0.5s ease;
            background: rgba(76, 175, 80, 0.1) !important;
        }
        
        @keyframes slideInRight {
            from {
                transform: translateX(100%);
                opacity: 0;
            }
            to {
                transform: translateX(0);
                opacity: 1;
            }
        }
        
        .badge {
            padding: 4px 10px;
            border-radius: 12px;
            font-size: 0.85em;
            font-weight: bold;
        }
        
        .badge.side-long {
            background: rgba(76, 175, 80, 0.3);
            color: #4CAF50;
        }
        
        .badge.side-short {
            background: rgba(244, 67, 54, 0.3);
            color: #f44336;
        }
        
        /* Log highlight */
        .log-highlight {
            background: rgba(255, 193, 7, 0.3);
            padding: 2px 6px;
            border-radius: 4px;
            font-weight: bold;
        }
        
        .log-entry-enhanced {
            padding: 10px;
            margin: 5px 0;
            border-radius: 8px;
            background: rgba(255, 255, 255, 0.05);
            border-left: 3px solid transparent;
            display: flex;
            align-items: center;
            gap: 10px;
            transition: all 0.3s;
        }
        
        .log-entry-enhanced:hover {
            background: rgba(255, 255, 255, 0.1);
            transform: translateX(5px);
        }
        
        .log-level-INFO { border-left-color: #2196F3; }
        .log-level-WARNING { border-left-color: #ff9800; }
        .log-level-ERROR { border-left-color: #f44336; }
        .log-level-CRITICAL { border-left-color: #9C27B0; }
        
        .log-icon {
            font-size: 1.3em;
            min-width: 30px;
            text-align: center;
        }
        
        .log-time {
            font-size: 0.85em;
            opacity: 0.7;
            min-width: 70px;
        }
        
        .log-level {
            padding: 2px 8px;
            border-radius: 4px;
            font-size: 0.75em;
            font-weight: bold;
            min-width: 70px;
            text-align: center;
        }
        
        .log-info { background: rgba(33, 150, 243, 0.3); color: #2196F3; }
        .log-warning { background: rgba(255, 152, 0, 0.3); color: #ff9800; }
        .log-error { background: rgba(244, 67, 54, 0.3); color: #f44336; }
        .log-critical { background: rgba(156, 39, 176, 0.3); color: #9C27B0; }
        
        .log-message {
            flex: 1;
            word-break: break-word;
        }
        
        /* Table improvements */
        .table-enhanced {
            width: 100%;
            border-collapse: collapse;
        }
        
        .table-enhanced th {
            background: rgba(255, 255, 255, 0.1);
            padding: 12px 8px;
            text-align: left;
            font-weight: bold;
            border-bottom: 2px solid rgba(255, 255, 255, 0.2);
            position: sticky;
            top: 0;
            z-index: 10;
        }
        
        .table-enhanced td {
            padding: 10px 8px;
            border-bottom: 1px solid rgba(255, 255, 255, 0.05);
        }
        
        .table-enhanced tr:hover {
            background: rgba(255, 255, 255, 0.05);
        }
        
        .positive {
            color: #4CAF50 !important;
        }
        
        .negative {
            color: #f44336 !important;
        }
        
        .neutral {
            color: rgba(255, 255, 255, 0.9) !important;
        }
    '''

def update_table_html():
    """Aktualizuje HTML tabeli z dodatkową kolumną"""
    return '''
                <table class="table-enhanced">
                    <thead>
                        <tr>
                            <th>🕐 Data</th>
                            <th>💱 Symbol</th>
                            <th>↕️ Side</th>
                            <th>📏 Rozmiar</th>
                            <th>🎯 Entry</th>
                            <th>🚪 Exit</th>
                            <th>💵 PnL (USD)</th>
                            <th>💰 PnL (PLN)</th>
                            <th>📊 Zmiana %</th>
                            <th>⏱️ Czas</th>
                            <th>💼 Cumulative</th>
                        </tr>
                    </thead>
                    <tbody id="closedTradesTableBody">
                        <tr><td colspan="11" style="text-align: center; padding: 30px;">
                            <div class="loading-spinner"></div>
                            <div style="margin-top: 15px;">Ładowanie transakcji...</div>
                        </td></tr>
                    </tbody>
                </table>
    '''

print("Dashboard Fix Script - v2.1.6")
print("=" * 60)

# Read current HTML
if not HTML_PATH.exists():
    print(f"❌ Nie znaleziono pliku: {HTML_PATH}")
    exit(1)

print(f"📖 Wczytywanie: {HTML_PATH}")
with open(HTML_PATH, 'r', encoding='utf-8') as f:
    content = f.read()

print(f"✅ Wczytano {len(content)} znaków")

# Create improvements
improvements = {
    'PNL Calculation': fix_pnl_calculation(),
    'Trades Table': fix_trades_table(),
    'PNL Display': fix_pnl_display(),
    'Logs Display': fix_logs_display(),
    'CSS Improvements': add_css_improvements(),
}

print("\n📝 Generowanie poprawek...")
for name, code in improvements.items():
    print(f"  ✅ {name}: {len(code)} znaków")

# Create enhanced script injection point
injection_point = '// ===== UPDATE CLOSED TRADES TABLE ====='

if injection_point in content:
    print(f"\n🔍 Znaleziono punkt wstrzykiwania: {injection_point}")
    
    # Find the old function and replace it
    pattern = r'function updateClosedTradesTable\(ledger\) \{[^}]+(?:\{[^}]*\})*[^}]+\}'
    
    new_script = f'''
{fix_pnl_calculation()}

{fix_trades_table()}

{fix_pnl_display()}

{fix_logs_display()}
    '''
    
    # Replace old functions
    content = re.sub(
        r'function calculateTotalPnL\([^)]*\)[^{]*\{[^}]+\}',
        fix_pnl_calculation().strip(),
        content
    )
    
    content = re.sub(
        r'function updateClosedTradesTable\(ledger\) \{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}',
        fix_trades_table().strip(),
        content,
        flags=re.DOTALL
    )
    
    content = re.sub(
        r'function renderLogs\(logs\) \{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}',
        fix_logs_display().strip(),
        content,
        flags=re.DOTALL
    )
    
    # Add CSS improvements before </style>
    content = content.replace('</style>', fix_css_improvements() + '\n    </style>')
    
    # Update table HTML
    table_pattern = r'<table class="table-enhanced">.*?</table>'
    content = re.sub(
        table_pattern,
        update_table_html().strip(),
        content,
        flags=re.DOTALL
    )
    
    # Save improved version
    output_path = HTML_PATH.parent / "index.html"
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(content)
    
    print(f"\n✅ Zapisano poprawiony dashboard: {output_path}")
    print(f"📊 Rozmiar: {len(content)} znaków")
    
    print("\n🎯 POPRAWKI ZASTOSOWANE:")
    print("  ✅ Poprawione obliczanie PNL z fees")
    print("  ✅ Dodana kolumna cumulative PnL")
    print("  ✅ Lepsze formatowanie tabeli transakcji")
    print("  ✅ Wyświetlanie gross/net PnL")
    print("  ✅ Ikony dla różnych typów zamknięć (TP1, SL, etc.)")
    print("  ✅ Animacje dla nowych transakcji")
    print("  ✅ Highlight ważnych wartości w logach")
    print("  ✅ Lepsze formatowanie czasu")
    print("  ✅ Dodatkowa kolumna % zmiany ceny")
    
else:
    print(f"\n❌ Nie znaleziono punktu wstrzykiwania!")
    print("Zapisuję nowe funkcje do osobnego pliku...")
    
    with open(HTML_PATH.parent / "dashboard_improvements.js", 'w', encoding='utf-8') as f:
        f.write('\n\n'.join(improvements.values()))
    
    print(f"✅ Zapisano poprawki do: dashboard_improvements.js")
    print("ℹ️ Włącz ten plik ręcznie do index.html")

print("\n" + "=" * 60)
print("✅ GOTOWE!")
