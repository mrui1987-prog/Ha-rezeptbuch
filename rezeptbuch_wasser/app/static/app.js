"use strict";
// Wasserdosierung – schlichte Oberfläche (Stufe 1). Alle Texte aus der Übersetzungstabelle.

let TR = {};
let INFO = {};
let CFG = null;
let STRANDS = {};
let PLAN = null;
let ENTITIES = [];
let LANG = "de";
let wizStep = 0;
let RUNS = [];
let FILTER = { area: "", device: "" };

const $ = (id) => document.getElementById(id);

function T(key, params) {
  let text = TR[key] || key;
  for (const [k, v] of Object.entries(params || {})) {
    text = text.split("{" + k + "}").join(fmt(v));
  }
  return text;
}

function fmt(v, digits) {
  if (typeof v !== "number") return v == null ? "" : String(v);
  const d = digits == null ? (Math.abs(v) < 10 ? 2 : 1) : digits;
  return v.toLocaleString(LANG === "de" ? "de-DE" : "en-GB", { maximumFractionDigits: d });
}

function msgText(m) {
  return m ? T(m.key, m.params) : "";
}

function toast(text, bad) {
  const el = $("toast");
  el.textContent = text;
  el.className = bad ? "bad" : "";
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.add("hidden"), 6000);
}

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const err = (data && data.error) || { key: "internal_error", params: {} };
    throw err;
  }
  return data;
}

function fail(err) {
  toast(err && err.key ? T(err.key, err.params) : String(err), true);
}

function num(id) {
  const raw = $(id).value.replace(",", ".").trim();
  return raw === "" ? null : Number(raw);
}

function translatePage() {
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = T(el.dataset.t); });
  document.documentElement.lang = LANG;
}

function strandsForMode(mode) {
  if (mode === "fixed") return ["fixed"];
  return ["cold", "warm"];
}

function fillSelect(sel, values, labelFn, current) {
  sel.innerHTML = "";
  for (const v of values) {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = labelFn(v);
    if (v === current) o.selected = true;
    sel.appendChild(o);
  }
}

// ---- status -----------------------------------------------------------------
async function pollStatus() {
  try {
    const st = await api("GET", "api/status");
    $("state").textContent = T("state_" + st.state);
    let detail = "";
    if (st.strand) detail = T("strand_" + st.strand) + (st.seconds ? " · " + fmt(st.seconds, 1) + " s" : "");
    $("state-detail").textContent = detail;
    $("state-message").textContent = msgText(st.message);
    $("btn-ack").classList.toggle("hidden", st.state !== "need_ack");
    $("btn-unlock").classList.toggle("hidden", !st.locked);
    $("btn-stop").disabled = !st.busy;
    stRenderStatus(st);
    stopDialog(st);
    stQueue();
    if (st.locked) showBanner(T("locked"));
    else if (INFO.configured) showBanner("");
    if (st.last) {
      const l = st.last;
      let text = T("last_result") + ": " + T("status_" + l.status);
      if (l.message) text += " – " + msgText(l.message);
      const r = l.result || {};
      if (r.delivered != null) text += " · " + T("delivered") + " " + fmt(r.delivered) + " l";
      if (r.deviation_l != null) text += " (" + T("deviation") + " " + fmt(r.deviation_l) + " l)";
      if (r.t_estimated != null) text += " · " + T("t_estimated") + " " + fmt(r.t_estimated, 1) + " °C";
      if (r.litres != null && r.delivered == null) text += " · " + fmt(r.litres) + " l";
      if (r.flow_lpm != null) text += " · " + fmt(r.flow_lpm) + " l/min";
      if (st.last.run_id !== pollStatus.lastRun) {
        pollStatus.lastRun = st.last.run_id;
        loadRuns().then(() => fillMeasureRuns(st.last.run_id));
        loadConfig(false);
      }
      $("last").textContent = text;
    }
  } catch (e) { /* show nothing, try again */ }
  setTimeout(pollStatus, 1000);
}

function showBanner(text) {
  const b = $("banner");
  b.textContent = text;
  b.classList.toggle("hidden", !text);
}

// ---- dosing -------------------------------------------------------------------
function renderPlan(p) {
  const box = $("plan");
  box.innerHTML = "";
  const mode = CFG.mode;
  if (p.errors.length) {
    box.innerHTML = "<p class='bad'></p>";
    box.firstChild.textContent = p.errors.map(msgText).join(" ");
    $("btn-run").classList.add("hidden");
    return;
  }
  const table = document.createElement("table");
  table.innerHTML = "<tr><th></th><th>" + T("litres") + "</th><th>" + T("seconds") + "</th><th></th></tr>";
  for (const part of p.parts) {
    const tr = document.createElement("tr");
    const stages = part.two_stage
      ? T("two_stage") + " (" + part.stages.map((s) => fmt(s, 1)).join(" + ") + " s)"
      : T("single_stage");
    [T("strand_" + part.strand), fmt(part.litres), fmt(part.seconds, 1), stages].forEach((v) => {
      const td = document.createElement("td");
      td.textContent = v;
      tr.appendChild(td);
    });
    table.appendChild(tr);
  }
  box.appendChild(table);
  const lines = [];
  if (p.t_warm != null && mode !== "fixed") lines.push(T("t_warm_eff") + ": " + fmt(p.t_warm, 1) + " °C");
  if (p.t_expected != null) lines.push(T("t_expected") + ": " + fmt(p.t_expected, 1) + " °C");
  if (p.preflow != null && p.parts.some((x) => x.strand === "warm")) {
    let line = T("plan_preflow", { preflow: p.preflow });
    const cal = STRANDS.warm || {};
    if (p.minutes_since_warm != null && cal.cooldown_min > 0 && p.minutes_since_warm < cal.cooldown_min) {
      line += " – " + T("plan_pipe_hot", { min: Math.round(p.minutes_since_warm) });
    }
    lines.push(line);
  }
  for (const w of p.warnings) lines.push("⚠ " + msgText(w));
  if (p.needs_confirm) lines.push("⚠ " + msgText(p.confirm));
  if (mode === "mixed_same_valve") {
    lines.push(p.parts[0] && p.parts[0].strand === "warm" ? T("mixer_warm_hint") : T("mixer_cold_hint"));
  }
  if (mode === "calc_only") lines.push(T("calc_only_hint"));
  if (mode !== "calc_only") lines.push(T("stir_hint"));
  for (const line of lines) {
    const el = document.createElement("p");
    el.textContent = line;
    if (line.startsWith("⚠")) el.className = "warn";
    box.appendChild(el);
  }
  const btn = $("btn-run");
  btn.classList.toggle("hidden", mode === "calc_only");
  btn.textContent = p.needs_confirm ? T("btn_start_anyway") : T("btn_start");
}

