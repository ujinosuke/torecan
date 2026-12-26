// トレキャンのブラウザ版の画面。データは fina_web.py の /api/ から受け取る(計算は PC の Python がする)。
"use strict";

const $ = (id) => document.getElementById(id);
const LC = LightweightCharts;
const LINE_WIDTH = 1.4;   // 図形の線の太さ(gui_chart.py と同じ)
const RATE_COLOR = "#2563EB";
const NARROW = window.matchMedia("(max-width: 759px)");
const FONT = getComputedStyle(document.body).fontFamily;

const state = { chart: null, data: null, code: null, timeframe: "", bollinger: false, rsi: false, chartSeq: 0, listSeq: 0 };

async function get(path, params = {}) {
  let response;
  try {
    response = await fetch(`${path}?${new URLSearchParams(params)}`);
  } catch {
    throw new Error("PC につながりません。PC の電源と、fina_web.py が動いているかを確かめてください。");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function element(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text; // 銘柄名などは必ず文字として入れる(HTML として読ませない)
  return e;
}

const directionClass = (d) => (d > 0 ? "up" : d < 0 ? "down" : "");

// ---- 一覧 ----

function showList(rows, emptyText) {
  $("stocks").replaceChildren(...rows.map((row) => {
    const button = element("button");
    button.type = "button";
    button.dataset.code = row.code;
    const right = row.market === undefined ? (row.price ?? "データなし") : (row.has_data ? "" : "データなし");
    button.append(
      element("span", "name", row.name || row.display), element("span", "price", right),
      element("span", "code", row.market ? `${row.display}  ${row.market}` : row.display),
      element("span", `change ${directionClass(row.direction)}`, row.change ?? ""));
    button.addEventListener("click", () => { location.hash = encodeURIComponent(row.code); });
    const item = element("li");
    item.append(button);
    return item;
  }));
  markCurrent();
  message("list-message", rows.length ? "" : emptyText);
}

function message(id, text) {
  $(id).textContent = text;
  $(id).hidden = !text;
}

function markCurrent() {
  for (const b of $("stocks").querySelectorAll("button")) b.setAttribute("aria-current", String(b.dataset.code === state.code));
}

async function loadList() {
  const seq = ++state.listSeq; // 遅れて届いた前の問い合わせの結果で、上書きしないため
  const query = $("search").value.trim();
  try {
    const rows = query ? await get("api/search", { q: query }) : await get("api/group", { name: $("group").value });
    if (seq === state.listSeq) showList(rows, query ? "見つかりませんでした。" : "このグループには銘柄がありません。");
  } catch (e) {
    if (seq === state.listSeq) showList([], e.message);
  }
}

async function loadGroups() {
  try {
    const data = await get("api/groups");
    document.documentElement.style.setProperty("--up", data.up);
    document.documentElement.style.setProperty("--down", data.down);
    const before = $("group").value || localStorage.getItem("group");
    $("group").replaceChildren(...data.groups.map((g) => new Option(`${g.name}(${g.count})`, g.name)));
    const chosen = data.groups.find((g) => g.name === before) ?? data.groups.find((g) => g.count) ?? data.groups[0];
    $("group").value = chosen.name;
    await loadList();
  } catch (e) {
    showList([], e.message);
  }
}

// ---- 図形(PC で描いたもの。見るだけ) ----

class Drawings {
  constructor(chart, series, data) {
    Object.assign(this, { chart, series, data });
    const renderer = { draw: (target) => target.useMediaCoordinateSpace((scope) => this.draw(scope)) };
    this.views = [{ zOrder: () => "top", renderer: () => renderer }];
  }

  paneViews() { return this.views; }

  draw({ context: c, mediaSize }) {
    for (const d of this.data.drawings) {
      const at = ([i, price]) => [this.chart.timeScale().logicalToCoordinate(i), this.series.priceToCoordinate(price)];
      const points = d.points.map(at);
      if (points.some((p) => p[0] === null || p[1] === null)) continue;
      c.save();
      c.strokeStyle = c.fillStyle = d.color;
      c.lineWidth = LINE_WIDTH;
      c.font = `12px ${FONT}`;
      this[d.type](c, points, d, mediaSize, at);
      c.restore();
    }
  }

  line(c, points, dash = [], width = c.lineWidth) {
    c.save();
    c.setLineDash(dash);
    c.lineWidth = width;
    c.beginPath();
    points.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.stroke();
    c.restore();
  }

  fill(c, points, color, alpha) {
    c.save();
    c.fillStyle = color;
    c.globalAlpha = alpha;
    c.beginPath();
    points.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.fill();
    c.restore();
  }

  box([x0, y0], [x1, y1]) { return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]; }

  hline(c, [[, y]], d, size) { this.line(c, [[0, y], [size.width, y]]); }
  vline(c, [[x]], d, size) { this.line(c, [[x, 0], [x, size.height]]); }
  trend(c, points) { this.line(c, points); }

  rect(c, [a, b], d) {
    const box = this.box(a, b);
    this.fill(c, box, d.color, 0.12);
    this.line(c, [...box, box[0]]);
  }

  channel(c, points, d, size, at) {
    const [base, parallel] = d.lines.map((line) => line.map(at));
    this.fill(c, [...base, parallel[1], parallel[0]], d.color, 0.12);
    this.line(c, base);
    this.line(c, parallel);
    this.line(c, [0, 1].map((k) => [(base[k][0] + parallel[k][0]) / 2, (base[k][1] + parallel[k][1]) / 2]), [4, 3], 0.8);
  }

  path(c, points) {
    this.line(c, points);
    const [[x0, y0], [x1, y1]] = points.slice(-2);
    const angle = Math.atan2(y1 - y0, x1 - x0);
    const wing = (turn) => [x1 - 10 * Math.cos(angle + turn), y1 - 10 * Math.sin(angle + turn)];
    this.fill(c, [[x1, y1], wing(0.4), wing(-0.4)], c.fillStyle, 1);
  }

  fib(c, points, d, size) {
    this.line(c, points, [4, 3], 0.8);
    const left = Math.min(points[0][0], points[1][0]);
    if (left > size.width) return;
    c.textAlign = "right";
    for (const level of d.levels) {
      const y = this.series.priceToCoordinate(level.price);
      this.line(c, [[left, y], [size.width, y]], [], 1);
      c.fillText(level.label, size.width - 4, y - 3);
    }
  }

  position(c, [entry, target, stop], d, size) {
    const [up, down] = this.data.colors;
    this.fill(c, this.box(entry, target), up, 0.2);
    this.fill(c, this.box(entry, stop), down, 0.2);
    c.strokeStyle = "#787b86";
    this.line(c, [entry, [target[0], entry[1]]]);
    const center = (entry[0] + target[0]) / 2;
    const style = getComputedStyle(document.documentElement);
    const rows = [[d.labels[0], entry[1] + 4, "#1F2937"],
      [d.labels[1], target[1] + (target[1] <= entry[1] ? -5 : 13), style.getPropertyValue("--up")],
      [d.labels[2], stop[1] + (stop[1] < entry[1] ? -5 : 13), style.getPropertyValue("--down")]];
    c.textAlign = "center";
    for (const [text, y, color] of rows) {
      const width = c.measureText(text).width + 4;
      // 箱が見えている間は、文字がチャートの端で切れないように寄せる
      const visible = target[0] > 0 && entry[0] < size.width;
      const x = visible ? Math.max(width / 2, Math.min(size.width - width / 2, center)) : center;
      c.fillStyle = "rgba(255,255,255,0.75)";
      c.fillRect(x - width / 2, y - 11, width, 14);
      c.fillStyle = color;
      c.fillText(text, x, y);
    }
  }

  long(...args) { this.position(...args); }
  short(...args) { this.position(...args); }

  text(c, [[x, y]], d) {
    d.text.split("\n").forEach((line, i) => c.fillText(line, x, y + 12 + i * 16));
  }
}

// ---- チャート ----

const number = (value, digits) => value.toLocaleString("ja-JP", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const short = (v) => (v >= 1e8 ? `${number(v / 1e8, 1)}億` : v >= 1e4 ? `${number(v / 1e4, 0)}万` : number(v, 0));

function drawChart(keepView) {
  const d = state.data;
  const view = keepView && state.chart ? state.chart.timeScale().getVisibleLogicalRange() : null;
  state.chart?.remove();
  const chart = state.chart = LC.createChart($("chart"), {
    autoSize: true,
    layout: { background: { color: "#FFFFFF" }, textColor: "#1F2937", fontFamily: FONT, panes: { separatorColor: "#E5E7EB" } },
    grid: { vertLines: { color: "#F0F2F5" }, horzLines: { color: "#F0F2F5" } },
    localization: { locale: "ja-JP", dateFormat: "yyyy/MM/dd" },
    crosshair: { mode: LC.CrosshairMode.Normal },
    rightPriceScale: { borderColor: "#E5E7EB" },
    timeScale: { borderColor: "#E5E7EB", minBarSpacing: 0.5 },
  });
  const [up, down] = d.colors;
  const all = [...d.times, ...d.future];
  // 計算できない足も「値なし」で入れて、足の番号を全部の線でそろえる
  const points = (values, extra) => all.map((time, i) =>
    (i < values.length && values[i] !== null ? { time, value: values[i], ...extra?.(i) } : { time }));
  const priceFormat = { type: "custom", minMove: 10 ** -d.digits, formatter: (v) => number(v, d.digits) };
  const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
  const addLine = (line, pane, format) => {
    const series = chart.addSeries(LC.LineSeries,
      { color: line.color, lineWidth: Math.max(1, Math.round(line.width)), priceFormat: format, ...quiet }, pane);
    series.setData(points(line.values));
    return series;
  };

  let main;
  if (d.rate) { // 金利は折れ線(gui_chart.py と同じ)
    main = chart.addSeries(LC.LineSeries, { color: RATE_COLOR, lineWidth: 2, priceFormat });
    main.setData(points(d.close));
  } else {
    main = chart.addSeries(LC.CandlestickSeries, {
      upColor: up, borderUpColor: up, wickUpColor: up, downColor: down, borderDownColor: down, wickDownColor: down, priceFormat,
    });
    main.setData(all.map((time, i) => (i < d.times.length
      ? { time, open: d.open[i], high: d.high[i], low: d.low[i], close: d.close[i] } : { time })));
  }
  for (const line of d.sma) addLine(line, 0, priceFormat);
  if (state.bollinger) for (const line of d.bollinger) addLine(line, 0, priceFormat);
  main.attachPrimitive(new Drawings(chart, main, d));

  let pane = 0;
  if (d.volume) {
    const format = { type: "custom", minMove: 1, formatter: short };
    const bars = chart.addSeries(LC.HistogramSeries, { priceFormat: format, ...quiet }, ++pane);
    bars.setData(points(d.volume.values, (i) => ({ color: (d.close[i] >= d.open[i] ? up : down) + "99" })));
    addLine(d.volume.ma, pane, format);
  }
  if (state.rsi) {
    const format = { type: "custom", minMove: 0.01, formatter: (v) => number(v, 0) };
    const lines = (++pane, d.rsi.lines.map((line) => addLine(line, pane, format)));
    lines[0].applyOptions({ autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) });
    for (const price of d.rsi.levels) {
      lines[0].createPriceLine({ price, color: "#9CA3AF", lineWidth: 1, lineStyle: LC.LineStyle.Dashed, axisLabelVisible: false });
    }
  }
  chart.panes().forEach((p, i) => p.setStretchFactor(i ? 1 : 4));
  chart.subscribeCrosshairMove((e) => showInfo(e.logical === undefined ? undefined : Math.round(e.logical)));
  if (view) chart.timeScale().setVisibleLogicalRange(view);
  else showLatest();
  showInfo();
}

function showLatest() {
  // スマホの幅では足が細くなりすぎるので、最初に出す本数を減らす
  let [from, to] = state.data.view;
  if (NARROW.matches && to <= state.data.times.length + 4) from = Math.max(from, to - 70);
  state.chart.priceScale("right").applyOptions({ autoScale: true });
  state.chart.timeScale().setVisibleLogicalRange({ from, to });
}

function showInfo(i = state.data.times.length - 1) {
  const d = state.data;
  if (i < 0) return;
  if (i >= d.times.length) {
    const date = d.future[i - d.times.length];
    $("info").textContent = date ? `${date.replaceAll("-", "/")} ごろ(${i - d.times.length + 1} 本先)` : "";
    return;
  }
  const price = (v) => number(v, d.digits);
  const parts = [d.times[i].replaceAll("-", "/")];
  if (d.rate) parts.push(`利回り ${price(d.close[i])}%`);
  else parts.push(`始 ${price(d.open[i])}`, `高 ${price(d.high[i])}`, `安 ${price(d.low[i])}`, `終 ${price(d.close[i])}`);
  if (d.volume) parts.push(`出来高 ${short(d.volume.values[i])}`);
  const lines = [...d.sma, ...(state.bollinger ? d.bollinger : []), ...(state.rsi ? [d.rsi.lines[0]] : [])];
  $("info").replaceChildren(parts.join("  "), ...lines.filter((l) => l.values[i] !== null).map((l) => {
    const e = element("span", "", `  ${l.label} ${l === d.rsi.lines[0] ? number(l.values[i], 1) : price(l.values[i])}`);
    e.style.color = l.color;
    return e;
  }));
}

function showButtons() {
  for (const b of $("timeframes").children) b.setAttribute("aria-pressed", String(b.dataset.timeframe === state.data?.timeframe));
  $("bollinger").setAttribute("aria-pressed", String(state.bollinger));
  $("rsi").setAttribute("aria-pressed", String(state.rsi));
}

async function loadChart(keepView = false) {
  const seq = ++state.chartSeq;
  const code = state.code;
  try {
    const data = await get("api/chart", { code, timeframe: state.timeframe });
    if (seq !== state.chartSeq) return;
    if (state.timeframe === "") state.bollinger = data.bollinger_on; // 銘柄を開いたときは、PC で保存した表示に合わせる
    state.data = data;
    state.timeframe = data.timeframe;
    document.title = `${data.name || data.display} - トレキャン`;
    $("name").textContent = `${data.display} ${data.name}`;
    $("quote").replaceChildren(`${data.price}  `, element("span", directionClass(data.direction), data.change),
      `  ${data.date.replaceAll("-", "/")}`);
    document.body.classList.remove("no-chart");
    message("chart-message", "");
    showButtons();
    drawChart(keepView);
  } catch (e) {
    if (seq !== state.chartSeq) return;
    if (keepView) { $("info").textContent = e.message; return; } // 読み直しの失敗では、今のチャートを消さない
    state.data = null;
    state.chart?.remove();
    state.chart = null;
    document.body.classList.add("no-chart");
    message("chart-message", e.message);
  }
}

// ---- 操作 ----

function openFromHash() {
  let code = "";
  try { code = decodeURIComponent(location.hash.slice(1)); } catch { /* 壊れたアドレスは一覧を出す */ }
  document.body.classList.toggle("show-chart", Boolean(code));
  if (!code) { document.title = "トレキャン"; loadList(); return; } // 一覧に戻ったら、株価を読み直す
  if (code === state.code && state.data) { loadChart(true); return; } // 同じ銘柄でも、PC での変更を読み直す
  state.code = code;
  state.timeframe = "";
  markCurrent();
  loadChart();
}

let searchTimer;
$("search").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 200); });
$("group").addEventListener("change", () => {
  localStorage.setItem("group", $("group").value);
  $("search").value = "";
  loadList();
});
$("back").addEventListener("click", () => { location.hash = ""; });
$("timeframes").addEventListener("click", (e) => {
  if (!e.target.dataset.timeframe) return;
  state.timeframe = e.target.dataset.timeframe;
  loadChart();
});
for (const key of ["bollinger", "rsi"]) {
  $(key).addEventListener("click", () => {
    if (!state.data) return;
    state[key] = !state[key];
    showButtons();
    drawChart(true);
  });
}
$("latest").addEventListener("click", () => state.data && showLatest());
window.addEventListener("hashchange", openFromHash);
// ほかのアプリから戻ってきたら、PC での変更(株価・図形・ウォッチリスト)を読み直す
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  loadGroups();
  if (state.data) loadChart(true);
});

document.body.classList.add("no-chart");
loadGroups();
openFromHash();
