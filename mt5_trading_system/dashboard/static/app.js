// Global Variables
let ws;
let equityChart;
let equityData = [];
let equityLabels = [];
let lastBalance = null;
let lastKnownBalance = 10000.0;  // updated from server

// Initialize App
document.addEventListener('DOMContentLoaded', () => {
    initChart();
    connectWebSocket();
    setupEventListeners();
    fetchStaticData();
    setInterval(fetchStaticData, 3000); // Poll DB trades and logs every 3s
});

// Initialize ChartJS
function initChart() {
    const ctx = document.getElementById('equityChart').getContext('2d');
    equityChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: equityLabels,
            datasets: [{
                label: 'Account Equity',
                data: equityData,
                borderColor: '#00e5ff',
                backgroundColor: 'rgba(0, 229, 255, 0.05)',
                borderWidth: 2,
                fill: true,
                tension: 0.3
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false }
            },
            scales: {
                x: {
                    grid: { color: 'rgba(255, 255, 255, 0.03)' },
                    ticks: { color: '#8c9099' }
                },
                y: {
                    grid: { color: 'rgba(255, 255, 255, 0.03)' },
                    ticks: { color: '#8c9099' }
                }
            }
        }
    });
}

// Connect to WebSocket Server
function connectWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}/ws`;
    ws = new WebSocket(wsUrl);

    ws.onopen = () => {
        console.log('WebSocket Connected');
        updateConnectionStatus(true);
    };

    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        updateDashboard(data);
    };

    ws.onclose = () => {
        console.log('WebSocket Disconnected. Reconnecting...');
        updateConnectionStatus(false);
        setTimeout(connectWebSocket, 2000);
    };
}

function updateConnectionStatus(isConnected) {
    const indicator = document.querySelector('.status-indicator span');
    const label = document.querySelector('.status-label');
    if (isConnected) {
        indicator.className = 'pulse green';
        label.innerText = 'ENGINE: ONLINE';
    } else {
        indicator.className = 'pulse red';
        label.innerText = 'ENGINE: OFFLINE';
    }
}

// Update UI elements from WebSocket stream
function updateDashboard(data) {
    // Engine status
    const label = document.querySelector('.status-label');
    if (data.status === 'PAUSED') {
        label.innerText = 'ENGINE: PAUSED';
        document.getElementById('toggle-system-btn').innerHTML = '<i class="fa-solid fa-play"></i> Resume Engine';
        document.getElementById('toggle-system-btn').className = 'sys-btn active-resume';
    } else {
        document.getElementById('toggle-system-btn').innerHTML = '<i class="fa-solid fa-power-off"></i> Pause Engine';
        document.getElementById('toggle-system-btn').className = 'sys-btn';
    }

    const balance = parseFloat(data.balance);
    const dailyPnl = parseFloat(data.daily_pnl);
    
    document.getElementById('balance-val').innerText = `$${balance.toLocaleString('en-US', {minimumFractionDigits: 2})}`;
    
    const pnlVal = document.getElementById('pnl-val');
    const pnlIcon = document.getElementById('pnl-icon');
    if (dailyPnl >= 0) {
        const startBal = parseFloat(data.daily_start_balance) || balance;
        const pct = startBal > 0 ? (dailyPnl / startBal * 100.0) : 0.0;
        pnlVal.innerText = `+$${dailyPnl.toFixed(2)} (+${pct.toFixed(2)}%)`;
        pnlVal.className = 'stat-value green-text';
        pnlIcon.className = 'stat-icon green';
    } else {
        const startBal = parseFloat(data.daily_start_balance) || balance;
        const pct = startBal > 0 ? (Math.abs(dailyPnl) / startBal * 100.0) : 0.0;
        pnlVal.innerText = `-$${Math.abs(dailyPnl).toFixed(2)} (-${pct.toFixed(2)}%)`;
        pnlVal.className = 'stat-value red-text';
        pnlIcon.className = 'stat-icon red';
    }

    document.getElementById('losses-val').innerText = `${data.consecutive_losses} / 3`;

    // Use server-provided daily_start_balance for accurate drawdown
    const startBalance = parseFloat(data.daily_start_balance) || lastKnownBalance;
    lastKnownBalance = parseFloat(data.balance) || lastKnownBalance;
    const ddPct = Math.max(0.0, (startBalance - balance) / startBalance * 100.0);
    document.getElementById('dd-val').innerText = `${ddPct.toFixed(2)}%`;

    // Recovery target update
    const recVal = document.getElementById('recovery-val');
    if (recVal) {
        const target = parseFloat(data.recovery_target || 0.0);
        const baseline = parseFloat(data.baseline || 100000.0);
        if (target > 0) {
            recVal.innerText = `$${target.toFixed(2)} to $${baseline.toLocaleString('en-US', {maximumFractionDigits: 0})}`;
            recVal.className = 'stat-value red-text';
        } else {
            recVal.innerText = `At Baseline ($${baseline.toLocaleString('en-US', {maximumFractionDigits: 0})})`;
            recVal.className = 'stat-value green-text';
        }
    }

    // PnL display using actual balance baseline
    const pnlPct = startBalance > 0 ? (dailyPnl / startBalance * 100.0) : 0.0;

    // Regime and session
    document.getElementById('session-val').innerText = data.session || 'NY_OVERLAP';
    const regimeBadge = document.getElementById('regime-badge');
    const regimeVal = regimeBadge.querySelector('.regime-value');
    regimeVal.innerText = data.active_regime;
    
    if (data.active_regime === 'NEWS') {
        regimeBadge.style.border = '1px solid #ff1744';
        regimeVal.style.color = '#ff1744';
    } else if (data.active_regime === 'VOLATILE') {
        regimeBadge.style.border = '1px solid #ff9100';
        regimeVal.style.color = '#ff9100';
    } else if (data.active_regime === 'UPTREND') {
        regimeBadge.style.border = '1px solid #00e676';
        regimeVal.style.color = '#00e676';
    } else if (data.active_regime === 'DOWNTREND') {
        regimeBadge.style.border = '1px solid #00e5ff';
        regimeVal.style.color = '#00e5ff';
    } else {
        regimeBadge.style.border = '1px solid #8a2be2';
        regimeVal.style.color = '#8a2be2';
    }

    // Update active symbol specs in execution desk
    const symbols = Object.keys(data.symbols);
    if (symbols.length > 0) {
        const sym = symbols[0];
        const spec = data.symbols[sym];
        
        document.getElementById('desk-bid').innerText = spec.price.toFixed(5);
        document.getElementById('desk-ask').innerText = (spec.price + spec.spread).toFixed(5);
        document.getElementById('desk-spread').innerText = `${(spec.spread * 10000).toFixed(1)} pips`;

        // Update live indicators lists
        document.getElementById('ind-rsi').innerText = spec.rsi.toFixed(1);
        document.getElementById('ind-rsi-bar').style.width = `${spec.rsi}%`;
        document.getElementById('ind-adx').innerText = spec.adx.toFixed(1);
        document.getElementById('ind-adx-bar').style.width = `${spec.adx}%`;
        document.getElementById('ind-atr').innerText = spec.atr.toFixed(5);
        document.getElementById('ind-bb-mid').innerText = spec.bb_middle.toFixed(5);
        
        const squeeze = document.getElementById('ind-squeeze');
        squeeze.innerText = spec.is_consolidating ? 'BB SQUEEZE' : 'NORMAL';
        squeeze.style.color = spec.is_consolidating ? '#00e5ff' : '#8c9099';
    }

    // Dynamic equity curve updates — push on every WS message so chart moves live
    equityData.push(balance);
    equityLabels.push(new Date().toLocaleTimeString());
    if (equityData.length > 60) {
        equityData.shift();
        equityLabels.shift();
    }
    equityChart.update();
}

// Setup execution triggers
function setupEventListeners() {
    // Quick lot sizing adjustments
    document.querySelectorAll('.vol-btn').forEach(btn => {
        btn.addEventListener('click', (e) => {
            document.getElementById('trade-volume').value = e.target.getAttribute('data-vol');
        });
    });

    // Pause/Resume platform control
    document.getElementById('toggle-system-btn').addEventListener('click', () => {
        const label = document.querySelector('.status-label').innerText;
        const targetActive = label.includes('PAUSED') || label.includes('OFFLINE');
        
        fetch('/api/toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ active: targetActive })
        })
        .then(res => res.json())
        .then(data => {
            console.log('Toggle engine status:', data);
        });
    });

    // Manual BUY Order
    document.getElementById('manual-buy-btn').addEventListener('click', () => {
        placeManualTrade('BUY');
    });

    // Manual SELL Order
    document.getElementById('manual-sell-btn').addEventListener('click', () => {
        placeManualTrade('SELL');
    });
}

function placeManualTrade(action) {
    const symbol = document.getElementById('trade-symbol').value;
    const volume = parseFloat(document.getElementById('trade-volume').value);

    fetch('/api/trade', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, action, volume })
    })
    .then(res => res.json())
    .then(data => {
        const alertBox = document.getElementById('trade-alert');
        alertBox.className = data.status === 'success' ? 'alert' : 'alert error';
        alertBox.innerText = data.message;
        alertBox.classList.remove('hidden');
        setTimeout(() => alertBox.classList.add('hidden'), 4000);
        fetchStaticData();
    });
}

// Fetch Completed Trades and Logs
function fetchStaticData() {
    // 1. Fetch Logs
    fetch('/api/logs')
        .then(res => res.json())
        .then(logs => {
            const logsContainer = document.getElementById('system-logs-list');
            if (!Array.isArray(logs) || logs.length === 0) {
                logsContainer.innerHTML = '<div class="no-data">No event logs available.</div>';
                return;
            }
            logsContainer.innerHTML = '';
            logs.forEach(l => {
                const item = document.createElement('div');
                item.className = l.component.toLowerCase().includes('risk') ? 'log-item warning' : 'log-item';
                const timeStr = new Date(l.timestamp * 1000).toLocaleTimeString();
                item.innerText = `[${timeStr}] [${l.component}] ${l.message}`;
                logsContainer.appendChild(item);
            });
        });

    // 2. Fetch Trades (updates active positions & logs)
    fetch('/api/trades')
        .then(res => res.json())
        .then(trades => {
            const tbody = document.getElementById('positions-table-body');
            const openPositions = trades.filter(t => t.status === 'OPEN');
            
            if (openPositions.length === 0) {
                tbody.innerHTML = '<tr><td colspan="8" class="no-data">No active positions open.</td></tr>';
                return;
            }
            
            tbody.innerHTML = '';
            openPositions.forEach(p => {
                const tr = document.createElement('tr');
                const pnlClass = p.pnl >= 0 ? 'green-text' : 'red-text';
                tr.innerHTML = `
                    <td>${p.id}</td>
                    <td>${p.symbol}</td>
                    <td><span class="badge ${p.action.toLowerCase()}">${p.action}</span></td>
                    <td>${p.volume.toFixed(2)}</td>
                    <td>${p.price.toFixed(5)}</td>
                    <td>${p.sl.toFixed(5)}</td>
                    <td>${p.tp.toFixed(5)}</td>
                    <td class="${pnlClass}">$${p.pnl.toFixed(2)}</td>
                `;
                tbody.appendChild(tr);
            });
        });
}
