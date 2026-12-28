"use strict";
const $ = (id) => document.getElementById(id);
const LC = LightweightCharts;
const IST = 19800; // the chart library shows UTC, so times are moved to Indian time
let minutes = 15, state = null, stream = null;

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
let levels = [], zero = null, fitted = null, hover = null;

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

const levelNames = () => (state.strategy.rule === "reversal" ? ["Buy below", "Sell above"] : ["Buy above", "Sell below"]);

function drawCharts() {
  const m = state.market, size = minutes * 60;
  const slot = (ts) => Math.floor((ts + IST) / size) * size;
  candles.setData(m.bars.map((b) => ({ time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4] })));

  levels.forEach((l) => candles.removePriceLine(l));
  levels = levelNames().map((name, i) => [name, [m.buy_at, m.sell_at][i]])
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
  readPrice(hover);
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
priceChart.subscribeCrosshairMove((p) => { hover = p.time ? p : null; readPrice(hover); });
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

function showHealth(s) {
  if (!$("error").hidden) return;
  const [cls, text] = health(s);
  $("health").className = `health ${cls}`;
  $("health").textContent = text;
}

// The parts that move with every price.
function showLive(s) {
  const m = s.market, t = s.summary, p = s.position;
  $("contract").textContent = m.contract || "MCX crude oil";
  $("price").textContent = price(m.price);
  const move = m.price != null && m.previous_close != null ? m.price - m.previous_close : null;
  $("change").textContent = move == null ? "" : `${move < 0 ? "−" : "+"}${price(Math.abs(move))} (${((100 * Math.abs(move)) / m.previous_close).toFixed(2)}%)`;
  $("change").className = move == null ? "" : move < 0 ? "bad" : "good";
  s.now = Date.now() / 1000;
  showHealth(s);
  document.title = m.price != null ? `${price(m.price)} · CrudeoilHouse` : "CrudeoilHouse";

  money($("today"), s.today_net);
  $("today-note").textContent = p ? "After charges, open trade included" : "After charges";
  money($("net"), t.net);
  $("net-note").textContent = `After ${plain(t.costs)} charges`;
  $("position").textContent = p ? `${sideName(p.side)} at ${price(p.entry_price)}` : "None";
  $("position-note").textContent = p ? `${p.net == null ? "" : rupees(p.net) + " now, "}since ${stamp(p.entry_ts)}` : "1 lot when it trades";
  $("quote").textContent = `${price(m.bid)} / ${price(m.ask)}`;
  const open = $("open-net");
  if (open && p) money(open, p.net);
}

function show(s) {
  const timon = /^https?:\/\//.test(s.timon_url) ? s.timon_url : "";
  $("tabs").hidden = !timon;
  if (timon) $("timon").href = timon;
  const m = s.market, t = s.summary;
  $("wins").textContent = t.trades ? `${Math.round((100 * t.wins) / t.trades)}%` : "–";
  $("wins-note").textContent = `${t.wins} of ${t.trades} closed`;
  $("drawdown").textContent = t.trades ? plain(t.worst_drawdown) : "–";

  const doing = s.states.find((x) => x.name === "trading agent");
  $("doing").textContent = doing ? doing.value : "Not started.";
  pairs($("rule"), [
    ["Rule version", s.strategy.version],
    ["Rule", s.strategy.text],
    ...(m.buy_at == null ? [] : levelNames().map((name, i) => [name, price([m.buy_at, m.sell_at][i])])),
    ["Bid / ask", ""],
  ]);
  $("rule").lastElementChild.id = "quote";
  $("decisions").replaceChildren(...s.decisions.map((d) => {
    const li = el("li");
    li.append(el("span", clock(d.at), "muted num"), el("span", d.action[0].toUpperCase() + d.action.slice(1), "act"), el("span", d.reason));
    return li;
  }));
  pairs($("system"), s.states.filter((x) => !x.name.endsWith(" agent")).map((x) => [x.name[0].toUpperCase() + x.name.slice(1), `${x.value}, ${stamp(x.at)}`]));

  showResearch(s);
  $("trades-empty").hidden = s.trades.length > 0;
  $("trades").replaceChildren(...s.trades.map((x) => {
    const tr = el("tr"), net = el("td", null, "n");
    money(net, x.net);
    if (!x.exit_ts) net.id = "open-net";
    tr.append(
      el("td", stamp(x.entry_ts)), el("td", x.exit_ts ? stamp(x.exit_ts) : "Open"), el("td", sideName(x.side)),
      el("td", price(x.entry_price), "n"), el("td", price(x.exit_price), "n"), el("td", plain(x.costs), "n"),
      net, el("td", x.entry_reason), el("td", x.exit_reason || ""),
    );
    return tr;
  }));
  showLive(s);
  drawCharts();
}