async function doPlan() {
  try {
    PLAN = await api("POST", "api/plan", { volume: num("dose-volume"), target: num("dose-target") });
    renderPlan(PLAN);
  } catch (e) { fail(e); }
}

async function doRun() {
  if (!PLAN) return;
  try {
    await api("POST", "api/run", { volume: num("dose-volume"), target: num("dose-target"),
      confirm: PLAN.needs_confirm === true });
    $("btn-run").classList.add("hidden");
  } catch (e) { fail(e); }
}

async function doManual() {
  try {
    await api("POST", "api/manual", { strand: $("manual-strand").value,
      seconds: num("manual-seconds"), kg: num("manual-kg") });
    toast(T("saved"));
    loadConfig(false);
    loadRuns();
  } catch (e) { fail(e); }
}

// ---- probe and calibration ------------------------------------------------------
async function doProbe() {
  try {
    await api("POST", "api/probe", { strand: $("probe-strand").value, seconds: num("probe-seconds") });
  } catch (e) { fail(e); }
}

function renderStrands() {
  const box = $("strands");
  box.innerHTML = "";
  const names = CFG.mode === "calc_only" ? ["cold", "warm", "fixed"] : strandsForMode(CFG.mode);
  for (const name of names) {
    const s = STRANDS[name];
    const card = document.createElement("div");
    card.className = "card";
    const h = document.createElement("h4");
    h.textContent = T("strand_" + name);
    card.appendChild(h);
    const fields = [["flow_lpm", "f_flow", "0.01"], ["dead_s", "f_dead", "0.1"], ["factor", "f_factor", "0.001"],
      ["offset_l", "f_offset", "0.01"]];
    if (name === "warm") {
      fields.push(["preflow_l", "f_preflow", "0.01"], ["preflow_hot_l", "f_preflow_hot", "0.01"],
        ["cooldown_min", "f_cooldown", "1"]);
    }
    const inputs = {};
    for (const [key, label, step] of fields) {
      const l = document.createElement("label");
      const span = document.createElement("span");
      span.textContent = T(label);
      const inp = document.createElement("input");
      inp.type = "number";
      inp.step = step;
      inp.value = s[key];
      inputs[key] = inp;
      l.append(span, inp);
      card.appendChild(l);
    }
    const row = document.createElement("div");
    row.className = "row";
    const save = document.createElement("button");
    save.textContent = T("btn_save");
    save.onclick = async () => {
      const values = {};
      for (const [k, inp] of Object.entries(inputs)) values[k] = Number(inp.value.replace(",", "."));
      try { await api("PUT", "api/strands/" + name, values); toast(T("saved")); loadConfig(false); } catch (e) { fail(e); }
    };
    const reset = document.createElement("button");
    reset.textContent = T("btn_reset_cal");
    reset.onclick = async () => {
      if (!confirm(T("confirm_reset"))) return;
      try { await api("POST", "api/strands/" + name + "/reset"); loadConfig(false); } catch (e) { fail(e); }
    };
    row.append(save, reset);
    card.appendChild(row);
    box.appendChild(card);
  }
}

// ---- measurement after a run and temperatures (0.1.1) -------------------------------
function runLitres(run) {
  const r = run.result || {};
  if (r.delivered != null) return r.delivered;
  if (r.litres != null) return r.litres;
  return run.steps.reduce((a, s) => a + (s.litres || 0), 0);
}

