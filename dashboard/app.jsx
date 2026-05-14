import { useState, useEffect, useRef, useCallback } from "react";
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, AreaChart, Area, BarChart, Bar, Cell, PieChart, Pie } from "recharts";

/* ─────────────────────────── CONFIG ─────────────────────────── */
const API = typeof window !== "undefined" && window.location.hostname !== "localhost"
  ? `${window.location.protocol}//${window.location.host}`
  : "http://localhost:8000";
const WS_URL = API.replace(/^http/, "ws") + "/ws/events";

/* ─────────────────────────── THEME ─────────────────────────── */
const T = {
  bg: "#0a0e17", surface: "#111827", surfaceAlt: "#1a2236",
  border: "#1e293b", borderLight: "#334155",
  text: "#e2e8f0", textDim: "#94a3b8", textMuted: "#64748b",
  green: "#22c55e", greenDim: "#16a34a", greenBg: "rgba(34,197,94,.08)",
  red: "#ef4444", redDim: "#dc2626", redBg: "rgba(239,68,68,.08)",
  blue: "#3b82f6", blueDim: "#2563eb", blueBg: "rgba(59,130,246,.08)",
  amber: "#f59e0b", amberBg: "rgba(245,158,11,.08)",
  purple: "#a78bfa",
};

/* ─────────────────────────── HELPERS ─────────────────────────── */
const fmt = (n, d = 2) => n == null ? "—" : Number(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtPct = (n) => n == null ? "—" : `${n >= 0 ? "+" : ""}${fmt(n)}%`;
const fmtUsd = (n) => n == null ? "—" : `$${fmt(n)}`;
const pnlColor = (n) => n > 0 ? T.green : n < 0 ? T.red : T.textDim;
const ts = (d) => d ? new Date(d).toLocaleTimeString() : "";

/* ─────────────────────────── API HOOKS ─────────────────────────── */
function useFetch(path, interval = 5000) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    let live = true;
    const go = () =>
      fetch(`${API}${path}`)
        .then(r => r.json())
        .then(d => live && setData(d))
        .catch(e => live && setErr(e.message));
    go();
    const id = setInterval(go, interval);
    return () => { live = false; clearInterval(id); };
  }, [path, interval]);
  return { data, err };
}

function useWebSocket() {
  const [events, setEvents] = useState([]);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef(null);

  useEffect(() => {
    let ws;
    const connect = () => {
      ws = new WebSocket(WS_URL);
      ws.onopen = () => setConnected(true);
      ws.onclose = () => { setConnected(false); setTimeout(connect, 3000); };
      ws.onmessage = (e) => {
        try {
          const evt = JSON.parse(e.data);
          setEvents(prev => [evt, ...prev].slice(0, 200));
        } catch {}
      };
      wsRef.current = ws;
    };
    connect();
    return () => ws?.close();
  }, []);

  return { events, connected };
}

/* ─────────────────────────── COMPONENTS ─────────────────────────── */

function StatusDot({ ok, label }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: T.textDim }}>
      <span style={{
        width: 7, height: 7, borderRadius: "50%",
        background: ok ? T.green : T.red,
        boxShadow: ok ? `0 0 6px ${T.green}` : `0 0 6px ${T.red}`,
      }} />
      {label}
    </span>
  );
}

function Card({ title, children, accent, style, action }) {
  return (
    <div style={{
      background: T.surface, borderRadius: 10, border: `1px solid ${T.border}`,
      padding: "16px 20px", position: "relative", overflow: "hidden", ...style,
    }}>
      {accent && <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: 2, background: accent }} />}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
        <h3 style={{ margin: 0, fontSize: 13, fontWeight: 600, color: T.textDim, letterSpacing: ".04em", textTransform: "uppercase" }}>{title}</h3>
        {action}
      </div>
      {children}
    </div>
  );
}

