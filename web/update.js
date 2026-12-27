// 株価の更新。取るのは PC で、この画面は始める・中止する・進み具合と結果を見るだけ(閉じても更新は続く)。
"use strict";

const Update = (() => {
  const ACTIVE_WAIT = 1500; // 更新中に、進み具合を聞く間隔(ミリ秒)
  let now = null;           // /api/update の今の答え
  let timer = null;
  let asking = false;

  const active = (u) => Boolean(u && (u.state === "running" || u.other));
  const time = (text) => text.slice(5, 16).replace("-", "/").replace("T", " ");

  function describe(u) {
    if (u.state === "running") {
      const target = u.target === "priority" ? "対象: ウォッチリスト・保有銘柄\n" : "";
      const head = u.priority_done ? "✓ ウォッチリスト・保有の更新完了\n" : target;
      if (u.cancelling) return `${head}中止しています(株価は今の 100 銘柄、会社指標は今の銘柄が終わったら止まります)…`;
      if (!u.stage) return `${head}準備中…`;
      return `${head}${u.stage} 取得中… ${number(u.done, 0)} / ${number(u.total, 0)} 銘柄\n\nこの画面を閉じても、更新は続きます。`;
    }
    if (u.other) return "PC のホームか自動取得が、株価を更新しています。終わると、この画面の株価も新しくなります。";
    if (u.state === "idle") {
      return "PC のホームの「データを更新」と同じ内容を、PC が取得します。";
    }
    return `${time(u.finished_at)}\n${u.text}`;
  }

  function show() {
    const u = now;
    const running = u?.state === "running";
    $("update").classList.toggle("running", active(u));
    $("update").textContent = active(u) ? "更新中" : "更新";
    if (!u) return;
    $("update-text").textContent = describe(u);
    $("update-target").hidden = active(u); // 始める前だけ選べる
    $("update-target").disabled = asking;
    $("update-progress").hidden = !running;
    if (!u.total) $("update-progress").removeAttribute("value"); // 数がまだ分からない
    else $("update-progress").value = u.done / u.total;

    const failures = $("update-failures");
    failures.hidden = !u.failures.length;
    failures.querySelector("summary").textContent = `株価を取れなかった銘柄(${u.failures.length})`;
    failures.querySelector("ul").replaceChildren(...u.failures.map((f) => {
      const item = element("li", "", `${f.display} ${f.name}`);
      item.append(element("span", "", f.old ? `${f.reason}(最終日が古い銘柄。上場廃止など)` : f.reason));
      return item;
    }));
    $("update-auto").hidden = !u.auto.length;
    $("update-auto").querySelector("div").replaceChildren(
      ...u.auto.map((a) => element("p", a.problem ? "problem" : "", a.text)));

    const go = $("update-go");
    go.hidden = u.other;
    go.disabled = asking || u.cancelling;
    go.classList.toggle("start", !running);
    go.textContent = running ? "中止" : u.state === "idle" ? "更新を始める" : "もう一度更新";
  }

  /** 届いた状態を画面に出す。株価が新しくなったところで、一覧とチャートを読み直す。 */
  function accept(u) {
    const before = now;
    now = u;
    show();
    const ended = active(before) && !active(u);
    const first = before?.state === "running" && !before.priority_done && u.priority_done;
    if (ended || first) {
      loadGroups();
      if (state.data) loadChart(true);
    }
    clearTimeout(timer);
    if (active(u) && !document.hidden) timer = setTimeout(refresh, ACTIVE_WAIT);
  }

  async function refresh() {
    clearTimeout(timer);
    if (asking) return; // 始める・中止するの答えが、この後に届く
    try {
      const u = await get("api/update");
      if (asking) return;
      $("update-error").textContent = "";
      accept(u);
    } catch (e) {
      $("update-error").textContent = e.message;
      if (active(now) && !document.hidden) timer = setTimeout(refresh, ACTIVE_WAIT * 4); // つながるまで、間をあけて試す
    }
  }

  async function send(op) {
    asking = true;
    $("update-error").textContent = "";
    show();
    const target = document.querySelector('input[name="update-target"]:checked').value;
    let error = null;
    try {
      accept(await post("api/update", op === "start" ? { op, target } : { op }));
    } catch (e) {
      error = e;
    }
    asking = false;
    show();
    if (!error) return;
    if (error.status === 401) { // 登録が外れていた
      state.canDraw = false;
      if (await Draw.pair()) await send(op);
      return;
    }
    await refresh();
    $("update-error").textContent = error.message;
  }

  $("update").addEventListener("click", () => {
    $("update-text").textContent = now ? describe(now) : "PC に確かめています…";
    $("update-go").hidden = !now || now.other;
    $("update-dialog").showModal();
    refresh();
  });
  $("update-close").addEventListener("click", () => $("update-dialog").close());
  $("update-go").addEventListener("click", async () => {
    const op = now.state === "running" ? "cancel" : "start";
    if (!state.canDraw && !await Draw.pair()) return;
    await send(op);
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  document.addEventListener("DOMContentLoaded", refresh);
})();