function fillMeasureRuns(selectId) {
  const sel = $("measure-run");
  const done = RUNS.filter((r) => r.status !== "running");
  const current = selectId != null ? String(selectId) : sel.value;
  sel.innerHTML = "";
  if (!done.length) {
    const o = document.createElement("option");
    o.value = "";
    o.textContent = T("measure_none");
    sel.appendChild(o);
    return;
  }
  for (const run of done) {
    const o = document.createElement("option");
    o.value = String(run.id);
    let kind = T("kind_" + run.kind);
    if (run.kind === "probe" && run.plan && run.plan.strand) kind += " " + T("strand_" + run.plan.strand);
    if (run.kind === "dose" && run.target_c != null) kind += " " + fmt(run.volume_l) + " l / " + fmt(run.target_c, 1) + " °C";
    const when = new Date(run.started_at * 1000).toLocaleString(LANG === "de" ? "de-DE" : "en-GB",
      { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    o.textContent = T("measure_run", { id: run.id, kind, when, litres: runLitres(run) });
    sel.appendChild(o);
  }
  if (done.some((r) => String(r.id) === current)) sel.value = current;
  prefillMeasure();
}

function prefillMeasure() {
  const id = $("measure-run").value;
  if (prefillMeasure.last === id) return;  // same run: keep inputs and result
  prefillMeasure.last = id;
  const run = RUNS.find((r) => String(r.id) === id);
  $("measure-kg").value = run && run.measured_kg != null ? run.measured_kg : "";
  $("measure-c").value = run && run.measured_c != null ? run.measured_c : "";
  $("measure-result").innerHTML = "";
}

async function applySuggestion(apply, button) {
  try {
    if (apply.kind === "strand") await api("PUT", "api/strands/" + apply.name, apply.values);
    else await api("PUT", "api/temps", apply.values);
    button.disabled = true;
    button.textContent = T("applied");
    await loadConfig(false);
  } catch (e) { fail(e); }
}

async function doMeasure() {
  const id = $("measure-run").value;
  if (!id) return;
  const box = $("measure-result");
  box.innerHTML = "";
  try {
    const r = await api("POST", "api/runs/" + id + "/measure", { kg: num("measure-kg"), temp_c: num("measure-c") });
    const lines = [];
    if (r.deviation_l != null) lines.push(T("measure_dev", { dl: r.deviation_l, pct: fmt(r.deviation_pct, 1) }));
    if (r.t_expected != null && num("measure-c") != null) {
      lines.push(T("measure_temp", { exp: fmt(r.t_expected, 1), meas: fmt(num("measure-c"), 1), dev: fmt(r.t_deviation, 1) }));
    }
    for (const line of lines) {
      const p = document.createElement("p");
      p.textContent = line;
      box.appendChild(p);
    }
    if (!r.suggestions.length) {
      const p = document.createElement("p");
      p.textContent = T("measure_ok");
      box.appendChild(p);
    }
    for (const sug of r.suggestions) {
      const row = document.createElement("div");
      row.className = "row";
      const t = document.createElement("span");
      t.textContent = "→ " + msgText(sug);
      const b = document.createElement("button");
      b.textContent = T("btn_apply");
      b.onclick = () => applySuggestion(sug.apply, b);
      row.append(t, b);
      box.appendChild(row);
    }
    await loadRunsData();
    loadConfig(false);
  } catch (e) { fail(e); }
}

function fillTemps() {
  const fixed = CFG.mode === "fixed";
  document.querySelectorAll(".for-mixed-t").forEach((el) => el.classList.toggle("hidden", fixed));
  document.querySelectorAll(".for-fixed-t").forEach((el) => el.classList.toggle("hidden", !fixed));
  if (document.activeElement && document.activeElement.closest("#temps-box")) return;
  $("t-cold").value = CFG.temps.cold;
  $("t-fixed").value = CFG.temps.fixed;
  $("t-warm").value = CFG.warm_source.measured != null ? CFG.warm_source.measured : "";
  $("t-warm").placeholder = CFG.warm_source.type === "tank" ? CFG.warm_source.temp : CFG.warm_source.setpoint;
}

async function saveTemps() {
  try {
    const values = CFG.mode === "fixed" ? { fixed: num("t-fixed") }
      : { cold: num("t-cold"), warm_measured: num("t-warm") };
    await api("PUT", "api/temps", values);
    toast(T("saved"));
    await loadConfig(false);
  } catch (e) { fail(e); }
}

// ---- runs ---------------------------------------------------------------------
async function loadRunsData(selectId) {
  try { RUNS = (await api("GET", "api/runs?limit=30")).runs; } catch (e) { return false; }
  fillMeasureRuns(selectId);
  return true;
}

async function loadRuns() {
  if (!(await loadRunsData())) return;
  const data = { runs: RUNS };
  const box = $("runs");
  box.innerHTML = "";
  if (!data.runs.length) {
    box.textContent = T("runs_empty");
    return;
  }
  const table = document.createElement("table");
  const head = ["col_time", "col_kind", "col_status", "col_strand", "col_cmd", "col_status_s",
    "col_litres", "col_flow", "col_closure", "col_flag", "col_manual"];
  table.innerHTML = "<tr>" + head.map((k) => "<th>" + T(k) + "</th>").join("") + "<th></th></tr>";
  for (const run of data.runs) {
    const when = new Date(run.started_at * 1000).toLocaleString(LANG === "de" ? "de-DE" : "en-GB");
    const steps = run.steps.length ? run.steps : [null];
    steps.forEach((s, i) => {
      const tr = document.createElement("tr");
      const cells = [
        i === 0 ? when : "", i === 0 ? T("kind_" + run.kind) : "",
        i === 0 ? T("status_" + run.status) + (run.message ? " – " + T(run.message) : "")
          + (run.measured_kg != null || run.measured_c != null
            ? " · " + T("measured_short") + (run.measured_kg != null ? " " + fmt(run.measured_kg, 3) + " kg" : "")
              + (run.measured_c != null ? " " + fmt(run.measured_c, 1) + " °C" : "") : "") : "",
        s ? T("strand_" + s.strand) : "", s ? fmt(s.cmd_s, 1) : "", s && s.status_s != null ? fmt(s.status_s, 1) : "",
        s && s.litres != null ? fmt(s.litres) : "", s && s.flow_lpm != null ? fmt(s.flow_lpm) : "",
        s ? T("closure_" + s.closure) : "", s && s.flag ? T("flag_" + s.flag) : "",
        s && s.manual_kg != null ? fmt(s.manual_kg, 3) : "",
      ];
      for (const c of cells) {
        const td = document.createElement("td");
        td.textContent = c;
        tr.appendChild(td);
      }
      const td = document.createElement("td");
      if (i === 0 && run.status !== "running" && run.kind !== "manual") {
        const m = document.createElement("button");
        m.textContent = T("btn_measure_run");
        m.onclick = () => {
          showTab("probe");
          fillMeasureRuns(run.id);
          $("measure-box").scrollIntoView({ behavior: "smooth" });
        };
        td.appendChild(m);
      }
      if (s && s.closure !== "manual") {
        const b = document.createElement("button");
        b.textContent = T("btn_manual");
        b.onclick = async () => {
          const raw = prompt(T("manual_prompt"), s.manual_kg != null ? String(s.manual_kg) : "");
          if (raw == null || raw.trim() === "") return;
          try {
            const r = await api("POST", "api/steps/" + s.id + "/manual", { kg: Number(raw.replace(",", ".")) });
            toast(T("manual_saved", { dev: r.deviation_pct == null ? "–" : fmt(r.deviation_pct, 1) }), r.outlier);
            loadRuns();
            loadConfig(false);
          } catch (e) { fail(e); }
        };
        td.appendChild(b);
      }
      tr.appendChild(td);
      table.appendChild(tr);
    });
  }
  box.appendChild(table);
}

// ---- setup wizard ---------------------------------------------------------------
const LIMIT_KEYS = ["max_volume_l", "buffer_pct", "buffer_min_s", "stage1_share", "pause_min_s",
  "pause_timeout_s", "two_stage_min_l", "cup_hint_l", "fixed_tol_c", "avg_runs", "outlier_pct",
  "lock_after", "poll_s", "close_retries", "close_retry_s", "warm_first_pct", "warm_trim_min_l", "trim_min_l", "flow_warn_pct", "min_part_l", "small_part_mode"];

function filteredEntities() {
  return ENTITIES.filter((e) => (!FILTER.area || e.area === FILTER.area) && (!FILTER.device || e.device_id === FILTER.device));
}

function entityOptions(domains, optional, current, unit) {
  const list = filteredEntities().filter((e) => domains.includes(e.entity_id.split(".")[0]) && (!unit || e.unit === unit || e.entity_id === current));
  const values = (optional ? [""] : []).concat(list.map((e) => e.entity_id));
  if (current && !values.includes(current)) values.push(current);
  return values;
}

function entityLabel(id) {
  if (!id) return T("none_option");
  const e = ENTITIES.find((x) => x.entity_id === id);
  return e ? e.name + " (" + id + ")" : id;
}

function renderSetup() {
  const cfg = CFG;
  const modes = $("mode-choices");
  modes.innerHTML = "";
  for (const m of ["calc_only", "fixed", "mixed_same_valve"]) {
    const l = document.createElement("label");
    l.className = "choice";
    const r = document.createElement("input");
    r.type = "radio";
    r.name = "mode";
    r.value = m;
    r.checked = cfg.mode === m;
    const b = document.createElement("strong");
    b.textContent = T("mode_" + m);
    const d = document.createElement("small");
    d.textContent = T("mode_desc_" + m);
    l.append(r, b, document.createElement("br"), d);
    modes.appendChild(l);
  }
  const dev = cfg.device;
  const valve = ENTITIES.find((e) => e.entity_id === dev.valve);
  FILTER = valve && valve.device_id ? { area: valve.area || "", device: valve.device_id } : { area: "", device: "" };
  renderFilters();
  renderDeviceSelects(dev);
  const timer = dev.timer;
  let kind = "none";
  if (timer) kind = timer.service === "hcu_integration.send_api_command" ? "hcu" : "custom";
  $("f-timer-kind").value = kind;
  $("f-timer-json").value = timer ? JSON.stringify(timer, null, 2) : "";
  $("f-timer-json-wrap").classList.toggle("hidden", kind !== "custom");
  $("f-cold").value = cfg.temps.cold;
  $("f-fixed").value = cfg.temps.fixed;
  $("f-warm-type").value = cfg.warm_source.type;
  $("f-setpoint").value = cfg.warm_source.setpoint;
  $("f-power").value = cfg.warm_source.power_kw;
  $("f-tank").value = cfg.warm_source.temp;
  $("f-warm-measured").value = cfg.warm_source.measured != null ? cfg.warm_source.measured : "";
  const lim = $("limits");
  lim.innerHTML = "";
  for (const k of LIMIT_KEYS) {
    const l = document.createElement("label");
    const s = document.createElement("span");
    s.textContent = T("lim_" + k);
    let i;
    if (k === "small_part_mode") {          // 0.1.6: choice instead of a number
      i = document.createElement("select");
      for (const v of [0, 1, 2]) {
        const o = document.createElement("option");
        o.value = String(v);
        o.textContent = T("small_mode_" + v);
        i.appendChild(o);
      }
    } else {
      i = document.createElement("input");
      i.type = "number";
      i.step = "any";
    }
    i.id = "lim-" + k;
    i.value = String(cfg.limits[k]);
    l.append(s, i);
    lim.appendChild(l);
  }
  showWizard();
}

const DEVICE_FIELDS = [["valve", ["valve", "switch"], null], ["counter", ["sensor"], "L"],
  ["flow_sensor", ["sensor"], null], ["connection", ["binary_sensor"], null], ["duty_cycle", ["binary_sensor"], null]];

function renderDeviceSelects(values) {
  for (const [key, domains, unit] of DEVICE_FIELDS) {
    fillSelect($("f-" + key), entityOptions(domains, true, values[key], unit), entityLabel, values[key]);
  }
}

function currentDeviceValues() {
  const out = {};
  for (const [key] of DEVICE_FIELDS) out[key] = $("f-" + key).value;
  return out;
}

function renderFilters() {
  const hasMeta = ENTITIES.some((e) => e.area || e.device_id);
  $("filter-area").parentElement.classList.toggle("hidden", !hasMeta);
  $("filter-device").parentElement.classList.toggle("hidden", !hasMeta);
  const areas = [...new Set(ENTITIES.map((e) => e.area).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  fillSelect($("filter-area"), [""].concat(areas), (v) => v || T("filter_all"), FILTER.area);
  const devices = new Map();
  for (const e of ENTITIES) {
    if (e.device_id && (!FILTER.area || e.area === FILTER.area)) devices.set(e.device_id, e.device || e.device_id);
  }
  const ids = [...devices.keys()].sort((a, b) => devices.get(a).localeCompare(devices.get(b)));
  if (FILTER.device && !devices.has(FILTER.device)) FILTER.device = "";
  fillSelect($("filter-device"), [""].concat(ids), (v) => (v ? devices.get(v) : T("filter_all")), FILTER.device);
}

function onFilterChange() {
  const values = currentDeviceValues();
  FILTER = { area: $("filter-area").value, device: $("filter-device").value };
  renderFilters();
  renderDeviceSelects(values);
}

function onValveChange() {
  const values = currentDeviceValues();
  const valve = ENTITIES.find((e) => e.entity_id === values.valve);
  if (!valve || !valve.device_id) return;
  FILTER = { area: valve.area || "", device: valve.device_id };
  if (!values.counter) {
    const counters = ENTITIES.filter((e) => e.device_id === valve.device_id && e.entity_id.startsWith("sensor.") && e.unit === "L");
    if (counters.length === 1) values.counter = counters[0].entity_id;
  }
  renderFilters();
  renderDeviceSelects(values);
}

function selectedMode() {
  const r = document.querySelector("input[name=mode]:checked");
  return r ? r.value : CFG.mode;
}

function wizardSteps() {
  return selectedMode() === "calc_only" ? [0, 2, 3] : [0, 1, 2, 3];
}

function showWizard() {
  const steps = wizardSteps();
  if (!steps.includes(wizStep)) wizStep = steps[0];
  document.querySelectorAll(".wizard").forEach((el) => {
    el.classList.toggle("hidden", Number(el.dataset.step) !== wizStep);
  });
  const mode = selectedMode();
  document.querySelectorAll(".for-fixed").forEach((el) => el.classList.toggle("hidden", mode !== "fixed"));
  document.querySelectorAll(".for-mixed").forEach((el) => el.classList.toggle("hidden", mode === "fixed"));
  const wt = $("f-warm-type").value;
  document.querySelectorAll(".for-instant").forEach((el) => el.classList.toggle("hidden", wt !== "instant"));
  document.querySelectorAll(".for-tank").forEach((el) => el.classList.toggle("hidden", wt !== "tank"));
  renderHeaterTable();
  const pos = steps.indexOf(wizStep);
  $("wiz-back").disabled = pos === 0;
  $("wiz-next").classList.toggle("hidden", pos === steps.length - 1);
  $("wiz-save").classList.toggle("hidden", pos !== steps.length - 1);
}

// ---- heater table (0.1.2): flow → reachable warm temperature at the entered power ----
const WATER_HEAT = 4.19;  // kJ/(kg·K), as in mixing.py

function renderHeaterTable() {
  const box = $("heater-table");
  const cold = num("f-cold");
  const set = num("f-setpoint");
  const power = num("f-power");
  box.innerHTML = "";
  $("heater-max").textContent = "";
  if (cold == null || power == null || power <= 0) return;
  const rise = (q) => power * 60 / (WATER_HEAT * q);  // K at full power
  if (set != null && set > cold) {
    const qmax = power * 60 / (WATER_HEAT * (set - cold));
    $("heater-max").textContent = T("heater_max", { setpoint: fmt(set, 1), flow: fmt(qmax, 1) });
  }
  const learned = STRANDS.warm && STRANDS.warm.flow_lpm;
  const flows = [];
  for (let q = 3; q <= 16; q += 1) flows.push(q);
  if (learned && !flows.some((q) => Math.abs(q - learned) < 0.05)) flows.push(Math.round(learned * 10) / 10);
  flows.sort((a, b) => a - b);
  const head = document.createElement("tr");
  for (const k of ["heater_col_flow", "heater_col_full", "heater_col_out", "heater_col_state"]) {
    const th = document.createElement("th");
    th.textContent = T(k);
    head.appendChild(th);
  }
  box.appendChild(head);
  for (const q of flows) {
    const full = cold + rise(q);
    const out = set != null ? Math.min(set, full) : full;
    const reserve = set != null && full >= set;
    const tr = document.createElement("tr");
    const isLearned = learned && Math.abs(q - learned) < 0.05;
    if (isLearned) tr.className = "mark";
    const cells = [
      fmt(q, 1) + (isLearned ? " (" + T("heater_learned") + ")" : ""),
      full > 95 ? "> 95 °C" : fmt(full, 1) + " °C",
      fmt(Math.min(out, 95), 1) + " °C",
      T(reserve ? "heater_reserve" : "heater_full"),
    ];
    for (const c of cells) {
      const td = document.createElement("td");
      td.textContent = c;
      tr.appendChild(td);
    }
    box.appendChild(tr);
  }
}

async function timerFromForm() {
  const kind = $("f-timer-kind").value;
  if (kind === "none") return null;
  if (kind === "custom") {
    try { return JSON.parse($("f-timer-json").value); } catch (e) { throw { key: "config_timer", params: { field: "JSON" } }; }
  }
  const valve = $("f-valve").value;
  const r = await api("GET", "api/hcu_timer?valve=" + encodeURIComponent(valve));
  return r.timer;
}

async function saveSetup() {
  try {
    const limits = {};
    for (const k of LIMIT_KEYS) {
      const v = Number($("lim-" + k).value.replace(",", "."));
      limits[k] = ["avg_runs", "lock_after", "close_retries", "small_part_mode"].includes(k) ? Math.round(v) : v;
    }
    const mode = selectedMode();
    const cfg = {
      mode,
      device: {
        valve: $("f-valve").value, counter: $("f-counter").value, flow_sensor: $("f-flow_sensor").value,
        connection: $("f-connection").value, duty_cycle: $("f-duty_cycle").value,
        timer: mode === "calc_only" ? null : await timerFromForm(),
      },
      temps: { cold: num("f-cold"), fixed: num("f-fixed") },
      warm_source: { type: $("f-warm-type").value, setpoint: num("f-setpoint"), power_kw: num("f-power"), temp: num("f-tank"),
        measured: num("f-warm-measured") },
      limits,
    };
    await api("PUT", "api/config", { config: cfg });
    toast(T("setup_done"));
    await loadConfig(true);
  } catch (e) { fail(e); }
}

async function doExport() {
  try {
    const doc = await api("GET", "api/config/export");
    const blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "wasserdosierung-konfiguration.json";
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) { fail(e); }
}

async function doImport(ev) {
  const file = ev.target.files[0];
  if (!file) return;
  try {
    const doc = JSON.parse(await file.text());
    await api("POST", "api/config/import", doc);
    toast(T("imported"));
    await loadConfig(true);
  } catch (e) { fail(e.key ? e : { key: "import_json" }); }
  ev.target.value = "";
}


// ---- 0.1.4 Stationsansicht ------------------------------------------------------------
// Handbetrieb: Sollmenge und Solltemperatur über das Zahlenfeld, Plan, Start/Weiter/STOPP,
// Balken Warm/Kalt/Gesamt. Der Zähler meldet nur am Anfang und nach dem Schließen –
// die Balken laufen deshalb nach der Zeit („≈“) und springen am Ende auf den Messwert.
const ST = { vol: null, temp: null, plan: null, prog: null, lastRunShown: null };
let PAD = null;

function stLoad() {
  try {
    const v = JSON.parse(localStorage.getItem("rbw_station") || "{}");
    ST.vol = typeof v.vol === "number" ? v.vol : null;
    ST.temp = typeof v.temp === "number" ? v.temp : null;
  } catch (e) { /* no storage */ }
}

function stSave() {
  try { localStorage.setItem("rbw_station", JSON.stringify({ vol: ST.vol, temp: ST.temp })); } catch (e) { /* ignore */ }
}

function showStation(on) {
  $("station").classList.toggle("hidden", !on);
  $("menu-view").classList.toggle("hidden", on);
  if (on) stRenderSet();
}

function stRenderSet() {
  const mode = CFG ? CFG.mode : "calc_only";
  $("st-vol-num").textContent = ST.vol == null ? "–" : fmt(ST.vol, 2);
  const fixed = mode === "fixed";
  $("st-temp").classList.toggle("off", fixed);
  $("st-temp").disabled = fixed;
  $("st-temp-num").textContent = fixed ? fmt(CFG.temps.fixed, 1) : (ST.temp == null ? "–" : fmt(ST.temp, 1));
}

async function stPlan() {
  stRenderSet();
  ST.plan = null;
  const box = $("st-plan");
  box.textContent = "";
  if (ST.vol == null) { stButtons(); return; }
  try {
    ST.plan = await api("POST", "api/plan", { volume: ST.vol, target: CFG.mode === "fixed" ? null : ST.temp });
  } catch (e) { fail(e); stButtons(); return; }
  const p = ST.plan;
  const parts = [];
  if (p.errors.length) {
    const el = document.createElement("span");
    el.className = "warn";
    el.textContent = p.errors.map(msgText).join(" ");
    box.appendChild(el);
  } else {
    for (const part of p.parts) parts.push(T("strand_" + part.strand) + " " + fmt(part.litres) + " l");
    if (p.t_expected != null) parts.push(T("st_expected", { t: fmt(p.t_expected, 1) }));
    box.appendChild(document.createTextNode(parts.join(" · ")));
    for (const w of p.warnings.concat(p.needs_confirm ? [p.confirm] : [])) {
      const el = document.createElement("div");
      el.className = "warn";
      el.textContent = "⚠ " + msgText(w);
      box.appendChild(el);
    }
  }
  stBarsFromPlan();
  stButtons();
}

function stStrands() {
  const mode = CFG ? CFG.mode : "calc_only";
  return mode === "fixed" ? ["fixed"] : ["warm", "cold"];
}

function stBarsFromPlan() {
  const p = ST.plan;
  const rows = {};
  for (const n of stStrands()) rows[n] = { target: 0, est: 0, done: 0 };
  if (p && !p.errors.length) for (const part of p.parts) rows[part.strand] = { target: part.litres, est: 0, done: 0 };
  stRenderBars(rows, { target: ST.vol || 0, est: 0, done: 0 }, "plan");
}

function stRenderBars(rows, total, phase) {
  const box = $("st-bars");
  box.textContent = "";
  const entries = Object.entries(rows).concat([["total", total]]);
  for (const [name, r] of entries) {
    const row = document.createElement("div");
    row.className = "st-bar " + name;
    const nm = document.createElement("span");
    nm.className = "name";
    nm.textContent = name === "total" ? T("st_total") : T("strand_" + name);
    const track = document.createElement("div");
    track.className = "track";
    const fill = document.createElement("div");
    fill.className = "fill";
    const shown = phase === "run" ? r.est : (phase === "done" ? r.done : 0);
    const scale = Math.max(r.target || 0, shown || 0);
    fill.style.width = scale > 0 ? Math.min(100, shown / scale * 100) + "%" : "0";
    track.appendChild(fill);
    const val = document.createElement("span");
    val.className = "val num";
    val.textContent = (phase === "plan" ? "" : (phase === "run" && r.est > r.done + 0.001 ? "≈ " : "") + fmt(shown) + " / ")
      + fmt(r.target || 0) + " l";
    const sm = document.createElement("small");
    sm.textContent = phase === "run" ? (r.est > r.done + 0.001 ? T("st_est") : (r.done > 0 ? T("st_measured") : ""))
      : (phase === "done" ? T("st_measured") : "");
    val.appendChild(sm);
    if (phase === "done") {
      row.classList.add(Math.abs((r.done || 0) - (r.target || 0)) > 0.2 ? "dev" : "done");
    }
    row.append(nm, track, val);
    box.appendChild(row);
  }
}

function stButtons(st) {
  st = st || stButtons.last || {};
  stButtons.last = st;
  const busy = !!st.busy;
  const p = ST.plan;
  const ok = p && !p.errors.length && CFG && CFG.mode !== "calc_only" && INFO.configured && !st.locked;
  $("st-start").disabled = busy || !ok;
  $("st-start").textContent = p && p.needs_confirm ? T("btn_start_anyway") : T("btn_start");
  $("st-ack").classList.toggle("hidden", st.state !== "need_ack");
  $("st-ack").classList.toggle("blink", st.state === "need_ack");
  $("st-stop").disabled = !busy;
  $("st-vol").disabled = busy;
  $("st-temp").disabled = busy || (CFG && CFG.mode === "fixed");
}

function stRenderStatus(st) {
  $("st-state").textContent = T("state_" + st.state);
  const banner = st.locked ? T("locked") : (INFO.configured ? "" : T("not_configured"));
  $("st-banner").textContent = banner;
  $("st-banner").classList.toggle("hidden", !banner);
  const msgBox = $("st-msg");
  let text = "";
  let cls = "";
  if (st.state === "need_ack") { text = msgText(st.message) || T("switch_to_cold"); cls = "ack"; }
  else if (st.busy && st.strand) {
    text = T("strand_" + st.strand) + (st.seconds ? " · " + fmt(st.seconds, 1) + " s" : "") + " – " + T("state_" + st.state);
    cls = "info";
  }
  if (st.busy && st.progress) {
    ST.prog = st.progress;
    const rows = {};
    for (const n of stStrands()) rows[n] = st.progress.strands[n] || { target: 0, est: 0, done: 0 };
    stRenderBars(rows, st.progress.total, "run");
  } else if (!st.busy && st.last && st.last.run_id !== ST.lastRunShown && ST.prog) {
    ST.lastRunShown = st.last.run_id;
    const r = st.last.result || {};
    const rows = {};
    for (const n of stStrands()) {
      const pr = ST.prog.strands[n] || { target: 0 };
      const got = r.by_strand && r.by_strand[n] != null ? r.by_strand[n] : (pr.done || 0);
      rows[n] = { target: pr.target, done: got, est: got };
    }
    const tot = { target: ST.prog.total.target, done: r.delivered != null ? r.delivered : ST.prog.total.done };
    stRenderBars(rows, tot, "done");
    ST.prog = null;
  }
  if (!st.busy && st.last && st.last.run_id === ST.lastRunShown && !text) {
    const r = st.last.result || {};
    text = T("status_" + st.last.status);
    if (r.delivered != null) text += " · " + fmt(r.delivered) + " l";
    if (r.t_estimated != null) text += " · ≈ " + fmt(r.t_estimated, 1) + " °C";
    if (st.last.status === "done") text += " – " + T("stir_hint");
    cls = st.last.status === "done" ? "info" : "ack";
  }
  msgBox.textContent = text;
  msgBox.className = "st-msg " + cls;
  stButtons(st);
}

async function stStart() {
  if (!ST.plan) return;
  try {
    await api("POST", "api/run", { volume: ST.vol, target: CFG.mode === "fixed" ? null : ST.temp,
      confirm: ST.plan.needs_confirm === true });
    ST.lastRunShown = null;
  } catch (e) { fail(e); }
}

// 0.1.5: Aufträge vom Rezeptserver – Warteschlange wie beim Drucker
async function stQueue() {
  let list = [];
  try { list = (await api("GET", "api/auftraege")).auftraege || []; } catch (e) { return; }
  const box = $("st-queue");
  const sig = JSON.stringify(list.map((o) => [o.id, o.zustand, o.platz, o.blockiert, o.strang]));
  if (sig === stQueue.sig) return;
  stQueue.sig = sig;
  box.textContent = "";
  box.classList.toggle("hidden", !list.length);
  if (!list.length) return;
  const h = document.createElement("h3");
  h.textContent = T("st_queue");
  box.appendChild(h);
  for (const o of list) {
    const row = document.createElement("div");
    row.className = "st-q" + (o.platz === 1 ? " first" : "");
    const what = document.createElement("div");
    what.className = "what";
    const temp = o.temp_c != null ? " · " + fmt(o.temp_c, 1) + " °C" : "";
    what.textContent = T("st_place", { n: o.platz }) + " · " + (o.teig || o.id) + " · " + fmt(o.menge_l, 2) + " l" + temp;
    const sm = document.createElement("small");
    sm.textContent = [o.station, T("z_" + o.zustand) + (o.strang ? " (" + T("strand_" + o.strang) + ")" : ""),
      o.blockiert ? T("st_blocked") : ""].filter(Boolean).join(" · ");
    what.appendChild(sm);
    row.appendChild(what);
    const id = encodeURIComponent(o.id);
    if (o.zustand === "bereit") {
      const go = document.createElement("button");
      go.type = "button";
      go.className = "go" + (o.blockiert ? "" : " blink");
      go.disabled = !!o.blockiert;
      go.textContent = T("st_auto");
      go.onclick = () => api("POST", "api/auftrag/" + id + "/weiter", { schritt: "start" })
        .then(() => { ST.lastRunShown = null; stQueue.sig = null; }).catch(fail);
      row.appendChild(go);
    }
    if (o.zustand === "wartet" || o.zustand === "bereit") {
      const del = document.createElement("button");
      del.type = "button";
      del.textContent = T("st_discard");
      del.onclick = () => api("POST", "api/auftrag/" + id + "/verwerfen").then(() => { stQueue.sig = null; }).catch(fail);
      row.appendChild(del);
    }
    box.appendChild(row);
  }
}

// Zahlenfeld (statt Tastatur, wie an der Station)
function padOpen(title, value, digits, onOk) {
  PAD = { text: value == null ? "" : String(value).replace(".", ","), digits, onOk, fresh: true };
  $("pad-title").textContent = title;
  $("pad-show").textContent = PAD.text || "0";
  $("pad-back").classList.remove("hidden");
}

function padKey(k) {
  if (!PAD) return;
  if (PAD.fresh && k !== "⌫") PAD.text = "";
  PAD.fresh = false;
  if (k === "⌫") PAD.text = PAD.text.slice(0, -1);
  else if (k === ",") { if (!PAD.text.includes(",")) PAD.text = (PAD.text || "0") + ","; }
  else {
    const dec = PAD.text.split(",")[1];
    if (dec != null && dec.length >= PAD.digits) return;
    if (PAD.text.length < 6) PAD.text += k;
  }
  $("pad-show").textContent = PAD.text || "0";
}

function padClose(ok) {
  $("pad-back").classList.add("hidden");
  if (ok && PAD) {
    const v = PAD.text === "" ? null : Number(PAD.text.replace(",", "."));
    PAD.onOk(Number.isFinite(v) ? v : null);
  }
  PAD = null;
}

function stInit() {
  const grid = $("pad-grid");
  for (const k of ["7", "8", "9", "4", "5", "6", "1", "2", "3", ",", "0", "⌫"]) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = k;
    b.onclick = () => padKey(k);
    grid.appendChild(b);
  }
  $("pad-ok").onclick = () => padClose(true);
  $("pad-cancel").onclick = () => padClose(false);
  $("st-vol").onclick = () => padOpen(T("st_vol") + " (l)", ST.vol, 2, (v) => { ST.vol = v; stSave(); stPlan(); });
  $("st-temp").onclick = () => padOpen(T("st_temp") + " (°C)", ST.temp, 1, (v) => { ST.temp = v; stSave(); stPlan(); });
  $("st-start").onclick = stStart;
  $("st-ack").onclick = () => api("POST", "api/ack").catch(fail);
  $("st-stop").onclick = () => api("POST", "api/stop").catch(fail);
  $("st-menu").onclick = () => showStation(false);
  $("btn-station").onclick = () => { showStation(true); stPlan(); };
  $("st-version").textContent = "v" + INFO.version;
  $("stop-cont").onclick = () => stopDecide("continue");
  $("stop-abort").onclick = () => stopDecide("abort");
  stLoad();
}


// ---- 0.1.7 Abfrage nach STOPP: Abbrechen oder Weitermachen -------------------------
let STOP_SENT = false;
function stopDialog(st) {
  const on = st.state === "stopped";
  $("stop-back").classList.toggle("hidden", !on);
  if (!on) { STOP_SENT = false; return; }
  $("stop-text").textContent = msgText(st.message) || T("stopped_ask");
  $("stop-meas").classList.toggle("hidden", !(st.measuring || STOP_SENT));
  $("stop-cont").classList.toggle("hidden", !st.can_resume);
  $("stop-cont").disabled = STOP_SENT;
  $("stop-abort").disabled = STOP_SENT;
}

async function stopDecide(action) {
  STOP_SENT = true;
  $("stop-cont").disabled = true;
  $("stop-abort").disabled = true;
  try { await api("POST", "api/decide", { action }); } catch (e) { STOP_SENT = false; fail(e); }
}

// ---- loading ----------------------------------------------------------------------
async function loadConfig(withEntities) {
  const data = await api("GET", "api/config");
  CFG = data.config;
  STRANDS = data.strands;
  INFO.configured = data.configured;
  if (withEntities) {
    try { ENTITIES = (await api("GET", "api/entities")).entities; } catch (e) { ENTITIES = []; }
    renderSetup();
  }
  const names = strandsForMode(CFG.mode);
  fillSelect($("probe-strand"), names, (n) => T("strand_" + n), $("probe-strand").value);
  fillSelect($("manual-strand"), ["cold", "warm", "fixed"], (n) => T("strand_" + n), $("manual-strand").value);
  $("manual-box").classList.toggle("hidden", CFG.mode !== "calc_only");
  $("btn-probe").disabled = CFG.mode === "calc_only";
  renderStrands();
  fillTemps();
  if (!data.configured) showBanner(T("not_configured"));
}

function showTab(name) {
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("hidden", s.id !== "tab-" + name));
  if (name === "runs") loadRuns();
}

async function init() {
  INFO = await api("GET", "api/info");
  LANG = INFO.lang;
  TR = await api("GET", "api/i18n");
  translatePage();
  $("version").textContent = "v" + INFO.version;
  document.querySelectorAll("nav button").forEach((b) => { b.onclick = () => showTab(b.dataset.tab); });
  document.querySelectorAll(".quick").forEach((b) => { b.onclick = () => { $("probe-seconds").value = b.dataset.sec; }; });
  $("btn-plan").onclick = doPlan;
  $("btn-run").onclick = doRun;
  $("btn-probe").onclick = doProbe;
  $("btn-manual").onclick = doManual;
  $("btn-stop").onclick = () => api("POST", "api/stop").catch(fail);
  $("btn-ack").onclick = () => api("POST", "api/ack").catch(fail);
  $("btn-unlock").onclick = () => api("POST", "api/unlock").catch(fail);
  $("wiz-next").onclick = () => { const s = wizardSteps(); wizStep = s[Math.min(s.indexOf(wizStep) + 1, s.length - 1)]; showWizard(); };
  $("wiz-back").onclick = () => { const s = wizardSteps(); wizStep = s[Math.max(s.indexOf(wizStep) - 1, 0)]; showWizard(); };
  $("wiz-save").onclick = saveSetup;
  $("mode-choices").onchange = showWizard;
  $("f-warm-type").onchange = showWizard;
  for (const id of ["f-cold", "f-setpoint", "f-power"]) $(id).addEventListener("input", renderHeaterTable);
  $("f-timer-kind").onchange = () => $("f-timer-json-wrap").classList.toggle("hidden", $("f-timer-kind").value !== "custom");
  $("btn-export").onclick = doExport;
  $("btn-measure").onclick = doMeasure;
  $("measure-run").onchange = prefillMeasure;
  $("btn-temps").onclick = saveTemps;
  $("filter-area").onchange = () => { $("filter-device").value = ""; onFilterChange(); };
  $("filter-device").onchange = onFilterChange;
  $("f-valve").onchange = onValveChange;
  $("import-file").onchange = doImport;
  await loadConfig(true);
  await loadRunsData();
  stInit();
  if (!INFO.configured) showTab("setup");
  showStation(!!INFO.configured);
  if (INFO.configured) stPlan();
  pollStatus();
}

init().catch(fail);
