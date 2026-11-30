/* HA-Rezeptbuch – Produktionsliste an der Station (Modul 10 Teil C2-b, docs/dashboard.md Abschnitt 15, K10-9 bis K10-17).
   Gemeinsame Liste des Tages (beide Waagen), Tagesnavigation, „Noch offen von früher“, Detail eines Auftrags mit
   allen Zutaten, „Menge nur für diesen Auftrag“ (nur solange offen), Reihenfolge ändern, Starten, Löschen.
   Die Oberfläche rechnet nichts: alle Mengen kommen vom Server. Daten werden nur als Text eingefügt, keine Browser-Dialoge. */
"use strict";

(function () {
  const el = RB.el;
  const fmtG = (n) => Number(n).toLocaleString("de-DE") + " g";
  const fmtKg = (g) => (Number(g) / 1000).toLocaleString("de-DE", { maximumFractionDigits: 3 }) + " kg";
  const fmtDay = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" });
  function shiftDay(iso, delta) {
    const d = new Date(iso + "T12:00:00");
    d.setDate(d.getDate() + delta);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  const STATUS = { open: "offen", in_progress: "in Arbeit", done: "fertig", cancelled: "abgebrochen" };
  const CLOSED = (o) => o.status === "done" || o.status === "cancelled";

  function create(ctx) {
    let main = null;
    let day = ctx.today();
    let sel = null;                 // Auftrags-ID im Detail
    let sorting = false;
    let seq = 0;

    function button(text, cls, handler) {
      const b = el("button", text, cls || ""); b.type = "button";
      b.addEventListener("click", () => handler(b));
      return b;
    }
    const fixedOther = (o) => Boolean(o.fixed_station && o.fixed_station !== ctx.st);
    const startable = (o) => !CLOSED(o) && !fixedOther(o) && o.doughs.some((d) => !d.batch);

    // ------------------------------------------------------------ Karte
    function sizeText(o) {
      const n = o.doughs.length;
      const done = o.doughs.filter((d) => d.batch).length;
      let t = o.target_g ? fmtKg(o.target_g) : "";
      if (n > 1) t += " · " + n + " Teige (" + done + " gestartet)";
      return t;
    }
    function card(o, list, idx) {
      const c = el("div", null, "pl-card" + (CLOSED(o) ? " closed" : "") + (o.parent ? " sub" : ""));
      const info = button(null, "pl-main", () => { sel = o.id; draw(); });
      const top = el("div", null, "pl-top");
      top.appendChild(el("span", o.recipe.number + " " + o.recipe.name, "pl-name"));
      top.appendChild(el("span", STATUS[o.status] || o.status, "pl-state " + o.status));
      info.appendChild(top);
      const bits = [sizeText(o)];
      if (o.parent) bits.unshift("Unterrezept – zuerst");
      if (o.fixed_station) bits.push("fest an Waage " + o.fixed_station);
      if ((o.articles || []).length) bits.push("aus Planer" + (o.articles.some((a) => a.carryover) ? " (Übertrag)" : ""));
      if (o.planned_date !== day && o.planned_date) bits.push(fmtDay(o.planned_date));
      if (o.changed_count) bits.push("✎ Menge geändert");
      info.appendChild(el("div", bits.filter(Boolean).join(" · "), "pl-sub"));
      c.appendChild(info);
      if (sorting && list && !CLOSED(o)) {
        const mv = el("div", null, "pl-move");
        const up = button("▲", "", () => move(list, idx, -1)); up.disabled = idx === 0;
        const dn = button("▼", "", () => move(list, idx, 1)); dn.disabled = idx >= list.length - 1;
        mv.appendChild(up); mv.appendChild(dn);
        c.appendChild(mv);
      }
      return c;
    }
    async function move(list, idx, delta) {
      const ids = list.map((x) => x.id);
      const j = idx + delta;
      if (j < 0 || j >= ids.length) return;
      [ids[idx], ids[j]] = [ids[j], ids[idx]];
      try { await RB.api("orders/order", { method: "PUT", body: { date: day, ids: ids } }); }
      catch (err) { await RB.dialog({ title: "Reihenfolge", text: err.message }); }
      await draw();
    }

    // ------------------------------------------------------------ Liste
    async function drawList() {
      const mine = ++seq;
      let today, before;
      try {
        today = (await RB.api("orders?date=" + day)).orders || [];
        before = (await RB.api("orders/open-before?date=" + day)).orders || [];
      } catch (err) { if (mine === seq && main) { main.textContent = ""; main.appendChild(el("div", err.message, "big-msg")); } return; }
      if (mine !== seq || !main) return;
      main.textContent = "";
      main.classList.add("pl");
      const head = el("div", null, "pl-head");
      head.appendChild(button("◀", "", () => { day = shiftDay(day, -1); draw(); }));
      head.appendChild(el("div", (day === ctx.today() ? "Heute – " : "") + fmtDay(day), "pl-day"));
      head.appendChild(button("▶", "", () => { day = shiftDay(day, 1); draw(); }));
      if (day !== ctx.today()) head.appendChild(button("Heute", "", () => { day = ctx.today(); draw(); }));
      head.appendChild(el("div", null, "grow"));
      head.appendChild(button("Reihenfolge ändern", sorting ? "primary" : "", () => { sorting = !sorting; draw(); }));
      main.appendChild(head);

      if (before.length) {
        const box = el("div", null, "pl-before");
        box.appendChild(el("h3", "Noch offen von früher (" + before.length + ")"));
        before.forEach((o) => box.appendChild(card(o, null, 0)));
        main.appendChild(box);
      }
      const active = today.filter((o) => !CLOSED(o));
      const closed = today.filter(CLOSED);
      if (!today.length) main.appendChild(el("div", "Für diesen Tag gibt es keine Aufträge.", "big-msg"));
      // Unterrezept-Aufträge stehen eingerückt direkt unter dem Hauptauftrag, der sie braucht
      const sorted = [];
      active.filter((o) => !o.parent).forEach((o) => {
        sorted.push(o);
        active.filter((s) => s.parent && s.parent.order_id === o.id).forEach((s) => sorted.push(s));
      });
      active.filter((o) => o.parent && !sorted.includes(o)).forEach((o) => sorted.push(o));
      const movable = sorted.filter((o) => !o.parent);
      sorted.forEach((o) => main.appendChild(card(o, o.parent ? null : movable, movable.indexOf(o))));
      if (closed.length) {
        const det = el("details", null, "pl-closed");
        det.appendChild(el("summary", "Fertig / abgebrochen (" + closed.length + ")"));
        closed.forEach((o) => det.appendChild(card(o, null, 0)));
        main.appendChild(det);
      }
      const foot = el("div", null, "pre-foot");
      foot.appendChild(button("Zurück", "", () => ctx.goTo("weigh")));
      foot.appendChild(el("div", null, "grow"));
      foot.appendChild(button("Neuer Auftrag (Vorwahl)", "primary", () => ctx.goTo("preselect")));
      main.appendChild(foot);
    }

    // ------------------------------------------------------------ Detail
    async function start(o, btn) {
      const open = o.doughs.filter((d) => !d.batch);
      let ix = open.length ? open[0].dough_index : null;
      if (open.length > 1) {
        const buttons = open.map((d) => ({ label: "Teig " + d.dough_index + " von " + o.doughs.length + " (" + fmtKg(d.target_g) + ")", value: d.dough_index, kind: "primary" }));
        buttons.push({ label: "Zurück", value: null });
        ix = await RB.dialog({ title: "Welcher Teig?", buttons: buttons });
      }
      if (ix === null) return;
      ctx.setLast(o.id);
      ctx.goTo("weigh");
      await ctx.act(btn, "orders/" + o.id + "/start", { station: ctx.st, dough_index: ix });
    }
    async function remove(o) {
      const ok = await RB.dialog({ title: "Auftrag löschen", text: o.recipe.number + " " + o.recipe.name + " wirklich löschen?",
        buttons: [{ label: "Zurück", value: false }, { label: "Löschen", value: true, kind: "danger" }] });
      if (!ok) return;
      try { await RB.api("orders/" + o.id, { method: "DELETE", body: { confirm: true } }); }
      catch (err) { await RB.dialog({ title: "Löschen", text: err.message }); return; }
      sel = null; await ctx.refresh(); draw();
    }
    async function editAmount(o, ov, item) {
      const planned = item.planned_g !== null && item.planned_g !== undefined ? item.planned_g : item.target_g;
      const v = await RB.numpad({ title: "Menge nur für diesen Auftrag", unit: "g", value: item.target_g, max: 7,
        text: item.name + ": Soll im Teig in g (geplant " + fmtG(planned) + ")." +
          (ov.doughs.length > 1 ? " Gilt für jeden Teig." : "") + " Die übrigen Zutaten bleiben, der Teig wird entsprechend größer oder kleiner." });
      if (v === null || v === "") return;
      const map = Object.assign({}, ov.overrides);
      if (Number(v) === planned) delete map[String(item.position)];
      else map[String(item.position)] = Number(v);
      await saveOverrides(o, map);
    }
    async function saveOverrides(o, map) {
      try { await RB.api("orders/" + o.id + "/overrides", { method: "PUT", body: { overrides: map } }); }
      catch (err) { await RB.dialog({ title: "Menge ändern", text: err.message }); return; }
      await ctx.refresh(); draw();
    }
    async function drawDetail() {
      const mine = ++seq;
      let o, ov, stock = {};
      try {
        o = await RB.api("orders/" + sel);
        ov = await RB.api("orders/" + sel + "/overview");
        try { ((await RB.api("orders/" + sel + "/stock")).items || []).forEach((i) => { stock[i.raw_material_id] = i; }); } catch (e) { /* ohne Bestand */ }
      } catch (err) { if (mine === seq && main) { main.textContent = ""; main.appendChild(el("div", err.message, "big-msg")); main.appendChild(button("Zurück", "", () => { sel = null; draw(); })); } return; }
      if (mine !== seq || !main) return;
      main.textContent = "";
      main.classList.add("pl");
      const head = el("div", null, "pl-head");
      head.appendChild(el("div", o.recipe.number + " " + o.recipe.name + " – " + sizeText(o), "pl-day"));
      head.appendChild(el("span", STATUS[o.status] || o.status, "pl-state " + o.status));
      main.appendChild(head);
      if (o.fixed_station) main.appendChild(el("div", "Fest an Waage " + o.fixed_station, "pl-sub"));
      if ((o.articles || []).length) {
        const a = el("div", null, "pl-sub");
        a.textContent = "Artikel: " + o.articles.map((x) => x.name + (x.whole_text ? " (" + x.whole_text + ")" : "")).join("; ");
        main.appendChild(a);
      }
      ov.doughs.forEach((d) => {
        if (ov.doughs.length > 1) main.appendChild(el("h3", "Teig " + d.dough_index + " von " + ov.doughs.length));
        const t = el("table", null, "list ov");
        const hr = el("tr");
        [["Zutat"], ["Soll", "r"], ["geplant", "r"], [""]].forEach((h) => hr.appendChild(el("th", h[0], h[1] || "")));
        t.appendChild(el("thead")).appendChild(hr);
        const body = el("tbody");
        d.items.forEach((i) => {
          const tr = el("tr");
          tr.appendChild(el("td", (i.kind === "sub_recipe" && !i.from_stock ? "+ " : "") + (i.name || "?") + (i.from_stock ? " (aus Vorrat)" : "") + (i.overridden ? " ✎" : "")));
          tr.appendChild(el("td", fmtG(i.target_g), "r"));
          tr.appendChild(el("td", i.overridden && i.planned_g !== null ? fmtG(i.planned_g) : "", "r"));
          const cell = el("td");
          if (ov.editable && i.editable && d.dough_index === 1) cell.appendChild(button("✎", "keep", () => editAmount(o, ov, i)));
          tr.appendChild(cell);
          body.appendChild(tr);
        });
        t.appendChild(body);
        main.appendChild(t);
        if (d.sum_g !== d.planned_sum_g) main.appendChild(el("div", "Teig " + fmtG(d.sum_g) + " statt " + fmtG(d.planned_sum_g) + " (Menge nur für diesen Auftrag geändert)", "pl-sub"));
      });
      if (ov.editable) main.appendChild(el("div", "✎ setzt die Sollmenge im Teig nur für diesen Auftrag" + (ov.doughs.length > 1 ? " (je Teig)" : "") + "; die übrigen Zutaten bleiben unverändert.", "pl-sub"));
      const foot = el("div", null, "pre-foot");
      foot.appendChild(button("Zurück", "", () => { sel = null; draw(); }));
      if (ov.editable && Object.keys(ov.overrides).length) foot.appendChild(button("Änderungen zurücksetzen", "", () => saveOverrides(o, {})));
      foot.appendChild(el("div", null, "grow"));
      const canDelete = o.status === "open" && !o.doughs.some((d) => d.batch) && !(o.sub_orders || []).length;
      if (canDelete) foot.appendChild(button("Löschen", "danger", () => remove(o)));
      if (startable(o)) {
        const go = button("Starten", "go", (b) => start(o, b));
        go.disabled = Boolean(ctx.busy());
        foot.appendChild(go);
      } else if (fixedOther(o)) foot.appendChild(el("span", "Läuft nur an Waage " + o.fixed_station, "pl-sub"));
      main.appendChild(foot);
    }

    async function draw() { if (!main) return; if (sel === null) await drawList(); else await drawDetail(); }

    return {
      build(node) { main = node; draw(); return null; },
      open(orderId) { sel = orderId === undefined ? null : orderId; },
      reset() { sel = null; sorting = false; day = ctx.today(); },
    };
  }

  window.RBList = { create: create };
})();
