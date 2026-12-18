// Wasser-Knopf, Wasserzeile und Teigendtemperatur an der Station (W-B Teil 2, 0.10.69).
// docs/konzept-wasser-anbindung.md 3.5 (Michael 01.12.2026, 16:34 / 22:06 / 22:17):
// weiter abwiegen; kleiner Knopf blinkt bei „Start“/„Kaltwasser-Start“; Tippen während des Laufs öffnet die
// Wasserstation (dort STOPP); nach der letzten Zutat „Teigendtemperatur?“ (überspringbar).
// Lage des Knopfs (oben links über Datum/Wetter) mit dem Oberflächen-Chat abzustimmen.
"use strict";
(function () {
  const el = RB.el;
  const dec = (v, n) => (Math.round(v * Math.pow(10, n || 1)) / Math.pow(10, n || 1)).toLocaleString("de-DE");

  function create(opts) {
    const st = opts.st;
    let panel = null, active = false;
    let lastBatch = null, wasOpen = false, doneUntil = 0, doneTimer = null;
    const asked = {};

    const knob = el("button", "", "water-knob hidden keep");
    knob.type = "button";
    document.body.appendChild(knob);

    RB.api("water-settings").then((s) => {
      panel = s.panel; active = s.active;
      if (opts.onSettings) opts.onSettings(s);
    }).catch(() => { /* ohne Einstellungen: Knopf bleibt aus */ });

    function order(b) { return b && b.water && b.water.order ? b.water.order : null; }

    function openStation() {
      if (!panel) { opts.info("Wasserstation nicht eingerichtet."); return; }
      // 0.10.76: im laufenden Home Assistant wechseln (kein Neuladen der ganzen Seite); sonst Sprung wie bisher
      try {
        const top = window.top;
        top.history.pushState(null, "", panel);
        top.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
        return;
      } catch (e) { /* anderer Ursprung: unten */ }
      try { window.top.location.href = panel; } catch (e) { location.href = panel; }
    }

    function strandText(strang, verb) {
      if (strang === "warm") return "Warmwasser" + verb;
      if (strang === "cold") return "Kaltwasser" + verb;
      return "Wasser" + verb;
    }

    // Zustand → Beschriftung, Blinken, Aktion (zustand vom Wasser-Add-on 0.1.5)
    function look(o) {
      if (o.offline) return { text: "Wasser: keine Verbindung", cls: "warn", action: "hand" };
      switch (o.zustand) {
        case "wartet": return { text: "Wasser wartet (Platz " + (o.platz || "?") + ")", cls: "", action: "hand" };
        case "bereit":
          if (o.blockiert) return { text: "Wasser: Handlauf läuft", cls: "", action: "station" };
          return { text: strandText(o.strang, "-Start"), cls: "blink", action: "start" };
        case "laeuft": return { text: strandText(o.strang, " läuft") + (o.progress_l !== null && o.progress_l !== undefined
          ? " ≈ " + dec(o.progress_l) + " l" : ""), cls: "run", action: "station" };
        case "bereit_kalt": return { text: "Kaltwasser-Start", cls: "blink", action: "kalt" };
        case "fertig": return { text: "Wasser fertig – kommt beim Weiter", cls: "", action: null };
        default: return { text: "Wasser " + dec(o.volume_l, 2) + " l", cls: "", action: "hand" };
      }
    }

    async function press(b, o, action, button) {
      if (action === "station") { openStation(); return; }
      if (!action) return;
      if (action === "hand") {
        const ok = await RB.dialog({ title: "Wasser", text: o.offline
          ? "Das Wasser-Add-on antwortet nicht. Wasser von Hand wiegen?"
          : "Wasser wartet auf Platz " + (o.platz || "?") + ". Wasser lieber von Hand wiegen? Der Auftrag wird verworfen.",
          buttons: [{ label: "Abbrechen", value: false }, { label: "Wasserstation öffnen", value: "station" },
            { label: "Von Hand wiegen", value: true, kind: "primary" }] });
        if (ok === "station") { openStation(); return; }
        if (ok !== true) return;
        await opts.act(button, "batches/" + b.id + "/water", { station: st, action: "hand", confirm: true });
        return;
      }
      await opts.act(button, "batches/" + b.id + "/water", { station: st, action: action }, 1000);
    }

    function paint(b) {
      const o = order(b);
      if (b && b.id !== lastBatch) { lastBatch = b.id; wasOpen = false; doneUntil = 0; }
      const open = !!(o && o.state === "open" && (b.status === "running" || b.status === "paused"));
      if (wasOpen && o && o.state === "done" && !doneUntil) {
        doneUntil = Date.now() + 3000;                     // kurz „Fertig“, dann verschwindet der Knopf
        if (doneTimer) clearTimeout(doneTimer);
        doneTimer = setTimeout(() => { doneTimer = null; opts.repaint(); }, 3100);
      }
      wasOpen = open;
      const showDone = doneUntil && Date.now() < doneUntil;
      const show = open || showDone;
      // Wasser-Fenster (0.10.70): Rezept noch nicht entschieden → fragen; „Hand“ gemerkt → Knopf „Automatik einrichten“
      const choice = b && b.status === "running" && b.water ? b.water.choice : null;
      if (choice === "ask" && !asked["c" + b.id]) { asked["c" + b.id] = true; setTimeout(() => ask(b, false), 0); }
      const showHand = !show && choice === "hand";
      knob.classList.toggle("hidden", !(show || showHand));
      document.body.classList.toggle("water-on", !!(show || showHand));
      if (showHand) {
        knob.textContent = "Wasser: von Hand · Automatik einrichten";
        knob.className = "water-knob keep";
        knob.onclick = () => ask(b, true);
        return;
      }
      if (!show) return;
      if (showDone) { knob.textContent = "Wasser fertig ✓"; knob.className = "water-knob keep done"; knob.onclick = null; return; }
      const l = look(o);
      knob.textContent = l.text;
      knob.className = "water-knob keep " + l.cls;
      knob.onclick = () => press(b, o, l.action, knob);
    }

    // Wasser-Fenster beim Teigstart (docs/konzept-wasser-anbindung.md 8): Hand oder Automatik, am Rezept gemerkt
    async function ask(b, again) {
      const buttons = again
        ? [{ label: "Abbrechen", value: false }, { label: "Automatik einrichten", value: "auto", kind: "primary" }]
        : [{ label: "Jetzt nicht", value: false }, { label: "Von Hand", value: "hand" },
           { label: "Automatik", value: "auto", kind: "primary" }];
      const c = await RB.dialog({ title: "Wasser", buttons: buttons, text: again
        ? "Dieses Rezept steht auf „Wasser von Hand“. Jetzt Automatik einrichten? Die Soll-Teigtemperatur wird am Rezept gespeichert."
        : "Für dieses Rezept ist beim Wasser noch nichts eingestellt. Von Hand wiegen oder per Automatik dosieren? Die Wahl wird am Rezept gemerkt." });
      if (c === "hand") { await opts.act(null, "batches/" + b.id + "/water-choice", { station: st, mode: "hand" }); return; }
      if (c !== "auto") return;
      const v = await RB.numpad({ title: "Soll-Teigtemperatur?", unit: "°C", decimal: true, max: 4, cancelLabel: "Zurück",
        text: "Gewünschte Temperatur des fertigen Teigs. Sie wird am Rezept gespeichert (z. B. 26)." });
      if (v === null || v === "") { await ask(b, again); return; }
      const body = { station: st, mode: "auto", temp_c: v };
      if (b.water && b.water.knead_missing) {
        // Knet-Erwärmung nach Knetzeit (0.10.74): Rezept ohne Knetzeit → hier mit abfragen, wird am Rezept gespeichert
        const slow = await RB.numpad({ title: "Knetzeit langsam?", unit: "min", max: 2, cancelLabel: "Zurück",
          text: "Minuten im langsamen Gang. Wird am Rezept gespeichert; danach rechnet die Knet-Erwärmung mit der Knetzeit." });
        if (slow === null) { await ask(b, again); return; }
        const fast = await RB.numpad({ title: "Knetzeit schnell?", unit: "min", max: 2, cancelLabel: "Zurück",
          text: "Minuten im schnellen Gang (0, wenn es keinen gibt)." });
        if (fast === null) { await ask(b, again); return; }
        body.knead_slow_min = slow === "" ? null : slow;
        body.knead_fast_min = fast === "" ? null : fast;
      }
      await opts.act(null, "batches/" + b.id + "/water-choice", body, 1000);
    }

    // Große Fläche, wenn die Wasserzeile die aktuelle Zutat ist (alles andere ist erledigt)
    function view(area, b, cur) {
      const o = order(b) || {};
      const t = b.water && b.water.temp;
      area.appendChild(el("div", "Wasser vom Wasser-Add-on: " + dec(cur.target_g / 1000, 2) + " l" +
        (o.temp_c !== null && o.temp_c !== undefined ? " · " + dec(o.temp_c) + " °C" : ""), "big-msg"));
      if (t && t.ice_g) area.appendChild(el("div", "Dazu " + t.ice_g + " g Scherbeneis (eigene Zeile, wird gewogen).", "item-sub"));
      area.appendChild(el("div", "Der Teig schließt ab, sobald das Wasser fertig ist.", "hint"));
      const row = el("div", null, "main-actions");
      const l = look(o);
      const big = el("button", l.text, l.action === "start" || l.action === "kalt" ? "go" : "");
      big.type = "button";
      big.addEventListener("click", () => press(b, o, l.action, big));
      row.appendChild(big);
      const hand = el("button", "Wasserstation", "");
      hand.type = "button";
      hand.addEventListener("click", openStation);
      row.appendChild(hand);
      area.appendChild(row);
    }

    // Hinweis an der Wasserzeile, wenn sie von Hand gewogen wird
    function handHint(b, cur) {
      const o = order(b);
      if (!o || o.state !== "hand" || (o.positions || []).indexOf(cur.position) < 0) return null;
      return (o.temp_c !== null && o.temp_c !== undefined ? "Wassertemperatur " + dec(o.temp_c) + " °C. " : "") + (o.message || "");
    }

    // M10-26: Teigtemperatur nach dem Kneten in der Chargenübersicht eintragen oder ändern (heute und gestern)
    async function tempList(box) {
      let rows;
      try { rows = (await RB.api("dough-temperatures?station=" + st)).rows; }
      catch (err) { box.textContent = err.message; return; }
      box.textContent = "";
      if (!rows.length) { box.appendChild(el("div", "Keine Teige mit Wasserrechnung von heute oder gestern.", "item-sub")); return; }
      const t = el("table", null, "list");
      const hr = el("tr");
      ["Charge", "Rezept", "Teig", "Teigtemperatur", ""].forEach((h) => hr.appendChild(el("th", h)));
      t.appendChild(el("thead")).appendChild(hr);
      const body = el("tbody");
      rows.forEach((r) => {
        const tr = el("tr");
        const missing = r.end_temp_c === null || r.end_temp_c === undefined;
        tr.appendChild(el("td", r.batch_no));
        tr.appendChild(el("td", r.recipe_name));
        tr.appendChild(el("td", String(r.dough_index)));
        tr.appendChild(el("td", missing ? "Temperatur fehlt" : dec(r.end_temp_c) + " °C", missing ? "warn-note" : ""));
        const cell = el("td", null, "b-acts");
        const bt = el("button", missing ? "Eintragen" : "Ändern", missing ? "go" : "keep");
        bt.type = "button";
        bt.addEventListener("click", () => enterTemp(r, box));
        cell.appendChild(bt);
        tr.appendChild(cell);
        body.appendChild(tr);
      });
      t.appendChild(body);
      box.appendChild(t);
    }

    async function enterTemp(r, box) {
      const v = await RB.numpad({ title: "Teigtemperatur nach dem Kneten", unit: "°C", decimal: true, max: 4,
        text: r.recipe_name + " · " + r.batch_no + " – direkt nach dem Kneten gemessen (Soll " + dec(r.target_c) + " °C).",
        cancelLabel: "Abbrechen" });
      if (v === null || v === "") return;
      try {
        const o = await RB.api("batches/" + r.batch_id + "/dough-temp", { method: "POST", body: { station: st, temp_c: v } });
        if (o.learned_k !== null && o.learned_k !== undefined) {
          if (o.learned_rate !== null && o.learned_rate !== undefined) {
            const own = o.rate_count >= o.rate_start_doughs;
            opts.info("Teig " + dec(o.end_temp_c) + " °C – Knet-Erwärmung " + dec(o.learned_k) + " K = " + dec(o.learned_rate, 2) +
              " K je Knetminute. " + (own ? "Eigener Wert jetzt " + dec(o.learned_mean_rate, 2) + " K/min."
                : "Gemessen " + o.rate_count + " von " + o.rate_start_doughs + " Teigen, bis dahin gilt der Startwert."));
          } else {
            opts.info("Teig " + dec(o.end_temp_c) + " °C – Knet-Erwärmung " + dec(o.learned_k) + " K (Mittel " + dec(o.learned_mean_k) + " K).");
          }
        } else {
          opts.info("Teigtemperatur " + dec(o.end_temp_c) + " °C eingetragen.");
        }
      } catch (err) { opts.info(err.message); }
      tempList(box);
    }

    function warning(b) {
      const t = b && b.status === "running" && b.water && b.water.temp;
      if (t && t.warning) RB.notice.set("water-warn", "orange", t.warning);
      else RB.notice.clear("water-warn");
    }

    // Live-Nachricht „water“ (≈ jede Sekunde während des Laufs)
    function live(b, m) {
      const o = order(b);
      if (!o || !b || m.batch_id !== b.id) return false;
      ["zustand", "platz", "strang", "progress_l", "blockiert", "offline"].forEach((k) => { if (k in m) o[k] = m[k]; });
      return true;
    }

    return { paint: paint, view: view, handHint: handHint, tempList: tempList, warning: warning, live: live,
             openStation: openStation, active: () => active };
  }

  window.RBWater = { create: create };
})();
