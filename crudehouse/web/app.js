"use strict";
const $ = (id) => document.getElementById(id);
const LC = LightweightCharts;
const IST = 19800; // the chart library shows UTC, so times are moved to Indian time
// Free ngrok allows 20,000 requests a month, so the page asks less often through the internet.
const LOCAL = /^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(location.hostname);
const REFRESH_MS = LOCAL ? 5000 : 30000;
let minutes = 15, state = null, loading = false;

// ---------------------------------------------------------------- text
const rupees = (v) => (v < 0 ? "−" : v > 0 ? "+" : "") + "₹" + Math.abs(Math.round(v)).toLocaleString("en-IN");
const plain = (v) => "₹" + Math.round(v).toLocaleString("en-IN");
const price = (v) => (v == null ? "–" : v.toLocaleString("en-IN", { maximumFractionDigits: 1 }));
const when = (ts, opts) => new Date(ts * 1000).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", hour12: false, ...opts });
const clock = (ts) => when(ts, { hour: "2-digit", minute: "2-digit" });
const stamp = (ts) => when(ts, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const sideName = (s) => (s > 0 ? "Long" : "Short");
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function money(node, v) {
  node.textContent = v == null ? "–" : rupees(v);
  node.classList.toggle("good", v > 0);
  node.classList.toggle("bad", v < 0);
}
function pairs(node, rows) {
  node.replaceChildren(...rows.flatMap(([k, v]) => [el("dt", k), el("dd", v, "num")]));
}

// -------------------------------------------------------------- charts
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const base = { autoSize: true, timeScale: { timeVisible: true, secondsVisible: false } };
const priceChart = LC.createChart($("price-chart"), base);
const candles = priceChart.addSeries(LC.CandlestickSeries, { priceFormat: { type: "price", precision: 0, minMove: 1 } });
const markers = LC.createSeriesMarkers(candles, []);
const equityChart = LC.createChart($("equity-chart"), base);
const equity = equityChart.addSeries(LC.LineSeries, { lineWidth: 2, lineType: LC.LineType.WithSteps, priceLineVisible: false, priceFormat: { type: "custom", minMove: 1, formatter: rupees } });
let levels = [], zero = null, fitted = null;

function paint() {
  const look = {
    layout: { background: { color: "transparent" }, textColor: css("--muted"), fontFamily: "inherit" },
    grid: { vertLines: { visible: false }, horzLines: { color: css("--line") } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderColor: css("--line") },
    crosshair: { mode: LC.CrosshairMode.Normal },
  };
  priceChart.applyOptions(look);
  equityChart.applyOptions(look);
  const up = css("--up"), down = css("--down");
  candles.applyOptions({ upColor: up, wickUpColor: up, borderUpColor: up, downColor: down, wickDownColor: down, borderDownColor: down });
  equity.applyOptions({ color: css("--accent") });
  if (state) drawCharts();
}

function drawCharts() {
  const m = state.market, size = minutes * 60;
  const slot = (ts) => Math.floor((ts + IST) / size) * size;
  candles.setData(m.bars.map((b) => ({ time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4] })));

  levels.forEach((l) => candles.removePriceLine(l));
  levels = [["Buy above", m.buy_above], ["Sell below", m.sell_below]]
    .filter(([, v]) => v != null)
    .map(([title, v]) => candles.createPriceLine({ price: v, title, color: css("--muted"), lineWidth: 1, lineStyle: LC.LineStyle.Dashed }));

  const first = m.bars.length ? m.bars[0][0] + IST : Infinity;
  const entries = new Set(state.trades.map((t) => t.entry_ts));
  const marks = [];
  for (const t of state.trades) {
    if (t.symbol !== m.contract) continue;
    const buy = t.side > 0;
    marks.push({ time: slot(t.entry_ts), position: buy ? "belowBar" : "aboveBar", shape: buy ? "arrowUp" : "arrowDown", color: css("--accent"), text: buy ? "Buy" : "Sell" });
    // A reversal closes one trade and opens the next at once: one mark is enough.
    if (t.exit_ts && !entries.has(t.exit_ts)) marks.push({ time: slot(t.exit_ts), position: buy ? "aboveBar" : "belowBar", shape: "circle", color: css("--muted"), text: "Exit" });
  }
  markers.setMarkers(marks.filter((x) => x.time >= first).sort((a, b) => a.time - b.time));

  const has = state.equity.length > 0;
  $("equity-chart").hidden = !has;
  $("equity-empty").hidden = has;
  equity.setData(state.equity.map(([ts, v]) => ({ time: ts + IST, value: v })));
  if (has && !zero) zero = equity.createPriceLine({ price: 0, color: css("--muted"), lineWidth: 1, lineStyle: LC.LineStyle.Dotted, axisLabelVisible: false });
  if (fitted !== minutes && m.bars.length) {
    fitted = minutes;
    priceChart.timeScale().setVisibleLogicalRange({ from: m.bars.length - 120, to: m.bars.length + 4 });
    equityChart.timeScale().fitContent();
  }
  readPrice();
  readEquity();
}

