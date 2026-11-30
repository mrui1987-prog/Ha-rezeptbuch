/* HA-Rezeptbuch – Hilfen für die gemeinsame Admin-Gestaltung (Oberfläche Stufe 2 Teil 2, docs/oberflaeche-konzept.md).
   Nur Darstellung, keine Logik: Tabellen mit Kopfzeile und mindestens 4 Spalten bekommen die Klasse „rb-cards“,
   jede Zelle trägt die Spaltenüberschrift als data-label. ui/admin.css zeigt solche Tabellen am Handy als Karten.
   Ausnahme: Tabellen mit Klasse „no-cards“, in Fenstern (.dlg) oder mit zusammengefassten Kopfzellen (colspan). */
"use strict";

(function () {
  function headerCells(table) {
    const head = table.tHead && table.tHead.rows[0] ? table.tHead.rows[0] : table.rows[0];
    if (!head) return null;
    const cells = Array.from(head.cells);
    if (!cells.length || cells.some((c) => c.tagName !== "TH" || c.colSpan > 1)) return null;
    return { row: head, labels: cells.map((c) => c.textContent.trim()) };
  }

  function mark(table) {
    if (table.classList.contains("no-cards") || table.closest(".dlg")) return;
    const head = headerCells(table);
    if (!head || head.labels.length < 4) return;
    table.classList.add("rb-cards");
    head.row.classList.add("rb-head");
    Array.from(table.rows).forEach((row) => {
      if (row === head.row) return;
      const cells = Array.from(row.cells);
      if (cells.length === 1 && cells[0].colSpan > 1) { row.classList.add("rb-wide"); return; }   // Detail-/Gruppenzeile
      cells.forEach((cell, i) => {
        const label = head.labels[i] || "";
        if (cell.getAttribute("data-label") !== label) cell.setAttribute("data-label", label);
      });
    });
  }

  let queued = false;
  function scan() {
    queued = false;
    document.querySelectorAll("table").forEach(mark);
  }
  function queue() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(scan);
  }

  function start() {
    scan();
    // Die Seiten bauen ihre Tabellen per Skript neu auf; nur Kindknoten beobachten (data-label löst nichts aus)
    new MutationObserver(queue).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
