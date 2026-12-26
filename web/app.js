// トレキャンのブラウザ版の画面。データは fina_web.py の /api/ から受け取る(計算は PC の Python がする)。
"use strict";

const $ = (id) => document.getElementById(id);
const LC = LightweightCharts;
const TIMEOUT = 15000;    // PC の返事を待つ時間(ミリ秒)
const RATE_COLOR = "#2563EB";
const NARROW = window.matchMedia("(max-width: 759px)");
const FONT = getComputedStyle(document.body).fontFamily;

const state = { chart: null, data: null, code: null, timeframe: "", bollinger: false, rsi: false, chartSeq: 0, listSeq: 0, canDraw: false,
  mode: "", grid: "" }; // mode: "" リスト / "single" 一覧 / "multi" マルチタイム、grid: 今並べているサムネイルの中身

async function request(path, options) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), TIMEOUT);
  let response, data;
  try {
    response = await fetch(path, { ...options, signal: abort.signal });
    data = await response.json();
  } catch {
    throw new Error("PC につながりません。PC の電源と、fina_web.py が動いているかを確かめてください。");
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) throw Object.assign(new Error(data.error), { status: response.status });
  return data;
}

const get = (path, params = {}) => request(`${path}?${new URLSearchParams(params)}`);
const post = (path, body) => request(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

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
  const group = $("group").value;
  const mode = state.mode;
  if (!query && !group) return; // グループの名前がまだ届いていない(loadGroups が後で読む)
  document.body.classList.toggle("searching", Boolean(query)); // 探している間は、スマホでも結果をリストで出す
  try {
    const rows = query ? await get("api/search", { q: query }) : await get("api/group", { name: group, mode });
    if (seq !== state.listSeq) return;
    const empty = "このグループには銘柄がありません。";
    showList(rows, query ? "見つかりませんでした。" : empty);
    if (!query && mode) showGrid(rows, group, mode, empty);
  } catch (e) {
    if (seq !== state.listSeq) return;
    showList([], e.message);
    if (!query && mode) showGrid([], group, mode, e.message);
  }
}

// ---- サムネイル(一覧・マルチタイム) ----

const MARKS = { heart: ["♥", "ハート"], up: ["▲", "上げ"], down: ["▼", "下げ"] }; // gui_thumbgrid.py と同じ

function thumbnailCell(row, mode) {
  const cell = element("a");
  cell.href = `#${encodeURIComponent(row.code)}`;
  const picture = element("span", "picture");
  const note = element("span", "note", row.thumbnail ? "チャートを作成中…" : "株価データがありません");
  picture.append(note);
  if (row.thumbnail) {
    const image = element("img");
    image.alt = "";
    image.loading = "lazy"; // 見えるところから順に読む
    image.addEventListener("load", () => note.remove());
    image.addEventListener("error", () => {
      image.remove();
      note.textContent = "画像を読めませんでした";
      state.grid = ""; // 次に読み直すときに、もう一度試す
    });
    image.src = `api/thumbnail?${new URLSearchParams({ code: row.code, mode, v: row.thumbnail })}`;
    picture.append(image);
  }
  const marks = element("span", "marks");
  marks.append(...row.marks.map((name) => {
    const mark = element("span", name, MARKS[name][0]);
    mark.setAttribute("role", "img");
    mark.setAttribute("aria-label", MARKS[name][1]);
    return mark;
  }));
  const title = element("span", "name", row.name ? `${row.name}(${row.display})` : row.display);
  const quote = element("span", "quote", row.price === null ? "" : `${row.label} ${row.price}`);
  quote.append(element("strong", directionClass(row.direction) || "flat", row.change));
  cell.append(picture, marks, title, quote);
  return cell;
}

function showGrid(rows, group, mode, emptyText) {
  message("grid-message", rows.length ? "" : emptyText);
  const now = JSON.stringify([group, mode, rows]);
  if (now === state.grid) return; // 何も変わっていなければ、並べ直さない(スクロールの位置もそのまま)
  const moved = !state.grid.startsWith(JSON.stringify([group, mode]).slice(0, -1)); // 別のグループ・表示なら先頭から
  state.grid = now;
  $("grid").classList.toggle("multi", mode === "multi");
  $("grid").replaceChildren(...rows.map((row) => thumbnailCell(row, mode)));
  if (moved) $("grid-view").scrollTop = 0;
}

function setMode(mode) {
  state.mode = ["single", "multi"].includes(mode) ? mode : "";
  document.body.classList.toggle("grid", Boolean(state.mode));
  for (const b of $("modes").children) b.setAttribute("aria-pressed", String(b.dataset.mode === state.mode));
}

// PC の幅でチャートを開いているときに、グループか並べ方を選んだら、サムネイルに戻す
function reloadList() {
  if (state.mode && location.hash.length > 1) location.hash = ""; // openFromHash が読み直す
  else loadList();
}

async function loadGroups() {
  try {
    const data = await get("api/groups");
    document.documentElement.style.setProperty("--up", data.up);
    document.documentElement.style.setProperty("--down", data.down);
    state.canDraw = data.can_draw;
    document.documentElement.style.setProperty("--mark-up", data.mark_colors[0]);
    document.documentElement.style.setProperty("--mark-down", data.mark_colors[1]);
    document.documentElement.style.setProperty("--columns", data.columns);
    document.documentElement.style.setProperty("--phone-columns", Math.min(data.columns, 2)); // 3 列では小さすぎる
    const before = $("group").value || localStorage.getItem("group");
    $("group").replaceChildren(...data.groups.map((g) => new Option(`${g.name}(${g.count})`, g.name)));
    const chosen = data.groups.find((g) => g.name === before) ?? data.groups.find((g) => g.count) ?? data.groups[0];
    $("group").value = chosen.name;
    await loadList();
  } catch (e) {
    showList([], e.message);
    if (state.mode) showGrid([], "", state.mode, e.message);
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
  Draw.attach(chart, main);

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
    if (keepView && Draw.busy()) return; // 図形を動かしている・保存している間は、読み直さない
    if (state.timeframe === "") state.bollinger = data.bollinger_on; // 銘柄を開いたときは、PC で保存した表示に合わせる
    if (!keepView) Draw.cancel(); // 足の番号が変わるので、描きかけの図形は取り消す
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
  Draw.close();
  markCurrent();
  loadChart();
}

let searchTimer;
$("search").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 200); });
$("group").addEventListener("change", () => {
  localStorage.setItem("group", $("group").value);
  $("search").value = "";
  reloadList();
});
$("modes").addEventListener("click", (e) => {
  if (e.target.dataset.mode === undefined) return;
  setMode(e.target.dataset.mode);
  localStorage.setItem("mode", state.mode);
  $("search").value = "";
  reloadList();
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
setMode(localStorage.getItem("mode"));
document.addEventListener("DOMContentLoaded", () => { // draw.js も読み込んでから始める
  loadGroups();
  openFromHash();
});
