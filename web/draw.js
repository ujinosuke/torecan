// 図形: 表示・作図・選択・移動・削除。形と操作の決まりは PC の gui_chart.py に合わせる。
// 点は [足の番号, 価格] で扱い、日付との変換と保存は fina_web.py がする。
"use strict";

const Draw = (() => {
  const LINE_WIDTH = 1.4;
  const POSITION_BARS = 20, POSITION_RISK = 0.1, POSITION_REWARD = 2;
  const TAP_MOVE = 8, TAP_TIME = 500;   // これより動いた・長く押したものは、タップとみなさない(ピクセル・ミリ秒)
  const PICK = { mouse: 6, touch: 16 }; // 図形を選ぶときの許容距離(指は太いので広くする)
  const HANDLE = { mouse: 9, touch: 24 };
  const TOOLS = { // 種類 -> [表示名, 点ごとの案内]
    cursor: ["選ぶ・動かす", []],
    hline: ["水平線", ["線を引く高さをタップしてください。"]],
    vline: ["垂直線", ["線を引く日をタップしてください。"]],
    trend: ["トレンドライン", ["始点をタップしてください。", "終点をタップしてください。"]],
    rect: ["矩形", ["角をタップしてください。", "反対の角をタップしてください。"]],
    channel: ["平行チャンネル", ["基準線の始点をタップしてください。", "基準線の終点をタップしてください。", "平行線の位置をタップしてください。"]],
    path: ["パス", null], // 「完了」を押すまで何点でも
    fib: ["フィボナッチ", ["始点(100%)をタップしてください。", "終点(0%)をタップしてください。"]],
    long: ["ロング", ["エントリーの位置をタップしてください。"]],
    short: ["ショート", ["エントリーの位置をタップしてください。"]],
    text: ["メモ", ["メモを置く所をタップしてください。"]],
  };
  const isPosition = (kind) => kind === "long" || kind === "short";

  const s = {
    on: false, tool: "cursor", color: null,
    draft: null,      // 描きかけの図形
    preview: null,    // マウスの位置にある次の点
    selected: null,   // 選んでいる図形の id
    drag: null,       // 動かしている図形
    saving: false, error: "",
  };
  let chart, series, redraw = () => {};
  const textBoxes = new Map(); // メモの id -> 文字の範囲(当たり判定に使う)

  const list = () => state.data?.drawings ?? [];
  const current = () => list().find((d) => d.id === s.selected);
  const priceText = (v) => number(v, state.data.digits) + (state.data.rate ? "%" : "");
  const signed = (v, digits) => (v >= 0 ? "+" : "") + v.toFixed(digits);
  const changeText = (v, base) => (state.data.rate ? `${signed((v - base) * 100, 1)}bp` : base ? `${signed((v / base - 1) * 100, 2)}%` : "");
  const toPixel = ([i, price]) => [chart.timeScale().logicalToCoordinate(i), series.priceToCoordinate(price)];

  // ---- 形の計算(core_chartstore.py と同じ) ----

  function channelLines([[x0, y0], [x1, y1], [x2, y2]]) {
    const offset = y2 - (x1 !== x0 ? y0 + (y1 - y0) * (x2 - x0) / (x1 - x0) : y0);
    return [[[x0, y0], [x1, y1]], [[x0, y0 + offset], [x1, y1 + offset]]];
  }

  const fibLines = ([[, start], [, end]]) => state.data.draw.fib_levels.map((level) => [level, end + (start - end) * level]);

  const handlesOf = (d) => (isPosition(d.type) ? [...d.points, [d.points[1][0], d.points[0][1]]] : d.points);

  // ---- 表示 ----

  const paint = {
    line(c, points, dash = [], width = c.lineWidth) {
      c.save();
      c.setLineDash(dash);
      c.lineWidth = width;
      c.beginPath();
      points.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
      c.stroke();
      c.restore();
    },
    fill(c, points, color, alpha) {
      c.save();
      c.fillStyle = color;
      c.globalAlpha = alpha;
      c.beginPath();
      points.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
      c.fill();
      c.restore();
    },
    dots(c, points, color) {
      c.save();
      c.fillStyle = "#FFFFFF";
      c.strokeStyle = color;
      c.lineWidth = 2;
      for (const [x, y] of points) {
        c.beginPath();
        c.arc(x, y, 6, 0, 2 * Math.PI);
        c.fill();
        c.stroke();
      }
      c.restore();
    },
  };
  const box = ([x0, y0], [x1, y1]) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];

  const shapes = {
    hline(c, [[, y]], d, size) { paint.line(c, [[0, y], [size.width, y]]); },
    vline(c, [[x]], d, size) { paint.line(c, [[x, 0], [x, size.height]]); },
    trend(c, points) { paint.line(c, points); },
    rect(c, [a, b], d) {
      const corners = box(a, b);
      paint.fill(c, corners, d.color, 0.12);
      paint.line(c, [...corners, corners[0]]);
    },
    channel(c, points, d) {
      const [base, parallel] = channelLines(d.points).map((line) => line.map(toPixel));
      paint.fill(c, [...base, parallel[1], parallel[0]], d.color, 0.12);
      paint.line(c, base);
      paint.line(c, parallel);
      paint.line(c, [0, 1].map((k) => [(base[k][0] + parallel[k][0]) / 2, (base[k][1] + parallel[k][1]) / 2]), [4, 3], 0.8);
    },
    path(c, points, d) {
      paint.line(c, points);
      const [[x0, y0], [x1, y1]] = points.slice(-2);
      const angle = Math.atan2(y1 - y0, x1 - x0);
      const wing = (turn) => [x1 - 10 * Math.cos(angle + turn), y1 - 10 * Math.sin(angle + turn)];
      paint.fill(c, [[x1, y1], wing(0.4), wing(-0.4)], d.color, 1);
    },
    fib(c, points, d, size) {
      paint.line(c, points, [4, 3], 0.8);
      const left = Math.min(points[0][0], points[1][0]);
      if (left > size.width) return;
      c.textAlign = "right";
      for (const [level, price] of fibLines(d.points)) {
        const y = series.priceToCoordinate(price);
        paint.line(c, [[left, y], [size.width, y]], [], 1);
        c.fillText(`${+(level * 100).toFixed(1)}%  ${priceText(price)}`, size.width - 4, y - 3);
      }
    },
    position(c, [entry, target, stop], d, size) {
      const [up, down] = state.data.colors;
      paint.fill(c, box(entry, target), up, 0.2);
      paint.fill(c, box(entry, stop), down, 0.2);
      c.strokeStyle = "#787b86";
      paint.line(c, [entry, [target[0], entry[1]]]);
      const [e, t, l] = d.points.map(([, price]) => price);
      const style = getComputedStyle(document.documentElement);
      const ratio = e !== l ? `  リスクリワード比 ${(Math.abs(t - e) / Math.abs(e - l)).toFixed(2)}` : "";
      const rows = [
        [`${TOOLS[d.type][0]} ${priceText(e)}${ratio}`, entry[1] + 4, "#1F2937"],
        [`目標 ${priceText(t)}  ${changeText(t, e)}`, target[1] + (target[1] <= entry[1] ? -5 : 13), style.getPropertyValue("--up")],
        [`損切り ${priceText(l)}  ${changeText(l, e)}`, stop[1] + (stop[1] < entry[1] ? -5 : 13), style.getPropertyValue("--down")]];
      const center = (entry[0] + target[0]) / 2;
      const visible = target[0] > 0 && entry[0] < size.width;
      c.textAlign = "center";
      for (const [text, y, color] of rows) {
        const width = c.measureText(text).width + 4;
        // 箱が見えている間は、文字がチャートの端で切れないように寄せる
        const x = visible ? Math.max(width / 2, Math.min(size.width - width / 2, center)) : center;
        c.fillStyle = "rgba(255,255,255,0.75)";
        c.fillRect(x - width / 2, y - 11, width, 14);
        c.fillStyle = color;
        c.fillText(text, x, y);
      }
    },
    long(...args) { shapes.position(...args); },
    short(...args) { shapes.position(...args); },
    text(c, [[x, y]], d) {
      const lines = d.text.split("\n");
      lines.forEach((line, i) => c.fillText(line, x, y + 12 + i * 16));
      textBoxes.set(d.id, [x, y, x + Math.max(...lines.map((line) => c.measureText(line).width)), y + lines.length * 16]);
    },
  };

  function render({ context: c, mediaSize }) {
    if (!state.data) return;
    textBoxes.clear();
    const one = (d, draft) => {
      const points = d.points.map(toPixel);
      if (points.some((p) => p[0] === null || p[1] === null)) return;
      c.save();
      c.strokeStyle = c.fillStyle = d.color;
      c.lineWidth = LINE_WIDTH;
      c.font = `12px ${FONT}`;
      if (!draft || draftReady(d)) shapes[d.type](c, points, d, mediaSize);
      else if (points.length > 1) paint.line(c, points);
      c.restore();
      if (draft || (s.on && d.id === s.selected)) paint.dots(c, handlesOf(d).map(toPixel), d.color);
    };
    for (const d of list()) one(s.drag && d.id === s.drag.id ? { ...d, points: s.drag.points } : d);
    if (s.draft) one(s.preview ? { ...s.draft, points: [...s.draft.points, s.preview] } : s.draft, true);
  }

  function attach(newChart, newSeries) {
    chart = newChart;
    series = newSeries;
    const renderer = { draw: (target) => target.useMediaCoordinateSpace(render) };
    const views = [{ zOrder: () => "top", renderer: () => renderer }];
    series.attachPrimitive({
      paneViews: () => views,
      attached: ({ requestUpdate }) => { redraw = requestUpdate; },
    });
    if (s.selected && !current()) s.selected = null;
    s.color ??= localStorage.getItem("draw-color") || state.data.draw.color;
    showBar();
  }

  // ---- 操作の欄 ----

  const needed = (kind) => TOOLS[kind][1]?.length ?? Infinity;
  /** 描きかけの図形が、保存できるだけの点を持っているか。 */
  const draftReady = (d) => d.points.length >= (d.type === "path" ? 2 : isPosition(d.type) ? 3 : needed(d.type)) && (d.type !== "text" || Boolean(d.text));

  function hint() {
    if (s.error) return s.error;
    if (s.saving) return "保存しています…";
    if (s.draft?.type === "path" || s.tool === "path") {
      const count = s.draft?.points.length ?? 0;
      return count < 2 ? "点を順にタップしてください。" : "続けてタップするか、「完了」を押してください。";
    }
    if (s.draft && draftReady(s.draft)) return "まだ保存していません。「完了」を押してください。";
    if (s.tool !== "cursor") return TOOLS[s.tool][1][s.draft?.points.length ?? 0] ?? "";
    if (s.selected) return "図形や丸い印をドラッグすると動かせます。";
    return "図形をタップして選ぶか、種類を選んで描いてください。";
  }

  function showBar() {
    $("draw").setAttribute("aria-pressed", String(s.on));
    $("draw-bar").hidden = !s.on;
    document.body.classList.toggle("drawing", s.on);
    if (!s.on || !state.data) { redraw(); return; }
    $("tool").value = s.tool;
    const color = current()?.color ?? s.color;
    const colors = state.data.draw.colors;
    if ($("colors").childElementCount !== colors.length) {
      $("colors").replaceChildren(...colors.map((value, i) => {
        const button = element("button");
        button.type = "button";
        button.style.setProperty("--color", value);
        button.dataset.color = value;
        button.setAttribute("aria-label", `色 ${i + 1}`);
        return button;
      }));
    }
    for (const b of $("colors").children) b.setAttribute("aria-pressed", String(b.dataset.color === color));
    $("draw-hint").textContent = hint();
    $("draw-hint").classList.toggle("error", Boolean(s.error));
    $("draw-done").hidden = !(s.draft && draftReady(s.draft));
    $("draw-cancel").hidden = !s.draft;
    $("draw-text").hidden = Boolean(s.draft) || current()?.type !== "text";
    $("draw-delete").hidden = Boolean(s.draft) || !current();
    for (const b of $("draw-actions").children) b.disabled = s.saving;
    redraw();
  }

  function cancel() {
    s.draft = s.preview = s.drag = null;
    s.error = "";
    showBar();
  }

  function close() {
    Object.assign(s, { on: false, tool: "cursor", selected: null });
    cancel();
  }

  /** 入力の画面。決まった値(やめたら null)を返す。check が文字を返したら、それを出して閉じない。 */
  function ask({ title, note = "", ok, field, value = "", check = async () => "" }) {
    const dialog = $("dialog"), form = dialog.querySelector("form"), input = $(`dialog-${field}`);
    $("dialog-title").textContent = title;
    $("dialog-note").textContent = note;
    $("dialog-error").textContent = "";
    $("dialog-ok").textContent = ok;
    for (const name of ["code", "text"]) $(`dialog-${name}`).hidden = name !== field;
    input.value = value;
    return new Promise((resolve) => {
      let result = null;
      form.onsubmit = async (e) => {
        e.preventDefault();
        $("dialog-ok").disabled = true;
        const error = await check(input.value);
        $("dialog-ok").disabled = false;
        if (error) { $("dialog-error").textContent = error; return; }
        result = input.value;
        dialog.close();
      };
      $("dialog-cancel").onclick = () => dialog.close();
      dialog.onclose = () => resolve(result);
      dialog.showModal();
      input.focus();
    });
  }

  async function pair() {
    const code = await ask({
      title: "この端末を登録", ok: "登録", field: "code",
      note: "PC の fina_web.py の画面に出ている 6 桁の番号を入れてください。最初の 1 回だけです。",
      check: async (value) => {
        try { await post("api/pair", { code: value }); return ""; } catch (e) { return e.message; }
      },
    });
    if (code !== null) state.canDraw = true;
    return code !== null;
  }

  // ---- 保存 ----

  /** 図形を 1 つ保存する。成功したら true。 */
  async function save(op, drawing, id) {
    const { code, timeframe, times } = state.data;
    s.saving = true;
    s.error = "";
    showBar();
    let failure = null;
    try {
      const result = await post("api/drawing", { code, timeframe, op, id, first: times[0], drawing });
      if (state.data.code === code && state.data.timeframe === timeframe) {
        state.data.drawings = result.drawings;
        s.selected = result.id;
      }
    } catch (e) {
      failure = e;
    }
    s.saving = false;
    s.drag = null;
    if (failure) {
      s.error = failure.message;
      if (failure.status === 401) {
        state.canDraw = false;
        if (await pair()) return save(op, drawing, id);
      } else if (failure.status === 409) {
        await loadChart(true);
        s.error = failure.message;
      }
    }
    showBar();
    return !failure;
  }

  async function saveDraft() {
    const draft = s.draft;
    s.preview = null;
    if (await save("add", draft) && s.draft === draft) {
      s.draft = null;
      s.tool = "cursor"; // PC と同じく、1 つ描いたら選択に戻す(すぐに点を直せる)
      showBar();
    }
  }

  const replace = (d, changes) => save("replace", { type: d.type, color: d.color, text: d.text, points: d.points, ...changes }, d.id);

  // ---- 作図 ----

  const clampIndex = (i) => Math.min(Math.max(Math.round(i), 0), state.data.draw.max_index);
  const pointAt = (x, y) => [clampIndex(chart.timeScale().coordinateToLogical(x)), series.coordinateToPrice(y)];

  /** ロング・ショートを置いたときの点(gui_chart.py の _position_points と同じ)。 */
  function positionPoints(kind, [i, price]) {
    const height = chart.panes()[0].getHeight();
    let risk = Math.abs(series.coordinateToPrice(0) - series.coordinateToPrice(height)) * POSITION_RISK;
    if (!state.data.rate && price > 0) risk = Math.min(risk, price / (POSITION_REWARD + 1));
    const side = kind === "long" ? 1 : -1;
    const right = clampIndex(i + POSITION_BARS);
    return [[i, price], [right, price + side * risk * POSITION_REWARD], [right, price - side * risk]];
  }

  async function addPoint(x, y) {
    const kind = s.tool;
    if (s.draft && kind !== "path" && draftReady(s.draft)) return; // 保存できなかった図形は「完了」か「取り消し」を待つ
    s.error = "";
    s.selected = null;
    s.preview = null;
    s.draft ??= { type: kind, color: s.color, text: "", points: [] };
    s.draft.points.push(pointAt(x, y));
    if (isPosition(kind)) s.draft.points = positionPoints(kind, s.draft.points[0]);
    if (kind === "text") {
      showBar();
      const text = await ask({ title: "メモ", ok: "置く", field: "text" });
      if (!s.draft) return;
      if (!text?.trim()) { cancel(); return; }
      s.draft.text = text;
    }
    if (kind !== "path" && draftReady(s.draft)) await saveDraft();
    else showBar();
  }

  // ---- 選択と移動 ----

  function segmentDistance([px, py], [ax, ay], [bx, by]) {
    const dx = bx - ax, dy = by - ay, length2 = dx * dx + dy * dy;
    const t = length2 ? Math.min(Math.max(((px - ax) * dx + (py - ay) * dy) / length2, 0), 1) : 0;
    return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
  }

  function hits(d, p, limit) {
    const points = d.points.map(toPixel);
    const inside = ([x0, y0], [x1, y1]) => p[0] >= Math.min(x0, x1) - limit && p[0] <= Math.max(x0, x1) + limit
      && p[1] >= Math.min(y0, y1) - limit && p[1] <= Math.max(y0, y1) + limit;
    if (d.type === "text") {
      const area = textBoxes.get(d.id);
      return Boolean(area) && inside(area.slice(0, 2), area.slice(2));
    }
    if (d.type === "hline") return Math.abs(p[1] - points[0][1]) <= limit;
    if (d.type === "vline") return Math.abs(p[0] - points[0][0]) <= limit;
    if (d.type === "rect") return inside(points[0], points[1]);
    if (isPosition(d.type)) return inside(points[1], [points[0][0], points[2][1]]);
    if (d.type === "fib" && p[0] >= Math.min(points[0][0], points[1][0]) - limit
      && fibLines(d.points).some(([, price]) => Math.abs(p[1] - series.priceToCoordinate(price)) <= limit)) return true;
    let segments = points.slice(1).map((point, i) => [points[i], point]);
    if (d.type === "channel") {
      segments = channelLines(d.points).map((line) => line.map(toPixel));
      const [[a, b], [e, f]] = segments;
      if (b[0] !== a[0] && p[0] >= Math.min(a[0], b[0]) && p[0] <= Math.max(a[0], b[0])) {
        const t = (p[0] - a[0]) / (b[0] - a[0]);
        const y0 = a[1] + (b[1] - a[1]) * t, y1 = e[1] + (f[1] - e[1]) * t;
        if (p[1] >= Math.min(y0, y1) && p[1] <= Math.max(y0, y1)) return true;
      }
    }
    return segments.some(([a, b]) => segmentDistance(p, a, b) <= limit);
  }

  function handleAt(d, p, limit) {
    if (d.points.length < 2) return null; // 点が 1 つの図形は、図形全体の移動と同じ
    const distances = handlesOf(d).map(toPixel).map(([x, y]) => Math.hypot(p[0] - x, p[1] - y));
    const nearest = Math.min(...distances);
    return nearest <= limit ? distances.indexOf(nearest) : null;
  }

  /** つかんだ所からの動き(足の本数, 価格)を、図形の点に反映する(gui_chart.py の _move_drawing と同じ)。 */
  function movedPoints(d, handle, di, dp) {
    if (handle === null) {
      const step = Math.max(di, -Math.min(...d.points.map(([i]) => i)));
      return d.points.map(([i, price]) => [clampIndex(i + step), price + dp]);
    }
    const [i, price] = handlesOf(d)[handle];
    let x = clampIndex(i + di), y = price + dp;
    if (!isPosition(d.type)) return d.points.map((point, n) => (n === handle ? [x, y] : point));
    // ロング・ショート: 目標と損切りがエントリーをまたがないように、右端が左端より左に来ないようにする
    const [entry, target, stop] = d.points;
    const gap = Math.abs(entry[1]) * 1e-4 || 1e-6, side = d.type === "long" ? 1 : -1;
    if (handle === 0) {
      const low = Math.min(target[1], stop[1]), high = Math.max(target[1], stop[1]);
      x = Math.min(x, target[0] - 1);
      y = Math.min(Math.max(y, low + gap), high - gap);
      return [[Math.max(x, 0), y], target, stop];
    }
    if (handle === 1) return [entry, [target[0], side * Math.max(side * y, side * entry[1] + gap)], stop];
    if (handle === 2) return [entry, target, [stop[0], side * Math.min(side * y, side * entry[1] - gap)]];
    x = Math.max(x, entry[0] + 1);
    return [entry, [x, target[1]], [x, stop[1]]];
  }

  // ---- 指とマウス ----

  const pointers = new Set();
  let press = null; // 押し始めた所(タップの判定に使う)

  function position(e) {
    const area = $("chart").getBoundingClientRect();
    return [e.clientX - area.left, e.clientY - area.top];
  }
  const onPrice = ([x, y]) => x >= 0 && y >= 0 && x < chart.timeScale().width() && y < chart.panes()[0].getHeight();
  const reach = (limits, e) => (e.pointerType === "mouse" ? limits.mouse : limits.touch);

  function down(e) {
    pointers.add(e.pointerId);
    if (!s.on || !state.data || s.saving) return;
    if (pointers.size > 1) { // 2 本の指は拡大・縮小
      press = null;
      return;
    }
    const p = position(e);
    if (e.button !== 0 || !onPrice(p)) return;
    press = { p, time: e.timeStamp, id: e.pointerId };
    const d = s.tool === "cursor" ? current() : null;
    if (!d) return;
    const handle = handleAt(d, p, reach(HANDLE, e));
    if (handle === null && !hits(d, p, reach(PICK, e))) return;
    s.drag = { id: d.id, handle, d, points: d.points, start: [chart.timeScale().coordinateToLogical(p[0]), series.coordinateToPrice(p[1])], moved: false };
  }

  function move(e) {
    if (!s.on || !state.data) return;
    const p = position(e);
    if (press?.id === e.pointerId && Math.hypot(p[0] - press.p[0], p[1] - press.p[1]) > TAP_MOVE) press.moved = true;
    if (s.drag && !s.saving && press?.id === e.pointerId && press.moved) {
      const [i, price] = s.drag.start;
      s.drag.points = movedPoints(s.drag.d, s.drag.handle, Math.round(chart.timeScale().coordinateToLogical(p[0]) - i),
        series.coordinateToPrice(p[1]) - price);
      s.drag.moved = true;
      const [at, value] = handlesOf({ ...s.drag.d, points: s.drag.points })[s.drag.handle ?? 0];
      const date = [...state.data.times, ...state.data.future][at];
      $("draw-hint").textContent = `${date ? date.replaceAll("-", "/") : `${at - state.data.times.length + 1} 本先`}  ${priceText(value)}`;
      redraw();
    } else if (e.pointerType === "mouse" && s.draft && !s.saving && !draftComplete()) {
      s.preview = onPrice(p) ? pointAt(...p) : null;
      redraw();
    }
  }
  const draftComplete = () => s.draft.type !== "path" && s.draft.points.length >= needed(s.draft.type);

  function up(e) {
    pointers.delete(e.pointerId);
    const started = press;
    if (started?.id !== e.pointerId) return;
    press = null;
    if (s.drag) {
      if (s.drag.moved && e.type === "pointerup") {
        replace(s.drag.d, { points: s.drag.points });
        return;
      }
      s.drag = null;
      showBar();
    }
    if (started.moved || e.type !== "pointerup" || e.timeStamp - started.time > TAP_TIME) return;
    if (s.tool !== "cursor") { addPoint(...started.p); return; }
    // 重なっているときは、後から描いたものを選ぶ
    const picked = list().findLast((d) => hits(d, started.p, reach(PICK, e)));
    s.selected = picked?.id ?? null;
    s.error = "";
    showBar();
  }

  $("chart").addEventListener("pointerdown", down, true);
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  window.addEventListener("pointercancel", up);
  // 図形を動かしている間は、チャートを動かさない(チャートの部品に届く前に止める)
  for (const type of ["mousedown", "touchstart"]) {
    $("chart").addEventListener(type, (e) => {
      if (!s.drag) return;
      e.stopPropagation();
      if (e.cancelable) e.preventDefault();
    }, { capture: true, passive: false });
  }

  $("tool").replaceChildren(...Object.entries(TOOLS).map(([kind, [label]]) => new Option(label, kind)));
  $("tool").addEventListener("change", () => {
    s.tool = $("tool").value;
    s.selected = null;
    cancel();
  });
  $("colors").addEventListener("click", (e) => {
    const { color } = e.target.dataset;
    if (!color || s.saving) return;
    s.color = color;
    localStorage.setItem("draw-color", color);
    if (s.draft) s.draft.color = color;
    const d = current();
    if (d && !s.draft && d.color !== color) replace(d, { color });
    else showBar();
  });
  $("draw").addEventListener("click", async () => {
    if (!state.data) return;
    if (s.on) { close(); return; }
    if (!state.canDraw && !await pair()) return;
    s.on = true;
    showBar();
  });
  $("draw-done").addEventListener("click", saveDraft);
  $("draw-cancel").addEventListener("click", cancel);
  const remove = () => { const d = current(); if (d && !s.saving && !s.draft) save("delete", undefined, d.id); };
  $("draw-delete").addEventListener("click", remove);
  $("draw-text").addEventListener("click", async () => {
    const d = current();
    const text = await ask({ title: "メモ", ok: "保存", field: "text", value: d.text });
    if (text === null || text === d.text) return;
    if (text.trim()) replace(d, { text });
    else save("delete", undefined, d.id); // 空にしたメモは消す(PC と同じ)
  });
  window.addEventListener("keydown", (e) => {
    if (!s.on || document.querySelector("dialog[open]") || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.key === "Escape") { if (s.draft) cancel(); else { s.selected = null; showBar(); } }
    if (e.key === "Delete" || e.key === "Backspace") remove();
    if (e.key === "Enter" && e.target.tagName !== "BUTTON" && s.draft && draftReady(s.draft) && !s.saving) saveDraft();
  });

  return { attach, pair, cancel, close, busy: () => Boolean(s.drag || s.saving) };
})();
