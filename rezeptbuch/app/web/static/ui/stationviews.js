/* HA-Rezeptbuch – zusätzliche Wiegeansichten der Station zum Ausprobieren (Oberfläche Stufe 3, docs/oberflaeche-konzept.md 5).
   Michael 30.11.2026: Normal- und Kompaktansicht bleiben unverändert; dazu „Fokus hell“, „Fokus dunkel“ und „Kompakt plus“,
   umschaltbar am Tablet, nach dem Ausprobieren wird ausgemistet.
   Nur Anzeige: Zahlen kommen aus S (REST + Live „weigh“), Tasten rufen dieselben Funktionen wie Normal/Kompakt.
   Die Ecke oben links (Datum, Wetter, Uhr, M10-15) bleibt sichtbar; Daten nur als Text, keine Browser-Dialoge. */
"use strict";

(function () {
  const MODES = ["normal", "compact", "focus-light", "focus-dark", "plus"];
  const LABEL = { normal: "Normal", compact: "Kompakt", "focus-light": "Fokus hell", "focus-dark": "Fokus dunkel", plus: "Kompakt plus" };

  function create(ctx) {
    const el = RB.el, g = ctx.g;
    let mode = "normal";
    try { const m = localStorage.getItem("rb_station_view"); if (MODES.includes(m)) mode = m; } catch (e) { /* ohne Speicher */ }

    function setMode(m) {
      mode = m;
      try { localStorage.setItem("rb_station_view", m); } catch (e) { /* ohne Speicher */ }
    }
    function next() { setMode(MODES[(MODES.indexOf(mode) + 1) % MODES.length]); }

    function button(text, cls, handler) {
      const b = el("button", text, cls || ""); b.type = "button";
      b.addEventListener("click", (ev) => handler(ev.currentTarget));
      return b;
    }
    // Text verkleinern, bis er in die Breite passt
    function fit(node, maxVh, minVh) {
      let size = maxVh;
      node.style.fontSize = size + "vh";
      while (size > minVh && node.scrollWidth > node.clientWidth + 1) { size -= 1; node.style.fontSize = size + "vh"; }
    }

    // ------------------------------------------------------------ Aufbau (einmal)
    const box = el("div", null, "xv hidden");
    box.id = "xview";
    document.body.appendChild(box);

    // Fokus (hell/dunkel)
    const F = {};
    F.root = el("div", null, "xv-focus");
    F.cornerGap = el("div", null, "xv-corner");
    F.head = el("div", null, "xv-head");
    F.info = el("div", "", "xv-info");
    const nameRow = el("div", null, "xv-namerow");
    const nameCol = el("div", null, "xv-namecol");
    F.lbl = el("div", "Jetzt wiegen", "xv-lbl");
    nameCol.appendChild(F.lbl);
    F.name = el("div", "", "xv-name");
    nameCol.appendChild(F.name);
    const sollCol = el("div", null, "xv-sollcol");
    sollCol.appendChild(el("div", "Soll", "xv-lbl"));
    F.soll = el("div", "", "xv-soll num");
    sollCol.appendChild(F.soll);
    nameRow.appendChild(nameCol); nameRow.appendChild(sollCol);
    F.head.appendChild(F.info); F.head.appendChild(nameRow);
    F.list = el("div", null, "xv-list");
    F.main = el("div", null, "xv-main");
    F.ist = el("div", "", "xv-ist num");
    F.bar = ctx.makeBar(false);
    F.bar.node.classList.add("xv-bar");
    F.rest = el("div", "", "xv-rest");
    F.note = el("div", "", "xv-fnote hidden");
    F.next = el("div", "", "xv-next");
    F.main.appendChild(F.ist); F.main.appendChild(F.bar.node); F.main.appendChild(F.rest); F.main.appendChild(F.note); F.main.appendChild(F.next);
    F.keys = el("div", null, "xv-keys");
    F.root.appendChild(F.cornerGap); F.root.appendChild(F.head); F.root.appendChild(F.list); F.root.appendChild(F.main); F.root.appendChild(F.keys);

    // Kompakt plus
    const P = {};
    P.root = el("div", null, "xv-plus");
    P.cornerGap = el("div", null, "xv-corner");
    P.head = el("div", null, "xv-phead");
    P.headText = el("span", "", "xv-ptext");
    P.prog = el("span", null, "xv-prog");
    P.progFill = el("i");
    P.prog.appendChild(P.progFill);
    P.head.appendChild(P.headText); P.head.appendChild(el("span", null, "grow")); P.head.appendChild(P.prog);
    P.keys = el("div", null, "xv-pkeys");
    P.stage = el("div", null, "xv-stage");
    P.note = el("div", "", "xv-note hidden");
    P.coarse = ctx.makeBar(false);
    P.coarse.node.classList.add("xv-coarse");
    P.ovl = el("div", null, "xv-ovl");
    const plaqueL = el("div", null, "xv-plaque");
    P.name = el("div", "", "xv-pname");
    P.soll = el("div", "", "xv-psoll num");
    plaqueL.appendChild(P.name); plaqueL.appendChild(P.soll);
    P.ist = el("div", "", "xv-plaque xv-pist num");
    P.ovl.appendChild(plaqueL); P.ovl.appendChild(P.ist);
    P.coarse.node.appendChild(P.ovl);
    P.fine = ctx.makeBar(true);
    P.fine.node.classList.add("xv-fine");
    P.fineLbl = el("div", "", "xv-finelbl");
    P.fine.node.appendChild(P.fineLbl);
    P.stage.appendChild(P.note); P.stage.appendChild(P.coarse.node); P.stage.appendChild(P.fine.node);
    P.foot = el("div", "", "xv-foot");
    P.root.appendChild(P.cornerGap); P.root.appendChild(P.head); P.root.appendChild(P.keys); P.root.appendChild(P.stage); P.root.appendChild(P.foot);

    box.appendChild(F.root); box.appendChild(P.root);

    // Tasten (je Ansicht eigene Knöpfe, gleiche Aktionen)
    function keys(target, set) {
      const k = {};
      k.tara = button("Tara", "", (bt) => ctx.tare(bt));
      k.cont = button("Behälter", "", (bt) => ctx.container(bt));
      if (set === "plus") k.change = button("Wechseln", "", (bt) => ctx.change(bt));
      if (set === "focus") k.over = button("Übersicht", "", () => ctx.overview());
      k.skip = button("Überspringen", "skip", (bt) => ctx.skip(bt));
      k.ack = button("Quittieren", "go", (bt) => ctx.ack(bt));
      k.view = button("Ansicht ▸", "keep xv-view", () => { next(); ctx.changed(); });
      Object.values(k).forEach((b) => target.appendChild(b));
      return k;
    }
    const FK = keys(F.keys, "focus");
    const PK = keys(P.keys, "plus");

    // ------------------------------------------------------------ Zeichnen
    function zoneClass(zone) { return zone === "ok" ? "ok" : zone === "high" ? "high" : zone === "low" ? "low" : "none"; }

    function render(st) {
      const show = st.show && (mode === "focus-light" || mode === "focus-dark" || mode === "plus");
      box.classList.toggle("hidden", !show);
      document.body.classList.toggle("xv-on", show);
      if (!show) return;
      const b = st.b, cur = st.cur, w = st.w;
      const target = w && w.target_g !== null && w.target_g !== undefined ? w.target_g : cur.rest_target_g;
      const tol = w && w.tolerance_g !== null && w.tolerance_g !== undefined ? w.tolerance_g : cur.tolerance_g;
      const actual = w ? w.actual_g : null;
      const zone = w ? w.zone : null;
      const has = actual !== null && actual !== undefined;
      const rest = has ? target - actual : null;
      const stepTxt = "Zutat " + (b.progress.done + 1) + " von " + b.progress.total;
      const dough = b.dough_count > 1 ? "Teig " + b.dough_index + " von " + b.dough_count : "";
      const recipe = b.recipe ? b.recipe.name : "";
      const openAfter = b.items.filter((i) => !i.done && i.position !== cur.position);
      const nextTxt = openAfter.slice(0, 3).map((i) => i.name + " " + g(i.rest_target_g !== null && i.rest_target_g !== undefined ? i.rest_target_g : i.target_g)).join(" · ");
      const knead = b.knead ? "Knetzeit " + b.knead.replace("+", " + ") + " min" : "";
      const p = w ? w.auto_ack_progress || 0 : 0;

      box.classList.toggle("dark", mode !== "focus-light");
      F.root.classList.toggle("hidden", mode === "plus");
      P.root.classList.toggle("hidden", mode !== "plus");
      const modeLbl = "Ansicht: " + LABEL[mode] + " ▸";
      FK.view.textContent = modeLbl; PK.view.textContent = modeLbl;
      [FK, PK].forEach((k) => {
        k.ack.disabled = zone !== "ok";
        k.cont.textContent = "Behälter" + (b.container_g === null || b.container_g === undefined ? "" : " (" + g(b.container_g).replace(/ /g, " ") + ")");
      });

      if (mode !== "plus") {
        F.info.textContent = ["Waage " + ctx.st, recipe, dough, stepTxt].filter(Boolean).join("  ·  ");
        F.lbl.textContent = cur.step_name ? cur.step_name + " · jetzt wiegen" : "Jetzt wiegen";     // Rezeptschritt (M10-25)
        F.name.textContent = cur.name;
        F.soll.textContent = g(target);
        F.ist.textContent = has ? g(actual) : "–";
        F.ist.className = "xv-ist num " + zoneClass(zone);
        F.bar.set(actual, target, tol, zone);
        F.rest.textContent = "";
        if (rest !== null && rest > 0) { F.rest.appendChild(document.createTextNode("noch ")); F.rest.appendChild(el("b", g(rest))); F.rest.appendChild(document.createTextNode(" · ")); }
        else if (rest !== null && rest < 0) { F.rest.appendChild(el("b", g(-rest) + " zu viel")); F.rest.appendChild(document.createTextNode(" · ")); }
        F.rest.appendChild(document.createTextNode("Toleranz ± " + g(tol) + (p ? " · Auto-Quittung " + p + " %" : "")));
        F.next.textContent = nextTxt ? "Danach: " + nextTxt : "Letzte Zutat";
        const fnote = b.note && b.note.text ? b.note.text : "";
        F.note.textContent = fnote ? "⚠ Hinweis: " + fnote : "";
        F.note.classList.toggle("hidden", !fnote);
        // Fortschrittsliste: um die aktuelle Zutat herum
        F.list.textContent = "";
        F.list.appendChild(el("div", "Fortschritt · " + (b.progress.done) + " von " + b.progress.total, "xv-lbl"));
        const idx = b.items.findIndex((i) => i.position === cur.position);
        const from = Math.max(0, Math.min(idx - 4, b.items.length - 11));
        b.items.slice(from, from + 11).forEach((i) => {
          const row = el("div", null, "xv-row" + (i.done ? " done" : "") + (i.position === cur.position ? " cur" : ""));
          row.appendChild(el("span", (i.done ? "✓ " : i.position === cur.position ? "▶ " : "") + i.name, "n"));
          row.appendChild(el("span", g(i.done && i.actual_g !== null ? i.actual_g : i.target_g), "num"));
          F.list.appendChild(row);
        });
        if (knead) F.list.appendChild(el("div", knead, "xv-foot-s"));
        fit(F.name, 9, 4);
        fit(F.ist, 30, 12);
      } else {
        P.headText.textContent = "";
        P.headText.appendChild(el("b", "Waage " + ctx.st));
        P.headText.appendChild(document.createTextNode("   " + [recipe, dough].filter(Boolean).join(" · ") + "   " + stepTxt));
        P.progFill.style.width = (b.progress.total ? Math.round(100 * b.progress.done / b.progress.total) : 0) + "%";
        const note = b.note && b.note.text ? b.note.text : "";
        P.note.textContent = note ? "⚠ Hinweis: " + note : "";
        P.note.classList.toggle("hidden", !note);
        P.name.textContent = (cur.step_name ? cur.step_name + ": " : "") + cur.name;     // Rezeptschritt (M10-25)
        P.soll.textContent = "Soll " + g(target) + " ± " + g(tol);
        P.ist.textContent = has ? g(actual) : "–";
        P.ist.className = "xv-plaque xv-pist num " + zoneClass(zone);
        P.coarse.set(actual, target, tol, zone);
        P.fine.set(actual, target, tol, zone);
        const diff = has ? actual - target : null;
        P.fineLbl.textContent = diff === null ? "fein ± " + g(4 * tol) : "fein · " + (diff > 0 ? "+" : "") + g(diff);
        const bits = [nextTxt ? "Danach: " + nextTxt : "Letzte Zutat", knead,
          rest !== null && rest > 0 ? "noch " + g(rest) : rest !== null && rest < 0 ? g(-rest) + " zu viel" : "",
          p ? "Auto-Quittung " + p + " %" : ""].filter(Boolean);
        P.foot.textContent = bits.join("   ·   ");
        fit(P.name, 8, 4);
      }
    }

    return {
      render: render,
      mode: () => mode,
      isCompact: () => mode === "compact",
      setMode: setMode,
      next: next,
      label: (m) => LABEL[m || mode],
    };
  }

  window.RBViews = { create: create };
})();