function MetricBox({ label, value, sub, color }) {
  return (
    <div style={{ flex: 1, minWidth: 120 }}>
      <div style={{ fontSize: 11, color: T.textMuted, marginBottom: 4, textTransform: "uppercase", letterSpacing: ".05em" }}>{label}</div>
      <div style={{ fontSize: 22, fontWeight: 700, color: color || T.text, fontFamily: "'JetBrains Mono', monospace" }}>{value}</div>
      {sub && <div style={{ fontSize: 11, color: T.textDim, marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

function Badge({ children, color }) {
  const bg = color === "green" ? T.greenBg : color === "red" ? T.redBg : color === "blue" ? T.blueBg : T.amberBg;
  const fg = color === "green" ? T.green : color === "red" ? T.red : color === "blue" ? T.blue : T.amber;
  return (
    <span style={{
      display: "inline-block", padding: "2px 8px", borderRadius: 4,
      fontSize: 11, fontWeight: 600, background: bg, color: fg,
    }}>
      {children}
    </span>
  );
}

/* ─── POSITIONS TABLE ─── */
function PositionsTable({ positions }) {
  if (!positions?.length) return <div style={{ color: T.textMuted, fontSize: 13, padding: "20px 0", textAlign: "center" }}>No open positions</div>;
  return (
    <div style={{ overflowX: "auto" }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${T.border}` }}>
            {["Symbol", "Side", "Qty", "Entry", "Current", "P&L", "P&L %"].map(h => (
              <th key={h} style={{ padding: "8px 10px", textAlign: "left", color: T.textMuted, fontWeight: 500, fontSize: 11, textTransform: "uppercase" }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {positions.map((p, i) => {
            const pnl = p.unrealised_pnl ?? 0;
            const pnlPct = p.avg_entry && p.qty ? (pnl / (p.avg_entry * p.qty)) * 100 : null;
            return (
              <tr key={i} style={{ borderBottom: `1px solid ${T.border}` }}>
                <td style={{ padding: "10px", fontWeight: 600, color: T.text }}>{p.symbol}</td>
                <td><Badge color={p.side === "BUY" || p.side === "buy" ? "green" : "red"}>{p.side?.toUpperCase()}</Badge></td>
                <td style={{ padding: "10px", color: T.text, fontFamily: "monospace" }}>{p.qty}</td>
                <td style={{ padding: "10px", color: T.textDim, fontFamily: "monospace" }}>{fmtUsd(p.avg_entry)}</td>
                <td style={{ padding: "10px", color: T.text, fontFamily: "monospace" }}>{fmtUsd(p.current_price)}</td>
                <td style={{ padding: "10px", fontWeight: 600, color: pnlColor(pnl), fontFamily: "monospace" }}>{fmtUsd(pnl)}</td>
                <td style={{ padding: "10px", color: pnlColor(pnlPct), fontFamily: "monospace" }}>{fmtPct(pnlPct)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* ─── TRADE HISTORY ─── */
function TradeHistory({ trades }) {
  if (!trades?.length) return <div style={{ color: T.textMuted, fontSize: 13, padding: "20px 0", textAlign: "center" }}>No trades yet</div>;
  return (
    <div style={{ maxHeight: 320, overflowY: "auto" }}>
      {trades.slice(0, 30).map((t, i) => (
        <div key={i} style={{
          display: "flex", justifyContent: "space-between", alignItems: "center",
          padding: "8px 0", borderBottom: `1px solid ${T.border}`,
        }}>
          <div>
            <span style={{ fontWeight: 600, color: T.text, marginRight: 8 }}>{t.symbol}</span>
            <Badge color={t.side === "buy" ? "green" : "red"}>{t.side?.toUpperCase()}</Badge>
            <span style={{ color: T.textDim, fontSize: 12, marginLeft: 8 }}>{t.qty}×{fmtUsd(t.price ?? t.fill_price)}</span>
          </div>
          <div style={{ textAlign: "right" }}>
            {t.pnl != null && <span style={{ color: pnlColor(t.pnl), fontWeight: 600, fontFamily: "monospace", fontSize: 13 }}>{fmtUsd(t.pnl)}</span>}
            <div style={{ fontSize: 11, color: T.textMuted }}>{ts(t.timestamp ?? t.filled_at)}</div>
          </div>
        </div>
      ))}
    </div>
  );
}

/* ─── SIGNAL FEED ─── */
function SignalFeed({ signals }) {
  if (!signals?.length) return <div style={{ color: T.textMuted, fontSize: 13, padding: "20px 0", textAlign: "center" }}>No signals</div>;
  return (
    <div style={{ maxHeight: 360, overflowY: "auto" }}>
      {signals.slice(0, 20).map((s, i) => (
        <div key={i} style={{ padding: "10px 0", borderBottom: `1px solid ${T.border}` }}>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
            <div>
              <span style={{ fontWeight: 700, color: T.text, marginRight: 8 }}>{s.symbol}</span>
              <Badge color={s.action === "BUY" ? "green" : s.action === "SELL" ? "red" : "amber"}>{s.action}</Badge>
            </div>
            <span style={{ color: T.blue, fontWeight: 700, fontFamily: "monospace" }}>{s.confidence}%</span>
          </div>
          {s.reasoning?.length > 0 && (
            <div style={{ fontSize: 12, color: T.textDim, lineHeight: 1.5 }}>
              {s.reasoning.join(" · ")}
            </div>
          )}
          <div style={{ fontSize: 11, color: T.textMuted, marginTop: 4, fontFamily: "monospace" }}>
            Entry {fmtUsd(s.entry)} · SL {fmtUsd(s.stop_loss)} · TP {fmtUsd(s.take_profit)} · R:R {fmt(s.risk_reward, 1)}
          </div>
        </div>
      ))}
    </div>
  );
}

/* ─── EVENT LOG ─── */
function EventLog({ events }) {
  return (
    <div style={{ maxHeight: 260, overflowY: "auto", fontFamily: "'JetBrains Mono', monospace", fontSize: 11 }}>
      {events.slice(0, 50).map((e, i) => (
        <div key={i} style={{ padding: "4px 0", borderBottom: `1px solid ${T.border}`, color: T.textDim }}>
          <span style={{ color: T.textMuted }}>{ts(e.timestamp)}</span>{" "}
          <span style={{ color: e.channel?.includes("trade") ? T.green : e.channel?.includes("error") ? T.red : T.blue }}>
            [{e.channel}]
          </span>{" "}
          {typeof e.data === "string" ? e.data : JSON.stringify(e.data).slice(0, 120)}
        </div>
      ))}
      {!events.length && <div style={{ color: T.textMuted, padding: 20, textAlign: "center" }}>Waiting for events…</div>}
    </div>
  );
}

/* ─── EQUITY CURVE (mock when no data) ─── */
function EquityCurve({ perf }) {
  // perf may be an array (time series) or a dict (aggregate stats) — handle both
  const data = Array.isArray(perf) && perf.length
    ? perf.map(p => ({ date: p.date, equity: p.equity ?? p.ending_equity }))
    : Array.from({ length: 30 }, (_, i) => ({ date: `D${i + 1}`, equity: 100000 + Math.sin(i / 3) * 2000 + i * 100 }));
  return (
    <ResponsiveContainer width="100%" height={200}>
      <AreaChart data={data}>
        <defs>
          <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={T.blue} stopOpacity={0.3} />
            <stop offset="100%" stopColor={T.blue} stopOpacity={0} />
          </linearGradient>
        </defs>
        <XAxis dataKey="date" tick={{ fontSize: 10, fill: T.textMuted }} axisLine={false} tickLine={false} />
        <YAxis tick={{ fontSize: 10, fill: T.textMuted }} axisLine={false} tickLine={false} domain={["auto", "auto"]}
          tickFormatter={v => `$${(v / 1000).toFixed(0)}k`} />
        <Tooltip contentStyle={{ background: T.surfaceAlt, border: `1px solid ${T.border}`, borderRadius: 6, fontSize: 12 }}
          labelStyle={{ color: T.textDim }} formatter={v => [fmtUsd(v), "Equity"]} />
        <Area type="monotone" dataKey="equity" stroke={T.blue} fill="url(#eqGrad)" strokeWidth={2} dot={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

/* ─── KILL SWITCH ─── */
function KillSwitch() {
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState(null);

  const fire = async () => {
    try {
      const adminKey = localStorage.getItem("adminKey") || "";
      const headers = { "Content-Type": "application/json" };
      if (adminKey) headers["X-Admin-Key"] = adminKey;
      const r = await fetch(`${API}/api/kill-switch`, {
        method: "POST",
        headers,
        body: JSON.stringify({ confirm: true }),
      });
      const d = await r.json();
      setResult(d.status || "Kill switch activated");
    } catch (e) {
      setResult("Error: " + e.message);
    }
    setConfirming(false);
  };

  if (result) return <div style={{ color: T.amber, fontSize: 12, fontWeight: 600 }}>{result}</div>;
  if (confirming) {
    return (
      <div style={{ display: "flex", gap: 8 }}>
        <button onClick={fire} style={{
          background: T.red, color: "#fff", border: "none", padding: "6px 14px",
          borderRadius: 6, fontSize: 12, fontWeight: 700, cursor: "pointer",
        }}>CONFIRM KILL</button>
        <button onClick={() => setConfirming(false)} style={{
          background: T.surfaceAlt, color: T.textDim, border: `1px solid ${T.border}`,
          padding: "6px 14px", borderRadius: 6, fontSize: 12, cursor: "pointer",
        }}>Cancel</button>
      </div>
    );
  }
  return (
    <button onClick={() => setConfirming(true)} style={{
      background: "transparent", color: T.red, border: `1px solid ${T.red}`,
      padding: "6px 14px", borderRadius: 6, fontSize: 11, fontWeight: 700,
      cursor: "pointer", textTransform: "uppercase", letterSpacing: ".05em",
    }}>
      ⚠ Kill Switch
    </button>
  );
}

/* ═══════════════════════════ MAIN APP ═══════════════════════════ */
export default function TradingDashboard() {
  const { data: status } = useFetch("/api/status", 3000);
  const { data: positionsResp } = useFetch("/api/positions", 4000);
  const { data: account } = useFetch("/api/account", 5000);
  const { data: tradesResp } = useFetch("/api/trades", 5000);
  const { data: signalsResp } = useFetch("/api/signals", 4000);
  const { data: perf } = useFetch("/api/performance", 10000);
  const positions = positionsResp?.positions ?? null;
  const trades = tradesResp?.trades ?? null;
  const signals = signalsResp?.signals ?? null;
  const { events, connected } = useWebSocket();

  const equity = account?.equity ?? account?.portfolio_value ?? 100000;
  const dailyPnl = status?.daily_pnl ?? 0;
  const openCount = positions?.length ?? 0;
  const circuitOk = !status?.circuit_breaker_tripped;
  const mode = status?.trading_mode ?? "paper";
  const regime = "unknown";

  return (
    <div style={{
      minHeight: "100vh", background: T.bg, color: T.text,
      fontFamily: "'IBM Plex Sans', -apple-system, sans-serif",
      padding: "20px 24px",
    }}>
      {/* ─── GOOGLE FONTS (monospace for numbers) ─── */}
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600;700&display=swap');
        * { box-sizing: border-box; }
        ::-webkit-scrollbar { width: 5px; }
        ::-webkit-scrollbar-track { background: transparent; }
        ::-webkit-scrollbar-thumb { background: ${T.borderLight}; border-radius: 3px; }
        body { margin: 0; }
      `}</style>

      {/* ─── HEADER ─── */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
        <div>
          <h1 style={{
            margin: 0, fontSize: 22, fontWeight: 700, letterSpacing: "-.02em",
            background: `linear-gradient(135deg, ${T.blue}, ${T.purple})`,
            WebkitBackgroundClip: "text", WebkitTextFillColor: "transparent",
          }}>
            AI Trader
          </h1>
          <div style={{ fontSize: 12, color: T.textMuted, marginTop: 2 }}>
            Autonomous Trading System · {mode.toUpperCase()} MODE
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
          <StatusDot ok={connected} label="WebSocket" />
          <StatusDot ok={circuitOk} label="Circuit Breaker" />
          <StatusDot ok={mode !== "disabled"} label="Engine" />
          <KillSwitch />
        </div>
      </div>

      {/* ─── TOP METRICS ─── */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 14, marginBottom: 20 }}>
        <Card title="Equity" accent={T.blue}>
          <MetricBox label="Portfolio Value" value={fmtUsd(equity)} color={T.text} />
        </Card>
        <Card title="Daily P&L" accent={dailyPnl >= 0 ? T.green : T.red}>
          <MetricBox label="Today" value={fmtUsd(dailyPnl)} color={pnlColor(dailyPnl)} />
        </Card>
        <Card title="Positions" accent={T.blue}>
          <MetricBox label="Open" value={openCount} sub={`of ${status?.max_positions ?? 5} max`} />
        </Card>
        <Card title="Market Regime" accent={T.amber}>
          <MetricBox label="Current" value={regime.replace(/_/g, " ").toUpperCase()} color={T.amber} />
        </Card>
      </div>

      {/* ─── MAIN GRID ─── */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, marginBottom: 16 }}>
        <Card title="Equity Curve" accent={T.blue}>
          <EquityCurve perf={perf} />
        </Card>
        <Card title="AI Signals" accent={T.purple}>
          <SignalFeed signals={signals} />
        </Card>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, marginBottom: 16 }}>
        <Card title="Open Positions" accent={T.green}>
          <PositionsTable positions={positions} />
        </Card>
        <Card title="Trade History" accent={T.blue}>
          <TradeHistory trades={trades} />
        </Card>
      </div>

      {/* ─── BOTTOM ROW ─── */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
        <Card title="Live Event Stream" accent={T.green}
          action={<StatusDot ok={connected} label={connected ? "Live" : "Disconnected"} />}>
          <EventLog events={events} />
        </Card>
        <Card title="Performance Summary" accent={T.blue}>
          {(() => {
            const perfData = Array.isArray(perf) && perf.length
              ? perf[perf.length - 1]
              : (perf && typeof perf === "object" && !Array.isArray(perf) ? perf : null);
            const totalTrades = Array.isArray(perf)
              ? perf.reduce((a, p) => a + (p.trades ?? 0), 0)
              : (perfData?.total_trades ?? perfData?.trades ?? 0);
            if (!perfData) return (
              <div style={{ color: T.textMuted, fontSize: 13, padding: "20px 0", textAlign: "center" }}>
                Performance data will appear after first trading session
              </div>
            );
            return (
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 16 }}>
                <MetricBox label="Total Trades" value={totalTrades} />
                <MetricBox label="Win Rate" value={fmtPct(perfData.win_rate ?? 0)} color={T.green} />
                <MetricBox label="Max Drawdown" value={fmtPct(perfData.max_drawdown ?? 0)} color={T.red} />
                <MetricBox label="Sharpe" value={fmt(perfData.sharpe ?? 0, 2)} />
                <MetricBox label="Profit Factor" value={fmt(perfData.profit_factor ?? 0, 2)} />
                <MetricBox label="Expectancy" value={fmtUsd(perfData.expectancy ?? 0)} />
              </div>
            );
          })()}
        </Card>
      </div>

      {/* ─── FOOTER ─── */}
      <div style={{ textAlign: "center", padding: "24px 0 8px", fontSize: 11, color: T.textMuted }}>
        AI Trader v1.0 · Paper Trading Mode · All trades require deterministic risk approval
      </div>
    </div>
  );
}