function readPrice(p) {
  const b = (p && p.seriesData.get(candles)) || candles.data().at(-1);
  $("readout").textContent = b ? `${stamp(b.time - IST)}   Open ${price(b.open)}   High ${price(b.high)}   Low ${price(b.low)}   Close ${price(b.close)}` : "No prices stored yet.";
}
function readEquity(p) {
  const d = (p && p.seriesData.get(equity)) || equity.data().at(-1);
  $("equity-readout").textContent = d ? `${stamp(d.time - IST)}   ${rupees(d.value)}` : "";
}
priceChart.subscribeCrosshairMove(readPrice);
equityChart.subscribeCrosshairMove(readEquity);

// ---------------------------------------------------------------- page
function health(s) {
  const problem = s.states.find((x) => /^(problem|disconnected)/.test(x.value));
  const age = s.market.price_at ? s.now - s.market.price_at : Infinity;
  if (problem) return ["warn", `Problem: ${problem.name}`];
  if (!s.open) return ["", "Market closed"];
  if (age > 120) return ["warn", s.market.price_at ? `No new price since ${stamp(s.market.price_at)}` : "No prices yet"];
  return ["ok", "Live"];
}

function show(s) {
  const m = s.market, t = s.summary, p = s.position;
  $("contract").textContent = m.contract || "MCX crude oil";
  $("price").textContent = price(m.price);
  const move = m.price != null && m.previous_close != null ? m.price - m.previous_close : null;
  $("change").textContent = move == null ? "" : `${move < 0 ? "−" : "+"}${price(Math.abs(move))} (${((100 * Math.abs(move)) / m.previous_close).toFixed(2)}%)`;
  $("change").className = move == null ? "" : move < 0 ? "bad" : "good";
  const [cls, text] = health(s);
  $("health").className = `health ${cls}`;
  $("health").textContent = text;
  document.title = m.price != null ? `${price(m.price)} · CrudeoilHouse` : "CrudeoilHouse";

  money($("today"), s.today_net);
  $("today-note").textContent = p ? "After charges, open trade included" : "After charges";
  money($("net"), t.net);
  $("net-note").textContent = `After ${plain(t.costs)} charges`;
  $("position").textContent = p ? `${sideName(p.side)} at ${price(p.entry_price)}` : "None";
  $("position-note").textContent = p ? `${p.net == null ? "" : rupees(p.net) + " now, "}since ${stamp(p.entry_ts)}` : "1 lot when it trades";
  $("wins").textContent = t.trades ? `${Math.round((100 * t.wins) / t.trades)}%` : "–";
  $("wins-note").textContent = `${t.wins} of ${t.trades} closed`;
  $("drawdown").textContent = t.trades ? plain(t.worst_drawdown) : "–";

  const doing = s.states.find((x) => x.name === "trading agent");
  $("doing").textContent = doing ? doing.value : "Not started.";
  pairs($("rule"), [
    ["Rule version", s.strategy.version],
    ["Breakout of", `${s.strategy.lookback} bars of ${s.strategy.bar_minutes} min`],
    ["Buys above", price(m.buy_above)],
    ["Sells below", price(m.sell_below)],
    ["Bid / ask", `${price(m.bid)} / ${price(m.ask)}`],
  ]);
  $("decisions").replaceChildren(...s.decisions.map((d) => {
    const li = el("li");
    li.append(el("span", clock(d.at), "muted num"), el("span", d.action[0].toUpperCase() + d.action.slice(1), "act"), el("span", d.reason));
    return li;
  }));
  pairs($("system"), s.states.filter((x) => x.name !== "trading agent").map((x) => [x.name[0].toUpperCase() + x.name.slice(1), `${x.value}, ${stamp(x.at)}`]));

  $("trades-empty").hidden = s.trades.length > 0;
  $("trades").replaceChildren(...s.trades.map((x) => {
    const tr = el("tr"), net = el("td", null, "n");
    money(net, x.net);
    tr.append(
      el("td", stamp(x.entry_ts)), el("td", x.exit_ts ? stamp(x.exit_ts) : "Open"), el("td", sideName(x.side)),
      el("td", price(x.entry_price), "n"), el("td", price(x.exit_price), "n"), el("td", plain(x.costs), "n"),
      net, el("td", x.entry_reason), el("td", x.exit_reason || ""),
    );
    return tr;
  }));
  drawCharts();
}

async function refresh() {
  if (loading) return;
  loading = true;
  const asked = minutes;
  let error = "";
  try {
    const r = await fetch(`/api/state?minutes=${asked}`);
    const data = await r.json();
    if (!r.ok) error = data.error;
    else if (asked === minutes) show((state = data));
  } catch {
    error = "The dashboard server is not answering. Numbers below may be old.";
  }
  loading = false;
  $("error").hidden = !error;
  $("error").textContent = error;
  if (error) { $("health").className = "health warn"; $("health").textContent = "Not updating"; }
  if (asked !== minutes) refresh();
}

function choose(m) {
  minutes = m;
  for (const b of $("minutes").children) b.setAttribute("aria-pressed", String(+b.dataset.m === m));
}
$("minutes").addEventListener("click", (e) => { if (e.target.dataset.m) { choose(+e.target.dataset.m); refresh(); } });
function theme(name) {
  document.documentElement.dataset.theme = name;
  $("theme").textContent = name === "dark" ? "Light" : "Dark";
  localStorage.setItem("theme", name);
  paint();
}
$("theme").addEventListener("click", () => theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
theme(localStorage.getItem("theme") || "light");
choose(15);
refresh();
// A tab nobody is looking at makes no requests; it catches up when it is opened again.
setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
