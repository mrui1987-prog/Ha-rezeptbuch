/* HA-Rezeptbuch – Tagesansatz „aus Vorrat“ (docs/aus-vorrat.md Teil 3) für Planer und Vorwahl.
   Zeigt je Rezept „aus Vorrat“ und Produktionstag den Bedarf (Aufträge der Produktionsliste + Stücklisten im Plan),
   den Ansatztag, schon angelegte Ansätze und den eingeplanten Rest. Wahl wie im Planer (⇄ Genau · Aufrunden ·
   Abrunden · Streichen, Tipp auf die Grammzahl = Von Hand). Die Oberfläche rechnet nichts: alle Werte kommen von
   GET /api/v1/stock-plan/{Tag}; „Ansatz anlegen/anpassen“ = POST /api/v1/stock-plan/{Tag}/{Rezept}.
   Nichts ändert sich von selbst (L3). Daten werden nur als Text eingefügt. */
"use strict";

(function () {
  const el = RB.el;
  const g = (n) => Number(n).toLocaleString("de-DE") + " g";
  const MODE_TEXT = { exact: "Genau", up: "Aufrunden", down: "Abrunden", drop: "Streichen", hand: "Von Hand" };
  const STATUS = { open: "offen", in_progress: "in Arbeit", done: "fertig", cancelled: "abgebrochen" };
  const dayName = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit" });
  const picks = new Map();                 // "Rezept|Tag" → { mode, manual, date } (nur in dieser Seite)

  let styled = false;
  function style() {
    if (styled) return;
    styled = true;
    const s = document.createElement("style");
    s.textContent = ".sp-row{border:2px solid var(--line,#ccc);border-radius:var(--radius,8px);padding:.8vh 1vw;margin:.8vh 0;background:var(--panel,#fff)}"
      + ".sp-row h3{margin:.2vh 0;font-size:2.3vh}.sp-row .sp-l{font-size:2vh;margin:.3vh 0}.sp-row .sp-m{color:var(--muted,#666);font-size:1.8vh}"
      + ".sp-row .sp-hint{color:var(--warn,#a15c00);font-weight:700;font-size:1.9vh}.sp-acts{display:flex;gap:.6vw;flex-wrap:wrap;align-items:center;margin-top:.6vh}"
      + ".sp-acts button{min-height:5.5vh;font-size:2.1vh}.sp-acts .drop{text-decoration:line-through;color:var(--muted,#666)}"
      + ".sp-src{font-size:1.8vh;color:var(--muted,#666);margin:.2vh 0 0 1vw}";
    document.head.appendChild(s);
  }
  function btn(text, cls, on) {
    const b = el("button", text, cls || ""); b.type = "button";
    b.addEventListener("click", () => on(b));
    return b;
  }
  async function askNumber(title, text, value) {
    if (RB.numpad) return RB.numpad({ title: title, text: text, value: value, max: 8 });
    const inp = el("input"); inp.type = "number"; inp.min = "0"; inp.value = value;
    const r = await RB.dialog({ title: title, text: text, content: inp,
      buttons: [{ label: "Abbrechen", value: null }, { label: "OK", value: "ok", kind: "primary" }] });
    return r === "ok" ? inp.value : null;
  }
  async function askDate(value, max) {
    const inp = el("input"); inp.type = "date"; inp.value = value; inp.max = max;
    const r = await RB.dialog({ title: "Ansatztag", text: "Wann wird der Ansatz gewogen? Spätestens am Produktionstag.", content: inp,
      buttons: [{ label: "Abbrechen", value: null }, { label: "OK", value: "ok", kind: "primary" }] });
    return r === "ok" && inp.value ? inp.value : null;
  }

  function rowBox(r, refresh, opts) {
    const key = r.recipe_id + "|" + r.consumer_date;
    const pick = picks.get(key) || { mode: r.preproduce && r.options.up ? "up" : "exact", manual: null, date: null };
    if (!r.options[pick.mode] && pick.mode !== "hand") pick.mode = "exact";
    picks.set(key, pick);
    const box = el("div", null, "sp-row");
    box.appendChild(el("h3", r.number + " " + r.name + " – für " + dayName(r.consumer_date)));
    const parts = ["Bedarf " + g(r.demand_g)];
    if (r.ansatz_g) parts.push("angesetzt " + g(r.ansatz_g));
    if (r.rest_g) parts.push("Rest eingeplant " + g(r.rest_g));
    box.appendChild(el("div", parts.join(" · "), "sp-l"));
    const date = pick.date || r.ansatz_date;
    box.appendChild(el("div", "Ansatz am " + dayName(date) + (date !== r.default_ansatz_date ? " (geändert)" : "")
      + (r.limit_g ? " · Obergrenze " + g(r.limit_g) : ""), "sp-m"));
    r.existing.forEach((x) => box.appendChild(el("div", "angelegt: " + g(x.target_g) + " am " + dayName(x.planned_date)
      + " (" + (STATUS[x.status] || x.status) + ")" + (x.linked ? "" : " – über die Vorwahl"), "sp-m")));
    if (r.hint) box.appendChild(el("div", r.hint, "sp-hint"));
    if (opts.sources !== false && r.sources.length) {
      r.sources.forEach((s) => box.appendChild(el("div", (s.kind === "plan" ? "Plan A" + s.order_no + ": " : "Auftrag ")
        + (s.kind === "plan" ? s.name : s.number + " " + s.name) + " – " + g(s.amount_g), "sp-src")));
    }
    if (r.base_g > 0 && r.from_stock) {
      const acts = el("div", null, "sp-acts");
      const modes = Object.keys(r.options);
      const res = pick.mode === "hand" ? null : r.options[pick.mode];
      const amount = pick.mode === "hand" ? pick.manual : res.target_g;
      acts.appendChild(btn(g(amount), "", async () => {
        const v = await askNumber("Von Hand", "Ansatz " + r.name + " in Gramm (Grundlage " + g(r.base_g) + ")", amount);
        if (v === null) return;
        const n = parseInt(v, 10);
        if (!(n >= 0)) return;
        pick.mode = "hand"; pick.manual = n; refresh();
      }));
      let text = "⇄ " + MODE_TEXT[pick.mode];
      if (res && res.doughs.length) text += " · " + (res.doughs.every((d) => d === res.doughs[0]) ? res.doughs.length + " × " + g(res.doughs[0]) : res.doughs.map(g).join(" + "));
      const rest = pick.mode === "hand" ? Math.max(0, r.base_g - (pick.manual || 0)) : res.rest_g;
      if (rest) text += " · " + g(rest) + " aus Vorrat";
      acts.appendChild(btn(text, pick.mode === "drop" ? "drop" : "", () => {
        const i = modes.indexOf(pick.mode);
        pick.mode = pick.mode === "hand" ? "exact" : modes[(i + 1) % modes.length];
        refresh();
      }));
      acts.appendChild(btn("📅", "", async () => {
        const d = await askDate(date, r.consumer_date);
        if (d) { pick.date = d; refresh(); }
      }));
      const label = r.state === "none" ? "Ansatz anlegen" : r.state === "open" ? "Ansatz anpassen" : "Zusatzansatz anlegen";
      acts.appendChild(btn(label, "primary", async (b) => {
        b.disabled = true;
        try {
          const body = { mode: pick.mode };
          if (pick.mode === "hand") body.manual_g = pick.manual;
          if (pick.date) body.ansatz_date = pick.date;
          await RB.api("stock-plan/" + r.consumer_date + "/" + r.recipe_id, { method: "POST", body: body });
          picks.delete(key);
          if (opts.onDone) opts.onDone(r, label);
          refresh(true);
        } catch (err) {
          b.disabled = false;
          await RB.dialog({ title: r.name, text: err.message || "Fehler" });
        }
      }));
      box.appendChild(acts);
      if (res && res.hint && !rest) box.appendChild(el("div", res.hint, "sp-m"));
    }
    return box;
  }

  async function render(box, days, opts) {
    opts = opts || {};
    style();
    const rows = [];
    try {
      for (const d of days) {
        const q = opts.recipeId ? "?recipe_id=" + opts.recipeId : "";
        const data = await RB.api("stock-plan/" + d + q);
        data.rows.forEach((r) => { if (r.demand_g || r.existing.length || r.rest_g) rows.push(r); });
      }
    } catch (err) {
      box.textContent = "";
      box.appendChild(el("p", "Tagesansatz nicht verfügbar: " + (err.message || "Fehler"), "hint"));
      return;
    }
    const draw = () => {
      box.textContent = "";
      if (!rows.length) { box.appendChild(el("p", opts.empty || "Kein Bedarf aus Vorrat.", "hint")); return; }
      rows.forEach((r) => box.appendChild(rowBox(r, (reload) => (reload ? render(box, days, opts) : draw()), opts)));
    };
    draw();
  }

  RB.stockPlan = { render: render };
})();