const verdicts = { testing: "Testing", promoted: "Promoted", rejected: "Rejected" };
function showResearch(s) {
  const doing = s.states.find((x) => x.name === "research agent");
  $("research-doing").textContent = doing ? doing.value : "Waiting for its first run, tonight after the market closes.";
  $("challengers-table").hidden = !s.research.challengers.length;
  $("challengers").replaceChildren(...s.research.challengers.map((c) => {
    const tr = el("tr"), own = el("td", null, "n"), other = el("td", null, "n");
    money(own, c.exam ? c.exam.net : null);
    money(other, c.exam ? c.exam.current_net : null);
    tr.append(el("td", c.text), el("td", verdicts[c.status]), el("td", c.exam ? `${c.exam.days} of ${c.exam.needed}` : "0", "n"), own, other, el("td", c.exam ? c.exam.trades : "–", "n"));
    return tr;
  }));
  $("versions").replaceChildren(...s.research.versions.map((v) => {
    const li = el("li");
    li.append(el("strong", `Version ${v.version}${v.active ? ", in use" : ""}`), el("span", v.text), el("span", v.note, "muted"));
    return li;
  }));
}

function showTick(t) {
  const m = state.market, p = state.position;
  Object.assign(m, { price: t.price, price_at: t.price_at, bid: t.bid, ask: t.ask });
  if (p && t.position_net != null) {
    state.today_net += t.position_net - (p.net || 0);
    p.net = t.position_net;
  }
  if (t.price != null) {
    const start = Math.floor((t.price_at + IST) / (minutes * 60)) * minutes * 60 - IST;
    let b = m.bars.at(-1);
    if (!b || start > b[0]) m.bars.push((b = [start, t.price, t.price, t.price, t.price, 0]));
    if (start === b[0]) {
      b[2] = Math.max(b[2], t.price); b[3] = Math.min(b[3], t.price); b[4] = t.price;
      candles.update({ time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4] });
      readPrice(hover);
    }
  }
  showLive(state);
}

function problem(text) {
  $("error").hidden = !text;
  $("error").textContent = text;
  if (text) { $("health").className = "health warn"; $("health").textContent = "Not updating"; }
}

// One request stays open and the server sends every change through it.
function connect() {
  if (stream) stream.close();
  stream = new EventSource(`/api/live?minutes=${minutes}`);
  const on = (name, act) => stream.addEventListener(name, (e) => act(JSON.parse(e.data)));
  on("state", (d) => { problem(""); show((state = d)); });
  on("tick", (d) => { if (state) showTick(d); });
  on("problem", problem);
  stream.onerror = () => {
    problem("Lost the connection to the dashboard. Trying again. Numbers below may be old.");
    if (stream.readyState === EventSource.CLOSED) { stream = null; setTimeout(() => { if (!stream && !document.hidden) connect(); }, 10000); }
  };
}

function choose(m) {
  minutes = m;
  for (const b of $("minutes").children) b.setAttribute("aria-pressed", String(+b.dataset.m === m));
}
$("minutes").addEventListener("click", (e) => { if (e.target.dataset.m) { choose(+e.target.dataset.m); connect(); } });
function theme(name) {
  document.documentElement.dataset.theme = name;
  $("theme").textContent = name === "dark" ? "Light" : "Dark";
  localStorage.setItem("theme", name);
  paint();
}
$("theme").addEventListener("click", () => theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
theme(localStorage.getItem("theme") || "light");
choose(15);
connect();
// A hidden tab disconnects, which saves data, and catches up when it is opened again.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { stream.close(); stream = null; } else if (!stream) connect();
});
setInterval(() => { if (state) { state.now = Date.now() / 1000; showHealth(state); } }, 10000);
