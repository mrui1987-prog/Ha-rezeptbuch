/* HA-Rezeptbuch – Vorwahl und Rezeptübersicht an der Station (Modul 10 Teil C2-a, docs/dashboard.md Abschnitt 15).
   Drei Bildschirme mit „Zurück“: Rezept wählen → Menge festlegen → Rezeptübersicht (Jetzt starten / In Produktionsliste).
   Die Oberfläche rechnet nichts: alle Mengen, Teige und Hinweise kommen von POST /api/v1/calculation, der Bestand
   von POST /api/v1/calculation/stock. Daten werden nur als Text eingefügt, keine Browser-Dialoge. */
"use strict";

(function () {
  const el = RB.el;
  const PAGE = 18;                       // Rezeptkacheln je Seite (6 × 3)

  const fmtG = (n) => Number(n).toLocaleString("de-DE") + " g";
  const fmtPct = (t) => (t === null || t === undefined ? "" : (t / 10).toFixed(1).replace(".", ",") + " %");
  const fmtKg = (g) => (Number(g) / 1000).toLocaleString("de-DE", { maximumFractionDigits: 3 }) + " kg";
  const fmtDay = (iso) => {
    const d = new Date(iso + "T12:00:00");
    return d.toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
  };
  function shiftDay(iso, delta) {
    const d = new Date(iso + "T12:00:00");
    d.setDate(d.getDate() + delta);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }

  function freshInput() {
    return { pieces: {}, total: "", totalUnit: "g", batch: {}, flour: false, flourValue: "", flourUnit: "kg",
             lead: null, factor: "", limit: "", limitUnit: "kg", splitMode: "fill", split: null, doughCount: null, subModes: {} };
  }

  function create(ctx) {
    let main = null;
    let screen = "pick";                                   // pick | amount | overview
    const P = { recipes: null, groups: null, freq: null, group: "all", search: "", filterOpen: false, page: 0, plannerOn: false };
    let rec = null, opt = null, f = freshInput(), saved = null;
    let calc = null, calcError = "", calcSeq = 0, calcTimer = null, asking = false;
    let stockMap = {};
    let doughIx = 0, summary = false, advanced = false;
    let day = ctx.today(), fixed = false, busy = false;

    // ------------------------------------------------------------ Hilfen
    function button(text, cls, handler) {
      const b = el("button", text, cls || ""); b.type = "button";
      b.addEventListener("click", () => handler(b));
      return b;
    }
    function bar(left, right) {
      const foot = el("div", null, "pre-foot");
      left.forEach((x) => foot.appendChild(x));
      foot.appendChild(el("div", null, "grow"));
      right.forEach((x) => foot.appendChild(x));
      return foot;
    }
    function reset(answersOnly) {
      f.split = null; f.doughCount = null; f.subModes = {};
      if (!answersOnly) { calc = null; calcError = ""; }
    }
    function title(text, sub) {
      const h = el("div", null, "pre-title");
      h.appendChild(el("span", text, "t"));
      if (sub) h.appendChild(el("span", sub, "s"));
      return h;
    }

    // ------------------------------------------------------------ Anfrage an die Rechnung
    function demandParts() {
      const pieces = Object.keys(f.pieces).filter((k) => f.pieces[k] > 0).map((k) => ({ piece_weight_id: Number(k), count: String(f.pieces[k]) }));
      const sizes = Object.keys(f.batch).filter((k) => f.batch[k] > 0).map((k) => ({ batch_size_id: Number(k), count: String(f.batch[k]) }));
      return { pieces: pieces, sizes: sizes, total: f.total.trim(), factor: f.factor.trim() };
    }
    function buildRequest() {
      if (!rec) return null;
      const body = { recipe_id: rec.id };
      if (f.flour && f.flourValue) { body.basis_type = "flour_total"; body.value = f.flourValue; body.input_unit = f.flourUnit; }
      else if (f.lead && f.lead.value) {
        body.basis_type = "raw_material"; body.value = f.lead.value; body.input_unit = f.lead.unit;
        body.raw_material_id = f.lead.rmId; if (f.lead.pos) body.item_position = f.lead.pos;
      } else {
        const p = demandParts();
        const kinds = [p.total ? "total" : null, p.pieces.length ? "pieces" : null, p.sizes.length ? "batch" : null, p.factor ? "factor" : null].filter(Boolean);
        if (!kinds.length) return null;
        if (kinds.length === 1 && kinds[0] === "total") { body.basis_type = "total"; body.value = p.total; body.input_unit = f.totalUnit; }
        else if (kinds.length === 1 && kinds[0] === "pieces") { body.basis_type = "pieces"; body.pieces = p.pieces; }
        else if (kinds.length === 1 && kinds[0] === "factor") { body.basis_type = "factor"; body.factor = p.factor; }
        else if (kinds.length === 1 && p.sizes.length === 1 && p.sizes[0].count === "1") { body.basis_type = "batch_size"; body.batch_size_id = p.sizes[0].batch_size_id; }
        else {
          body.basis_type = "combined";
          if (p.total) body.total_part = { value: p.total, input_unit: f.totalUnit };
          if (p.pieces.length) body.pieces = p.pieces;
          if (p.sizes.length) body.batch_sizes = p.sizes;
          if (p.factor) body.factor = p.factor;
        }
      }
      if (f.limit.trim()) body.order_limit = { value: f.limit.trim(), input_unit: f.limitUnit };
      if (f.split !== null) body.split = f.split;
      if (f.doughCount !== null) body.dough_count = f.doughCount;
      body.split_mode = f.splitMode;
      const modes = Object.keys(f.subModes).map((k) => ({ position: Number(k), mode: f.subModes[k] }));
      if (modes.length) body.sub_modes = modes;
      return body;
    }

    function scheduleCalc(delay) {
      if (calcTimer) clearTimeout(calcTimer);
      calcTimer = setTimeout(runCalc, delay === undefined ? 250 : delay);
    }
    async function runCalc() {
      calcTimer = null;
      const body = buildRequest();
      const seq = ++calcSeq;
      if (!body) { calc = null; calcError = ""; paintDemand(); return; }
      try {
        const r = await RB.api("calculation", { method: "POST", body: body });
        if (seq !== calcSeq) return;
        calc = r; calcError = "";
      } catch (err) {
        if (seq !== calcSeq) return;
        calc = null; calcError = err.status === 0 || err.status >= 500 ? "" : err.message;
      }
      paintDemand();
      if (calc) askQuestions();
    }

    // Rückfragen V06: „Nach Obergrenze teilen?“ und „Vorteig je Teig oder einmal für alle?“
    async function askQuestions() {
      if (asking || !calc) return;
      const sp = calc.split || {};
      if (sp.needs_question && f.split === null) {
        asking = true;
        const yes = await RB.dialog({ title: "Nach Obergrenze teilen?", text: "Der Teig liegt über der Obergrenze von " + fmtG(sp.limit_g) +
          " (mindestens " + sp.min_count + " Teige).", buttons: [{ label: "Nein, ein Teig", value: false }, { label: "Ja, teilen", value: true, kind: "primary" }] });
        asking = false; f.split = yes === true; scheduleCalc(0); return;
      }
      if (sp.sub_question) {
        const seen = new Set();
        for (const so of calc.sub_orders || []) {
          if (seen.has(so.position)) continue; seen.add(so.position);
          if (f.subModes[so.position] !== undefined) continue;
          asking = true;
          const mode = await RB.dialog({ title: "Vorteig „" + so.sub_recipe.name + "“", text: "Je Teig herstellen oder einmal für alle Teige?",
            buttons: [{ label: "Einmal für alle", value: "all" }, { label: "Je Teig", value: "per_dough", kind: "primary" }] });
          asking = false; f.subModes[so.position] = mode || "per_dough"; scheduleCalc(0); return;
        }
      }
    }

    async function loadStock() {
      const body = buildRequest();
      stockMap = {};
      if (!body) return;
      try {
        const s = await RB.api("calculation/stock", { method: "POST", body: body });
        (s.items || []).forEach((i) => { stockMap[i.raw_material_id] = i; });
      } catch (e) { /* ohne Farben weiter */ }
    }

    // ------------------------------------------------------------ Bildschirm 1: Rezept wählen
    async function loadPickData() {
      if (P.recipes) return;
      try {
        P.recipes = await RB.api("recipes");
        P.groups = await RB.api("recipe-groups");
      } catch (e) { P.recipes = null; }
      // Reihenfolge vom Server: Favoriten, dann Starts der letzten 180 Tage (alle, limit=0; M10-24)
      try { P.freq = (await RB.api("stations/" + ctx.st + "/frequent-recipes?limit=0")).recipes || []; } catch (e) { P.freq = []; }
      try { P.plannerOn = Boolean((await RB.api("settings/planner")).in_preselection); } catch (e) { P.plannerOn = false; }
    }
    function filtered() {
      const q = P.search.trim().toLowerCase();
      // Eine Sortierregel überall, kein Filter (M10-24, 0.10.83): Favoriten → häufig gestartet → ohne Start nach Nummer
      const rankOf = {};
      (P.freq || []).forEach((x, i) => { rankOf[x.id] = i; });
      const rank = (r) => (r.id in rankOf ? rankOf[r.id] : Infinity);
      const out = (P.recipes || []).filter((r) => {
        if (P.group !== "all" && r.group_id !== P.group) return false;
        if (!q) return true;
        // Suche nach Name; reine Ziffern finden still auch die Nummer (Bäcker nehmen den Namen, Michael 01.12.2026, 21:45)
        return String(r.name).toLowerCase().includes(q) || (/^\d+$/.test(q) && String(r.number).startsWith(q));
      });
      out.sort((a, b) => {
        const ra = rank(a), rb = rank(b);
        if (ra !== rb) return ra < rb ? -1 : 1;
        return (Number(a.number) || 0) - (Number(b.number) || 0);
      });
      return out;
    }
    function drawPick() {
      main.textContent = "";
      const head = el("div", null, "pre-head");
      head.appendChild(title("Vorwahl – Rezept wählen"));
      head.appendChild(el("div", null, "grow"));
      if (P.plannerOn) head.appendChild(button("Planer", "", () => { location.href = RB.BASE + "planer"; }));
      main.appendChild(head);
      if (!P.recipes) { main.appendChild(el("div", "Rezepte werden geladen …", "big-msg")); return; }
      // Filter zum Ausklappen statt aller Gruppen nebeneinander (Michael 01.12.2026, 21:45)
      const groups = [["Alle", "all"]];     // Reiter „Häufig“ entfällt (M10-24)
      (P.groups || []).filter((x) => x.recipe_count > 0).forEach((x) => groups.push([x.name, x.id]));
      const cur = groups.find((g) => g[1] === P.group) || groups[0];
      const search = el("div", null, "pre-search");
      search.appendChild(button("Filter: " + cur[0] + (P.filterOpen ? " ▴" : " ▾"), "pre-filter" + (P.group !== "all" ? " primary" : ""),
        () => { P.filterOpen = !P.filterOpen; drawPick(); }));
      const inp = el("input"); inp.type = "text"; inp.value = P.search; inp.placeholder = "Rezept suchen …";
      const clear = button("✕", "", () => { P.search = ""; P.page = 0; drawPick(); });
      clear.hidden = !P.search;
      inp.addEventListener("input", () => { P.search = inp.value; P.page = 0; clear.hidden = !P.search; drawTiles(); });
      search.appendChild(inp); search.appendChild(clear);
      main.appendChild(search);
      if (P.filterOpen) {
        const tabs = el("div", null, "pre-tabs pre-filterlist");
        groups.forEach((g) => tabs.appendChild(button(g[0], P.group === g[1] ? "primary" : "",
          () => { P.group = g[1]; P.page = 0; P.filterOpen = false; drawPick(); })));
        main.appendChild(tabs);
      }
      const holder = el("div", null, "pre-holder");
      main.appendChild(holder);
      drawTiles();
      main.appendChild(bar([button("Zurück", "", () => ctx.goTo("weigh"))], []));
    }
    function drawTiles() {
      const holder = main.querySelector(".pre-holder");
      if (!holder) return;
      holder.textContent = "";
      const list = filtered();
      const pages = Math.max(1, Math.ceil(list.length / PAGE));
      if (P.page >= pages) P.page = pages - 1;
      const grid = el("div", null, "pre-grid");
      list.slice(P.page * PAGE, P.page * PAGE + PAGE).forEach((r) => {
        const t = button(null, "tile", () => chooseRecipe(r));
        t.appendChild(el("span", r.name, "name"));      // ohne Rezeptnummer
        grid.appendChild(t);
      });
      holder.appendChild(grid);
      if (!list.length) holder.appendChild(el("div", "Kein Rezept gefunden.", "item-sub"));
      if (pages > 1) {
        const nav = el("div", null, "pre-pages");
        const prev = button("◀", "", () => { P.page -= 1; drawTiles(); }); prev.disabled = P.page === 0;
        const next = button("▶", "", () => { P.page += 1; drawTiles(); }); next.disabled = P.page >= pages - 1;
        nav.appendChild(prev); nav.appendChild(el("span", "Seite " + (P.page + 1) + " von " + pages)); nav.appendChild(next);
        holder.appendChild(nav);
      }
    }
    async function chooseRecipe(r) {
      try { opt = await RB.api("recipes/" + r.id + "/basis-options"); }
      catch (err) { await RB.dialog({ title: "Rezept", text: err.message }); return; }
      rec = { id: r.id, number: r.number, name: r.name };
      f = freshInput(); saved = null; calc = null; calcError = ""; stockMap = {}; doughIx = 0; summary = false; advanced = false;
      screen = "amount"; draw();
    }

    // ------------------------------------------------------------ Bildschirm 2: Menge
    function demandBox() {
      const box = el("div", null, "pre-demand");
      box.id = "pre-demand";
      return box;
    }
    function paintDemand() {
      const box = document.getElementById("pre-demand");
      const next = document.getElementById("pre-next");
      if (!box) return;
      box.textContent = "";
      box.className = "pre-demand" + (calcError ? " bad" : "");
      if (calcError) box.textContent = calcError;
      else if (!calc) box.textContent = "Bitte eine Menge wählen.";
      else {
        const sp = calc.split || {};
        const n = (calc.doughs || []).length || 1;
        let t = fmtKg(calc.demand ? calc.demand.target_g : calc.totals.target_g) + " – " + n + " Teig" + (n === 1 ? "" : "e");
        if (sp.limit_g) t += " – Obergrenze " + fmtKg(sp.limit_g);
        box.textContent = t;
        (calc.warnings || []).forEach((w) => box.appendChild(el("div", (w.position ? "Pos. " + w.position + ": " : "") + w.text, "warn")));
      }
      if (next) next.disabled = !calc || Boolean(calcError);
      const dc = document.getElementById("pre-doughs");
      if (dc) paintDoughs(dc);
    }
    function paintDoughs(box) {
      box.textContent = "";
      const sp = calc && calc.split;
      if (!sp || !sp.limit_g) return;
      const sole = f.flour || f.lead;
      if (sole && !(f.split === true && sp.split)) return;
      box.appendChild(el("span", "Anzahl Teige", "lbl"));
      const minus = button("−", "", () => { f.doughCount = Math.max(sp.min_count, sp.count - 1); scheduleCalc(0); });
      minus.disabled = sp.count <= sp.min_count;
      box.appendChild(minus);
      box.appendChild(el("span", sp.count, "cnt"));
      box.appendChild(button("+", "", () => { f.doughCount = sp.count + 1; scheduleCalc(0); }));
      box.appendChild(button(f.splitMode === "fill" ? "voll auffüllen" : "gleichmäßig", "", () => {
        f.splitMode = f.splitMode === "fill" ? "even" : "fill"; scheduleCalc(0); drawAmountKeep();
      }));
    }
    function changed(sole) {
      if (sole) { f.pieces = {}; f.total = ""; f.batch = {}; f.factor = ""; if (sole === "flour") f.lead = null; else f.flour = false; }
      else { f.flour = false; f.lead = null; }
      reset(true); scheduleCalc(); drawAmountKeep();
    }
    function tile(label, value, handler, cls) {
      const b = button(null, "pre-tile" + (cls ? " " + cls : ""), handler);
      b.appendChild(el("span", label, "l"));
      b.appendChild(el("span", value, "v"));
      return b;
    }
    function section(text) { return el("div", text, "pre-sec"); }
    function drawAmountKeep() { const y = main.scrollTop; drawAmount(); main.scrollTop = y; }
    function drawAmount() {
      main.textContent = "";
      main.appendChild(title(rec.name, opt.knead ? "Knetzeit " + opt.knead : ""));
      const body = el("div", null, "pre-body");
      main.appendChild(body);
      const sole = f.flour || f.lead;
      if (sole) body.appendChild(el("div", f.flour ? "Mehl gesamt gilt nur allein – andere Eingaben sind gelöscht." : "Leitrohstoff gilt nur allein – andere Eingaben sind gelöscht.", "hint yellow"));

      if (opt.from_stock) {
        // aus Vorrat (docs/aus-vorrat.md AV-6): Tagesbedarf heute und morgen mit Tippknopf wie im Planer
        body.appendChild(section("Aus Vorrat – Tagesansatz (Bedarf aus der Produktionsliste)"));
        const sp = el("div");
        body.appendChild(sp);
        RB.stockPlan.render(sp, [day, shiftDay(day, 1)], { recipeId: rec.id, sources: false,
          empty: "Kein offener Bedarf – Menge unten frei wählen.",
          onDone: (r, what) => info(r.name + ": " + what + " – steht in der Produktionsliste.") });
        body.appendChild(section("Oder Menge frei wählen"));
      }
      if (opt.piece_weights.length) {
        body.appendChild(section("Stückzahlen"));
        const row = el("div", null, "pre-tiles");
        opt.piece_weights.forEach((p) => row.appendChild(tile(p.label + " (" + fmtG(p.weight_g) + ")", f.pieces[p.id] ? f.pieces[p.id] + " Stück" : "–", async () => {
          const v = await RB.numpad({ title: p.label + " – Anzahl", value: f.pieces[p.id] || "", max: 5 });
          if (v === null) return;
          const n = parseInt(v, 10);
          if (!n) delete f.pieces[p.id]; else f.pieces[p.id] = n;
          changed();
        }, f.pieces[p.id] ? "set" : "")));
        body.appendChild(row);
      }
      body.appendChild(section("Gesamtteig"));
      const trow = el("div", null, "pre-tiles");
      trow.appendChild(tile("Menge", f.total ? f.total + " " + f.totalUnit : "–", async () => {
        const v = await RB.numpad({ title: "Gesamtteig in " + f.totalUnit, value: f.total, unit: f.totalUnit, decimal: true });
        if (v === null) return; f.total = v; changed();
      }, f.total ? "set" : ""));
      trow.appendChild(button("g / kg: " + f.totalUnit, "pre-unit", () => { f.totalUnit = f.totalUnit === "g" ? "kg" : "g"; if (f.total) { changed(); } else drawAmountKeep(); }));
      body.appendChild(trow);

      if (opt.batch_sizes.length) {
        body.appendChild(section("Chargengrößen – antippen zählt hoch"));
        const row = el("div", null, "pre-tiles");
        opt.batch_sizes.forEach((s) => {
          const n = f.batch[s.id] || 0;
          const wrap = el("div", null, "pre-count");
          wrap.appendChild(tile(s.label + " (" + fmtG(s.weight_g) + ")", n ? n + " ×" : "–", () => { f.batch[s.id] = n + 1; changed(); }, n ? "set" : ""));
          if (n) wrap.appendChild(button("−", "minus", () => { if (n <= 1) delete f.batch[s.id]; else f.batch[s.id] = n - 1; changed(); }));
          row.appendChild(wrap);
        });
        body.appendChild(row);
      }
      if (opt.flour_total_available) {
        body.appendChild(section("Mehl gesamt (nur allein)"));
        const row = el("div", null, "pre-tiles");
        row.appendChild(tile("Mehl gesamt", f.flourValue ? f.flourValue + " " + f.flourUnit : "–", async () => {
          const v = await RB.numpad({ title: "Mehl gesamt in " + f.flourUnit, value: f.flourValue, unit: f.flourUnit, decimal: true });
          if (v === null) return; f.flour = Boolean(v); f.flourValue = v; changed(v ? "flour" : undefined);
        }, f.flour ? "set" : ""));
        row.appendChild(button("g / kg: " + f.flourUnit, "pre-unit", () => { f.flourUnit = f.flourUnit === "g" ? "kg" : "g"; if (f.flour) changed("flour"); else drawAmountKeep(); }));
        body.appendChild(row);
      }

      body.appendChild(button(advanced ? "▾ Erweitert" : "▸ Erweitert (Faktor, Leitrohstoff, Obergrenze)", "pre-adv", () => { advanced = !advanced; drawAmountKeep(); }));
      if (advanced) {
        const adv = el("div", null, "pre-tiles");
        adv.appendChild(tile("Faktor", f.factor || "–", async () => {
          const v = await RB.numpad({ title: "Faktor (0,01 bis 100)", value: f.factor, decimal: true });
          if (v === null) return; f.factor = v; changed();
        }, f.factor ? "set" : ""));
        adv.appendChild(tile("Leitrohstoff", f.lead ? f.lead.name + " " + f.lead.value + " " + f.lead.unit : "–", leadDialog, f.lead ? "set" : ""));
        adv.appendChild(tile("Obergrenze nur für diesen Auftrag", f.limit ? f.limit + " " + f.limitUnit : (opt.limit ? "aktiv: " + fmtG(opt.limit.limit_g) : "–"), async () => {
          const v = await RB.numpad({ title: "Obergrenze in " + f.limitUnit, value: f.limit, unit: f.limitUnit, decimal: true });
          if (v === null) return; f.limit = v; reset(true); scheduleCalc(0); drawAmountKeep();
        }, f.limit ? "set" : ""));
        adv.appendChild(button("g / kg: " + f.limitUnit, "pre-unit", () => { f.limitUnit = f.limitUnit === "g" ? "kg" : "g"; if (f.limit) { reset(true); scheduleCalc(0); } drawAmountKeep(); }));
        body.appendChild(adv);
      }
      const doughs = el("div", null, "pre-doughs"); doughs.id = "pre-doughs";
      body.appendChild(doughs);
      body.appendChild(demandBox());
      const next = button("Weiter zur Übersicht", "go", () => { screen = "overview"; doughIx = 0; draw(); });
      next.id = "pre-next"; next.disabled = true;
      main.appendChild(bar([button("Zurück", "", () => { screen = "pick"; draw(); }), button("Alles löschen", "", () => { f = freshInput(); calc = null; calcError = ""; drawAmountKeep(); })], [next]));
      paintDemand();
      if (buildRequest() && !calc && !calcTimer) scheduleCalc(0);
    }
    async function leadDialog() {
      const list = el("div", null, "pre-list");
      let chosen = null;
      const buttons = [{ label: "Abbrechen", value: null }];
      if (f.lead) buttons.push({ label: "Leitrohstoff entfernen", value: "clear" });
      (opt.raw_materials || []).slice(0, 12).forEach((m) => {
        const name = m.station_name || m.name;
        buttons.push({ label: name, value: m });
      });
      const pick = await RB.dialog({ title: "Leitrohstoff wählen", text: (opt.raw_materials || []).length > 12 ? "Es werden die ersten 12 Zutaten gezeigt." : "Die übrigen Zutaten richten sich danach.", content: list, buttons: buttons });
      if (pick === null) return;
      if (pick === "clear") { f.lead = null; changed(); return; }
      chosen = pick;
      const v = await RB.numpad({ title: (chosen.station_name || chosen.name) + " – vorhandene Menge in kg", value: "", unit: "kg", decimal: true });
      if (v === null || v === "") return;
      f.lead = { rmId: chosen.raw_material_id || chosen.id, pos: chosen.item_position || chosen.position || null, name: chosen.station_name || chosen.name, value: v, unit: "kg" };
      changed("lead");
    }

    // ------------------------------------------------------------ Bildschirm 3: Rezeptübersicht
    function itemText(item) {
      if (item.kind === "hand") return "Handzugabe";
      const t = item.tolerance;
      if (!t) return "";
      return t.is_hand_ack ? "nur quittieren" : "± " + t.tolerance_g + " g";
    }
    function unitsText(item) {
      const u = item.units;
      if (!u) return "";
      return u.count + " × " + u.label + " (" + fmtG(u.size_g) + ")" + (u.rest_g > 0 ? " + " + fmtG(u.rest_g) : "");
    }
    let rowSeq = 0;
    function addRows(body, items, depth, parentKey, hasFlour) {
      items.forEach((item) => {
        const tr = el("tr", null, "ov-row" + (depth ? " child hidden" : ""));
        tr.dataset.parent = parentKey || "";
        const name = el("td");
        name.style.paddingLeft = (depth * 1.6 + .5) + "rem";
        let key = null;
        if (item.kind === "sub_recipe") {
          key = "k" + (++rowSeq);
          tr.classList.add("sub");
          const tog = button("▸", "tog", () => {
            const open = tog.textContent === "▸";
            tog.textContent = open ? "▾" : "▸";
            body.querySelectorAll("tr").forEach((row) => {
              if (open && row.dataset.parent === key) row.classList.remove("hidden");
              if (!open && row.dataset.anc && row.dataset.anc.indexOf(" " + key + " ") >= 0) row.classList.add("hidden");
            });
          });
          name.appendChild(tog);
          name.appendChild(document.createTextNode(" " + item.sub_recipe.name + (item.from_stock ? " (aus Vorrat, wird gewogen)" : " (Unterrezept)")));
        } else {
          const rm = item.raw_material;
          name.appendChild(document.createTextNode(rm.station_name || rm.name));
          const st = stockMap[rm.id];
          if (st && st.stock_status === "short") { tr.classList.add("short"); name.appendChild(el("span", " (Bestand reicht nicht)", "stk")); }
          else if (st && st.stock_status === "alert") { tr.classList.add("alert"); name.appendChild(el("span", " (Meldewert)", "stk")); }
          tr.addEventListener("click", () => rowDialog(item));
        }
        tr.dataset.anc = parentKey ? " " + parentKey + " " : "";
        tr.appendChild(name);
        const amount = el("td", fmtG(item.target_g), "r"); tr.appendChild(amount);
        tr.appendChild(el("td", [unitsText(item), itemText(item)].filter(Boolean).join(" · "), "dim"));
        tr.appendChild(el("td", fmtPct(item.share_tenths), "r"));
        tr.appendChild(el("td", hasFlour ? fmtPct(item.baker_tenths) : "", "r"));
        body.appendChild(tr);
        if (item.sub) addRows(body, item.sub.items, depth + 1, key, hasFlour);
      });
    }
    function fixAnc(body) {
      // Vorfahren-Kette je Zeile (für das Zuklappen verschachtelter Unterrezepte)
      const parentOf = {};
      body.querySelectorAll("tr.sub").forEach(() => { /* Schlüssel stehen in data-parent der Kinder */ });
      body.querySelectorAll("tr").forEach((tr) => {
        let chain = "", key = tr.dataset.parent;
        while (key) { chain = " " + key + chain; key = parentOf[key] || null; }
        tr.dataset.anc = chain ? chain + " " : "";
      });
    }
    async function rowDialog(item) {
      const rm = item.raw_material;
      const st = stockMap[rm.id];
      const lines = [];
      if (st && st.stock_g !== null && st.stock_g !== undefined) lines.push("Bestand " + fmtKg(st.stock_g) + ", Bedarf " + fmtKg(st.need_g));
      const buttons = [{ label: "Abbrechen", value: null }];
      const top = doughItems().some((x) => x === item);
      if (top && item.position && item.kind === "raw_material") buttons.push({ label: "Diese Menge festsetzen", value: "lead" });
      if (st && st.stock_g !== null && st.stock_g !== undefined) buttons.push({ label: "Zugang buchen", value: "receipt", kind: "primary" });
      if (buttons.length === 1) return;
      const choice = await RB.dialog({ title: rm.station_name || rm.name, text: lines.join("\n") || "Menge " + fmtG(item.target_g), buttons: buttons });
      if (choice === "receipt") {
        const v = await RB.numpad({ title: (rm.station_name || rm.name) + " – Zugang in kg", unit: "kg", decimal: true });
        if (v === null || v === "") return;
        try {
          await RB.api("raw-materials/" + rm.id + "/stock/receipt", { method: "POST", body: { amount_kg: v, station: ctx.st } });
          await loadStock(); drawOverview();
        } catch (err) { await RB.dialog({ title: "Zugang buchen", text: err.message }); }
      } else if (choice === "lead") {
        saved = JSON.parse(JSON.stringify(f));
        const exact = Math.round(item.target_g);
        const factor = doughs().length > 1 ? doughs().length : 1;
        f = freshInput();
        f.lead = { rmId: rm.id, pos: item.position, name: rm.station_name || rm.name, value: String(exact * factor), unit: "g" };
        f.limit = saved.limit; f.limitUnit = saved.limitUnit; f.splitMode = saved.splitMode;
        info("Leitrohstoff festgesetzt – die anderen Mengeneingaben entfallen. „Zurück“ stellt sie wieder her.");
        screen = "overview"; calc = null; await runCalc(); await loadStock(); drawOverview();
      }
    }
    function info(text) { ctx.info(text); }
    function doughs() { return (calc && calc.doughs) || []; }
    function shownResult() {
      if (!calc) return null;
      const d = doughs();
      return d.length > 1 && doughIx < d.length ? d[doughIx].result : calc;
    }
    function doughItems() { const r = shownResult(); return r ? r.items : []; }

    function drawOverview() {
      main.textContent = "";
      if (!calc) { main.appendChild(el("div", "Berechne …", "big-msg")); return; }
      const d = doughs();
      const r = shownResult();
      const head = el("div", null, "pre-head");
      head.appendChild(title(rec.name, "Version " + calc.recipe.version_no + (calc.recipe.current_version ? " (aktuell)" : "") + " · " + fmtKg(calc.demand ? calc.demand.target_g : calc.totals.target_g) + " · " + (d.length || 1) + " Teig" + (d.length > 1 ? "e" : "") +
        (r.totals && r.totals.knead ? " · Knetzeit " + r.totals.knead : "")));
      head.appendChild(el("div", null, "grow"));
      head.appendChild(button(summary ? "Zeilen" : "Zusammenfassung", "", () => { summary = !summary; drawOverview(); }));
      main.appendChild(head);
      if (d.length > 1) {
        const tabs = el("div", null, "pre-tabs");
        d.forEach((x, i) => tabs.appendChild(button("Teig " + x.dough_index + " (" + fmtKg(x.target_g) + ")", i === doughIx && !summary ? "primary" : "", () => { doughIx = i; summary = false; drawOverview(); })));
        main.appendChild(tabs);
      }
      const hasFlour = Boolean(r.totals && r.totals.has_flour);
      const table = el("table", null, "list ov");
      const hr = el("tr");
      ["Zutat", "Menge", "Hinweis", "Anteil", hasFlour ? "Bäcker %" : ""].forEach((h, i) => hr.appendChild(el("th", h, i === 1 || i >= 3 ? "r" : "")));
      table.appendChild(el("thead")).appendChild(hr);
      const body = el("tbody");
      if (summary) {
        const rows = d.length > 1 ? calc.order_summary : r.summary;
        (rows || []).forEach((row) => {
          const tr = el("tr", null, "ov-row");
          const st = stockMap[row.raw_material.id];
          if (st && st.stock_status === "short") tr.classList.add("short"); else if (st && st.stock_status === "alert") tr.classList.add("alert");
          tr.appendChild(el("td", row.raw_material.station_name || row.raw_material.name));
          tr.appendChild(el("td", row.hand_only ? "nach Bedarf" : fmtG(row.target_g) + (row.has_hand ? " + nach Bedarf" : ""), "r"));
          tr.appendChild(el("td", ""));
          tr.appendChild(el("td", fmtPct(row.share_tenths), "r"));
          tr.appendChild(el("td", hasFlour ? fmtPct(row.baker_tenths) : "", "r"));
          body.appendChild(tr);
        });
      } else {
        rowSeq = 0;
        addRows(body, r.items, 0, null, hasFlour);
        fixAnc(body);
      }
      table.appendChild(body);
      main.appendChild(table);
      (calc.warnings || []).forEach((w) => main.appendChild(el("div", (w.position ? "Pos. " + w.position + ": " : "") + w.text, "hint yellow")));
      const hints = (r.piece_hints || []).map((h) => (h.count_tenths / 10).toLocaleString("de-DE") + " × " + h.label + " (" + fmtG(h.weight_g) + ")");
      if (hints.length) main.appendChild(el("div", hints.join(" · "), "hint"));
      const opts = el("div", null, "pre-opts");
      opts.appendChild(button((fixed ? "☑" : "☐") + " Fest an dieser Waage", fixed ? "primary" : "", () => { fixed = !fixed; drawOverview(); }));
      opts.appendChild(button("◀", "", () => { day = shiftDay(day, -1); drawOverview(); }));
      opts.appendChild(el("span", day === ctx.today() ? "Heute, " + fmtDay(day) : fmtDay(day), "day"));
      opts.appendChild(button("▶", "", () => { day = shiftDay(day, 1); drawOverview(); }));
      main.appendChild(opts);
      const startBtn = button("Jetzt starten", "go", () => submit(true));
      startBtn.disabled = busy || ctx.busy();
      if (ctx.busy()) startBtn.title = "An dieser Station läuft noch ein Teig";
      const listBtn = button("In Produktionsliste", "primary", () => submit(false));
      listBtn.disabled = busy;
      main.appendChild(bar([button("Zurück", "", back)], [listBtn, startBtn]));
    }
    async function submit(start) {
      if (busy) return;
      busy = true; drawOverview();
      let order = null;
      try {
        const body = Object.assign({}, buildRequest(), { planned_date: day });
        if (fixed) body.fixed_station = ctx.st;
        order = await RB.api("orders", { method: "POST", body: body });
      } catch (err) {
        busy = false; drawOverview();
        await RB.dialog({ title: "Auftrag anlegen", text: err.message });
        return;
      }
      busy = false;
      if (start) {
        if (ctx.setLast) ctx.setLast(order.id);
        await ctx.act(null, "orders/" + order.id + "/start", { station: ctx.st, dough_index: 1 });
      } else {
        if (ctx.setLast) ctx.setLast(order.id);
        info("Auftrag angelegt: " + rec.name + " für " + fmtDay(day) + " (Produktionsliste).");
      }
      await ctx.refresh();
      reset(); screen = "pick"; f = freshInput(); saved = null; calc = null; fixed = false; day = ctx.today();
      ctx.goTo("weigh");
    }
    function back() {
      if (saved) { f = saved; saved = null; }
      screen = "amount"; drawAmount();
    }

    // ------------------------------------------------------------ Aufbau
    function draw() {
      if (!main) return;
      if (screen === "pick") { drawPick(); }
      else if (screen === "amount") drawAmount();
      else { drawOverview(); if (calc) loadStock().then(() => { if (screen === "overview") drawOverview(); }); else runCalc().then(() => loadStock()).then(() => { if (screen === "overview") drawOverview(); }); }
    }
    return {
      build(node) {
        main = node; main.classList.add("pre");
        screen = rec && screen !== "pick" ? screen : "pick";
        if (screen === "pick") { drawPick(); loadPickData().then(() => { if (screen === "pick" && main) drawPick(); }); }
        else draw();
        return null;
      },
      reset() { screen = "pick"; rec = null; f = freshInput(); calc = null; saved = null; },
    };
  }

  window.RBPre = { create: create };
})();
