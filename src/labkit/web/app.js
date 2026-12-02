"use strict";
const $ = (id) => document.getElementById(id);
const element = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const pretty = (data) => JSON.stringify(data, null, 2);
const states = [
  "QUEUED",
  "RUNNING",
  "SUCCEEDED",
  "FAILED",
  "INTERRUPTED",
  "CANCELLED",
  "PREPARED",
  "UNKNOWN",
  "AWAITING_SYNC",
];
let current = "explorer",
  rows = [],
  visibleLimit = 50,
  selected = "",
  selectedAttempt = "",
  detail = null;
let telemetry = null,
  busy = false,
  summaryQuery = null,
  detailSeq = 0;
async function api(route, args = {}) {
  const response = await fetch(
    "/api/" + route + "?" + new URLSearchParams(args),
    { cache: "no-store" },
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}
function showError(error) {
  $("error").hidden = !error;
  $("error").textContent = error ? String(error.message || error) : "";
}
function options(select, choices, empty = false) {
  const old = select.value;
  select.replaceChildren();
  if (empty) select.add(new Option("Choose a run", ""));
  for (const [value, label] of choices) select.add(new Option(label, value));
  if ([...select.options].some((o) => o.value === old)) select.value = old;
}
function badge(state) {
  return element("span", state, "badge s-" + state);
}
function timeLabel(value) {
  return value ? new Date(value).toLocaleString() : "—";
}
function usageLabel(record) {
  const usage = record.reported_usage;
  if (!usage) return "No report";
  return (usage.amount_usd ?? "Unknown") + " · " + usage.since + " to " + usage.until + " · " + usage.scope;
}
function kvTable(headers, lines) {
  const wrap = element("div", undefined, "scroll"),
    table = element("table");
  const head = element("thead"),
    hr = element("tr"),
    body = element("tbody");
  for (const h of headers) hr.append(element("th", h));
  head.append(hr);
  for (const line of lines) {
    const tr = element("tr");
    for (const cell of line)
      tr.append(element("td", cell == null ? "—" : cell));
    body.append(tr);
  }
  table.append(head, body);
  wrap.append(table);
  return wrap;
}
function renderRows() {
  const needle = $("search").value.trim().toLowerCase(),
    state = $("state").value;
  const filtered = rows.filter(
    (r) =>
      (!state || r.state === state) &&
      [r.name, r.id, r.batch_id, r.description, r.backend, r.profile, ...r.tags]
        .join(" ")
        .toLowerCase()
        .includes(needle),
  );
  const order = $("sort").value;
  if (order === "old") filtered.reverse();
  if (order === "name") filtered.sort((a, b) => a.name.localeCompare(b.name));
  if (order === "seed") filtered.sort((a, b) => a.seed - b.seed);
  $("rows").replaceChildren();
  for (const r of filtered.slice(0, visibleLimit)) {
    const tr = element("tr"),
      cell = element("td"),
      button = element("button", r.name, "row-button");
    if (r.id === selected) tr.dataset.selected = "yes";
    button.title = r.id;
    button.addEventListener("click", async () => {
      showError(null);
      selected = r.id;
      selectedAttempt = "";
      renderRows();
      await loadDetail(true);
    });
    cell.append(button, element("code", r.id.slice(0, 12), "run-id"));
    const status = element("td");
    status.append(badge(r.state));
    tr.append(
      cell,
      status,
      element("td", [r.backend, r.profile].filter(Boolean).join(" · ")),
      element("td", r.seed),
      element("td", r.tags.join(", ") || "—"),
      element("td", timeLabel(r.created_at)),
    );
    $("rows").append(tr);
  }
  $("run-count").textContent =
    filtered.length +
    " matching run" +
    (filtered.length === 1 ? "" : "s") +
    (filtered.length > visibleLimit
      ? " · first " + visibleLimit + " shown"
      : "");
  $("more").hidden = filtered.length <= visibleLimit;
  if (!filtered.length) {
    const tr = element("tr"),
      td = element(
        "td",
        rows.length
          ? "No runs match your filters."
          : "No runs have been submitted to this project.",
      );
    td.colSpan = 6;
    tr.append(td);
    $("rows").append(tr);
  }
}
function drawChart(canvas, series, xLabel, yLabel) {
  const box = canvas.getBoundingClientRect();
  if (!box.width) return;
  const w = Math.max(230, box.width),
    h = Math.max(140, box.height),
    dpr = devicePixelRatio || 1;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  const g = canvas.getContext("2d");
  g.scale(dpr, dpr);
  g.clearRect(0, 0, w, h);
  const pts = series.flatMap((s) => s.points);
  if (!pts.length) {
    g.fillStyle = "#516864";
    g.fillText("No recorded observations", 12, 40);
    return;
  }
  const xs = pts.map((p) => p[0]),
    ys = pts.map((p) => p[1]),
    min = (a) => a.reduce((x, v) => Math.min(x, v), Infinity),
    max = (a) => a.reduce((x, v) => Math.max(x, v), -Infinity);
  const left = min(xs),
    right = max(xs),
    low = min(ys),
    high = max(ys),
    x0 = 68,
    y0 = 17,
    x1 = w - 20,
    y1 = h - 40;
  const fraction = (v, a, b) =>
    a === b
      ? 0.5
      : Number.isFinite(b - a)
        ? (v - a) / (b - a)
        : (v / 2 - a / 2) / (b / 2 - a / 2);
  const px = (x) => x0 + fraction(x, left, right) * (x1 - x0),
    py = (y) => y1 - fraction(y, low, high) * (y1 - y0);
  g.font = "11px monospace";
  g.strokeStyle = "#dce4de";
  g.fillStyle = "#435f56";
  for (let i = 0; i < 5; i++) {
    const f = i / 4,
      y = y1 - f * (y1 - y0);
    g.beginPath();
    g.moveTo(x0, y);
    g.lineTo(x1, y);
    g.stroke();
    if (high !== low || i === 2)
      g.fillText((low * (1 - f) + high * f).toPrecision(3), 4, y + 3);
  }
  g.fillText(String(left), x0, y1 + 16);
  if (left !== right)
    g.fillText(String(right), Math.max(x0 + 30, x1 - 24), y1 + 16);
  g.fillText(xLabel, (x0 + x1) / 2, y1 + 32);
  g.fillText(yLabel.slice(0, 45), x0, 11);
  const colors = ["#007260", "#a65d1d", "#4f62a4"];
  series.forEach((s, i) => {
    g.strokeStyle = g.fillStyle = colors[i % colors.length];
    g.lineWidth = 2;
    g.beginPath();
    s.points.forEach(([x, y], j) =>
      j ? g.lineTo(px(x), py(y)) : g.moveTo(px(x), py(y)),
    );
    g.stroke();
    if (s.points.length <= 60)
      for (const [x, y] of s.points) {
        g.beginPath();
        g.arc(px(x), py(y), 2.6, 0, Math.PI * 2);
        g.fill();
      }
  });
}
function renderCurve() {
  if (!detail || detail.cached_only || detail.selected == null) return;
  const metric = $("series").value;
  const points = detail.metrics
    .filter((r) => Object.hasOwn(r.metrics, metric))
    .map((r) => [r.step, r.metrics[metric]]);
  drawChart($("curve"), [{ points }], "step", metric);
  $("curve-note").textContent =
    "Recorded points · linear axes · " +
    detail.metrics.length +
    " of " +
    detail.metric_count +
    " most recent metric events shown.";
}
function renderLog() {
  if (!detail) return;
  if (detail.cached_only) {
    const observation = detail.remote.details || {};
    const text = observation[$("log-kind").value + "_tail"];
    $("log").textContent = detail.selected != null && observation.attempt === detail.selected && typeof text === "string"
      ? "[Last host observation · up to 4 KiB]\n" + (text || "(empty)")
      : "No cached log for this attempt.";
    return;
  }
  if (detail.selected == null) return;
  const log = detail[$("log-kind").value];
  $("log").textContent =
    (log.truncated ? "[last 16 KiB]\n" : "") + (log.text || "(empty)");
}
async function loadDetail(scroll = false) {
  if (!selected) return;
  const seq = ++detailSeq;
  try {
    const q = { run: selected };
    if (selectedAttempt) q.attempt = selectedAttempt;
    const d = await api("run", q);
    if (seq !== detailSeq) return;
    detail = d;
    const r = d.run;
    $("detail").hidden = false;
    $("run-name").textContent = r.name;
    $("run-desc").textContent = r.description || r.id;
    options($("attempt"), [
      ["", "Latest attempt"],
      ...r.attempts.map((a) => [
        String(a.number),
        "#" + a.number + " · " + a.state,
      ]),
    ]);
    $("attempt").value = selectedAttempt;
    $("outputs").replaceChildren();
    $("run-state").replaceChildren(badge(r.state));
    $("metric-panel").hidden = Boolean(d.cached_only);
    $("remote-info").hidden = !d.remote;
    if (d.remote) {
      const j = d.remote;
      const admission = r.attempts.find(a => a.number === d.selected);
      const devices = admission?.resources?.inventory || [];
      const facts = [
        ["Backend and profile", [j.backend, j.profile].filter(Boolean).join(" · ")],
        ["Connection at last check", j.connection],
        ["Last host observation", timeLabel(j.observed_at)],
        ["Observed state", j.remote_state],
        ["Last synchronization status", j.sync],
        ["Cancellation requested", j.cancel_requested == null ? null : j.cancel_requested ? "Yes" : "No"],
        ["Queue ID", j.queue_id], ["Snapshot SHA-256", j.snapshot],
      ];
      if (j.instance_id != null) facts.splice(1, 0, ["Vast instance", String(j.instance_id)]);
      if (devices.length) facts.push(["Assigned GPUs", devices.map(g => g.name + " · " + g.uuid).join(", ")]);
      if (j.progress?.message && d.selected === r.attempts.at(-1)?.number)
        facts.push(["Last progress message", j.progress.message]);
      if (j.details?.error) facts.push(["Diagnostic error", j.details.error]);
      if (j.details?.progress_error) facts.push(["Progress diagnostic error", j.details.progress_error]);
      $("remote-observation").replaceChildren(kvTable(["Field", "Recorded value"], facts));
    }
    $("run-evidence").textContent = pretty({
      run: r.id,
      batch: r.batch_id,
      seed: r.seed,
      config: r.config,
      attempts: r.attempts,
      environment: d.environment,
      metadata: d.metadata,
    });
    if (d.cached_only) {
      renderLog();
      const observation = d.remote.details || {};
      if (observation.attempt === d.selected && Array.isArray(observation.checkpoints)) {
        $("outputs").append(element("p", "Observed checkpoints · " + observation.checkpoints.length +
          " of " + observation.checkpoint_count + " shown."));
        if (observation.checkpoints.length) $("outputs").append(kvTable(["Name", "Bytes"],
          observation.checkpoints.map(c => [c.name, c.size])));
      } else {
        $("outputs").append(element("p", "No checkpoint observation for this attempt."));
      }
      if (d.remote.sync !== "VERIFIED") $("outputs").append(element("p", "Full evidence requires remote sync.", "muted"));
    } else if (d.selected === null) {
      $("run-state").append(" · Awaiting an execution attempt");
      $("curve-note").textContent = "No measurements yet.";
      options($("series"), []);
      $("log").textContent = "";
      drawChart($("curve"), [], "step", "");
    } else {
      const a = r.attempts.find((a) => a.number === d.selected);
      $("run-state").append(
        " · Attempt " +
          a.number +
          " " +
          a.state +
          " · seed " +
          r.seed +
          " · " +
          (d.elapsed_seconds == null
            ? "duration pending"
            : d.elapsed_seconds.toFixed(2) + " s") +
          " · exit " +
          (a.exit_code ?? "—") +
          (a.child_pid ? " · PID " + a.child_pid : "") +
          (a.error ? " · " + a.error : "") +
          (d.progress?.message ? " · " + d.progress.message : ""),
      );
      const names = [
        ...new Set(d.metrics.flatMap((e) => Object.keys(e.metrics))),
      ];
      options(
        $("series"),
        names.map((k) => [k, k]),
      );
      renderCurve();
      renderLog();
      for (const o of d.outputs) {
        const node = element("div", undefined, "output");
        node.append(
          element("b", o.kind + " · " + o.name),
          element(
            "p",
            o.size +
              " bytes" +
              (!o.present
                ? " · MISSING"
                : o.size_matches
                  ? ""
                  : " · SIZE CHANGED"),
          ),
          element("code", d.folder + "/" + o.path),
          element("p", "SHA-256 " + o.sha256, "run-id"),
        );
        $("outputs").append(node);
      }
      if (!d.outputs.length)
        $("outputs").append(element("p", "No registered outputs.", "muted"));
    }
    if (scroll) $("detail").scrollIntoView({ block: "start" });
  } catch (e) {
    if (seq === detailSeq) {
      $("detail").hidden = true;
      showError(e);
    }
  }
}
async function loadResources() {
  const data = await api("resources");
  const total = telemetry ? data.cpu_total - telemetry.cpu_total : 0;
  const pct =
    total > 0
      ? (100 * (1 - (data.cpu_idle - telemetry.cpu_idle) / total)).toFixed(1) +
        "% busy"
      : "Utilization pending second sample";
  telemetry = data;
  $("cpu").textContent =
    pct + " · load averages " + data.load.map((x) => x.toFixed(2)).join(" / ");
  $("gpu").replaceChildren();
  if (data.gpu_error || !data.devices.length)
    $("gpu").append(
      element("p", data.gpu_error || "No devices reported.", "muted"),
    );
  for (const d of data.devices)
    $("gpu").append(
      element(
        "p",
        d.name +
          " · " +
          (d.utilization == null
            ? "unknown utilization"
            : d.utilization + "% utilized") +
          " · " +
          (d.total_mb - d.free_mb) +
          " / " +
          d.total_mb +
          " MiB",
      ),
      element("code", d.uuid),
    );
  const active = rows.filter((r) => r.state === "RUNNING");
  $("active").replaceChildren();
  for (const r of active) {
    const b = element(
      "button",
      r.name + " · " + r.id.slice(0, 12) + " · seed " + r.seed + " · " + [r.backend, r.profile].filter(Boolean).join(" / "),
    );
    b.onclick = async () => {
      selected = r.id;
      selectedAttempt = "";
      view("explorer");
      await loadDetail(true);
    };
    $("active").append(b);
  }
  if (!active.length)
    $("active").append(element("p", "No active attempts.", "muted"));
  const rentals = data.rentals;
  $("rental-panel").hidden = !rentals.length;
  if (rentals.length) $("rental-rows").replaceChildren(kvTable(
    ["Plan / instance", "State", "USD/hour", "Estimated USD", "Reported USD and window", "Confirmed bill (USD)", "Deadline", "Cleanup"],
    rentals.map(r => [r.plan_id + " / " + (r.instance_id ?? "pending"), r.state, r.hourly_usd,
      r.estimated_total_usd, usageLabel(r), r.confirmed_bill_usd ?? "Unknown", r.deadline ? timeLabel(r.deadline * 1000) : null,
      [r.warning, r.note].filter(Boolean).join(" ")]),
  ));
  const sandboxes = data.sandboxes;
  $("sandbox-panel").hidden = !sandboxes.length;
  if (sandboxes.length) $("sandbox-rows").replaceChildren(kvTable(
    ["Batch", "Sandbox ID", "State", "Estimated USD", "Reported USD and window", "Confirmed bill (USD)", "Retained Volume", "Cleanup"],
    sandboxes.map(s => [s.batch_id, s.sandbox_id, s.state, s.estimated_total_usd, usageLabel(s),
      s.confirmed_bill_usd ?? "Unknown", s.retained_volume_id, s.note]),
  ));
}
async function refresh(forceDetail = false) {
  if (busy) return;
  busy = true;
  try {
    const data = await api("overview");
    rows = data.runs;
    $("project").textContent = data.project;
    const counts = $("counts");
    counts.replaceChildren();
    for (const [label, n] of [
      ["All runs", rows.length],
      ["Queued", data.counts.QUEUED],
      ["Running", data.counts.RUNNING],
      ["Succeeded", data.counts.SUCCEEDED],
      ["Failed", data.counts.FAILED],
    ]) {
      const card = element("div", undefined, "count");
      card.append(element("span", label), element("b", n || 0));
      counts.append(card);
    }
    const runOpts = rows.map((r) => [
      r.id,
      r.name + " · seed " + r.seed + " · " + r.id.slice(0, 8),
    ]);
    for (const s of $("compare-form").querySelectorAll("select"))
      options(s, runOpts, true);
    const batches = [...new Set(rows.map((r) => r.batch_id))];
    options(
      $("stats-form").elements.batch,
      batches.map((id) => [
        id,
        rows.find((r) => r.batch_id === id).name + " · " + id.slice(0, 12),
      ]),
    );
    renderRows();
    if (current === "resources") await loadResources();
    if (current === "explorer" && selected &&
        (forceDetail || detail?.remote?.sync !== "VERIFIED" || detail?.run.id !== selected)) await loadDetail();
    $("time").textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (e) {
    showError(e);
  } finally {
    busy = false;
  }
}
function view(id) {
  current = id;
  showError(null);
  for (const section of document.querySelectorAll(".view"))
    section.hidden = section.id !== id;
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.view === id) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (id === "resources") loadResources().catch(showError);
  if (id === "explorer") renderCurve();
}
let analysisSeq = 0,
  pairSeq = 0,
  comparisonSeq = 0;
function resetAnalysis() {
  ++analysisSeq;
  ++pairSeq;
  summaryQuery = null;
  $("stats-result").replaceChildren();
  $("pair-form").hidden = $("pairs").hidden = true;
}
$("stats-form").oninput = resetAnalysis;
$("stats-form").onsubmit = async (event) => {
  event.preventDefault();
  resetAnalysis();
  showError(null);
  const query = Object.fromEntries(new FormData(event.target));
  try {
    const token = analysisSeq;
    const data = await api("stats", query);
    if (token !== analysisSeq) return;
    const container = $("stats-result");
    summaryQuery = query;
    container.replaceChildren(
      element(
        "p",
        data.planned +
          " planned · " +
          Object.entries(data.states)
            .map(([k, v]) => k + " " + v)
            .join(" · "),
      ),
    );
    const choices = [];
    for (const g of data.groups) {
      const p = pretty(g.parameters),
        card = element("article", undefined, "group"),
        label = JSON.stringify(g.parameters);
      choices.push([g.observations[0].run_id, label]);
      card.append(
        element("h3", p),
        element("p", pretty(g.statistics.results), "group-values"),
        element(
          "p",
          g.statistics.n +
            " observations used · " +
            g.statistics.n_missing +
            " missing",
          "muted",
        ),
      );
      if (Object.keys(g.statistics.unavailable).length)
        card.append(element("p", pretty(g.statistics.unavailable), "muted"));
      card.append(
        kvTable(
          ["Seed", "Observed step", "Value", "State", "Run ID"],
          g.observations.map((o) => [
            o.seed,
            o.step,
            o.value,
            o.state,
            o.run_id,
          ]),
        ),
      );
      const values = g.observations
        .filter((o) => o.value !== null)
        .map((o) => o.value)
        .sort((a, b) => a - b);
      const chart = element("canvas"),
        box = element("div", undefined, "panel");
      chart.setAttribute("role", "img");
      chart.setAttribute(
        "aria-label",
        "Empirical distribution of observations across seeds",
      );
      box.append(element("h3", "Empirical distribution"), chart);
      card.append(box);
      container.append(card);
      const points = [];
      values.forEach((value, i) =>
        points.push(
          [value, i / values.length],
          [value, (i + 1) / values.length],
        ),
      );
      drawChart(chart, [{ points }], query.metric, "cumulative fraction");
    }
    if (choices.length >= 2) {
      for (const key of ["left", "right"])
        options($("pair-form").elements[key], choices);
      $("pair-form").elements.right.selectedIndex = 1;
      $("pair-form").hidden = false;
    }
  } catch (e) {
    showError(e);
  }
};
$("pair-form").oninput = () => {
  ++pairSeq;
  $("pairs").hidden = true;
};
$("pair-form").onsubmit = async (event) => {
  const token = ++pairSeq;
  event.preventDefault();
  showError(null);
  $("pairs").hidden = true;
  if (!summaryQuery) return;
  const { batch, metric, step, confidence, missing } = summaryQuery;
  try {
    const response = await api("pairs", {
      batch,
      metric,
      step,
      confidence,
      missing,
      ...Object.fromEntries(new FormData(event.target)),
    });
    if (token !== pairSeq) return;
    $("pairs").hidden = false;
    $("pairs").textContent = pretty(response);
  } catch (e) {
    showError(e);
  }
};
$("compare-form").oninput = () => {
  ++comparisonSeq;
  $("differences").replaceChildren();
};
$("compare-form").onsubmit = async (event) => {
  const token = ++comparisonSeq;
  event.preventDefault();
  showError(null);
  const dest = $("differences");
  dest.replaceChildren();
  try {
    const q = Object.fromEntries(new FormData(event.target));
    if (q.left === q.right) throw Error("Choose two different runs.");
    const [d, a, b] = await Promise.all([
      api("compare", q),
      api("run", { run: q.left }),
      api("run", { run: q.right }),
    ]);
    if (token !== comparisonSeq) return;
    dest.append(
      kvTable(
        ["", "Left run", "Right run"],
        [
          ["ID", q.left, q.right],
          ["Experiment", a.run.name, b.run.name],
          ["Seed", d.left.seed, d.right.seed],
          ["State", d.left.state, d.right.state],
        ],
      ),
    );
    const metrics = [
      ...new Set([
        ...Object.keys(d.left.latest_observed),
        ...Object.keys(d.right.latest_observed),
      ]),
    ];
    dest.append(
      element("h3", "Observed endpoints"),
      kvTable(
        ["Metric", "Left · value @ step", "Right · value @ step"],
        metrics.map((k) => [
          k,
          ...[d.left, d.right].map((r) => {
            const p = r.latest_observed[k];
            return p ? p.value + " @ " + p.step : null;
          }),
        ]),
      ),
    );
    if (metrics.length) {
      const panel = element("div", undefined, "panel"),
        pick = element("select"),
        chart = element("canvas");
      pick.setAttribute("aria-label", "Comparison metric");
      chart.setAttribute("role", "img");
      chart.setAttribute("aria-label", "Two trajectories by recorded step");
      options(
        pick,
        metrics.map((k) => [k, k]),
      );
      panel.append(
        element("h3", "Convergence comparison"),
        pick,
        chart,
        element(
          "p",
          "Green: left · amber: right · most recent 1500 metric events per attempt · linear axes",
          "muted",
        ),
      );
      dest.append(panel);
      const redraw = () =>
        drawChart(
          chart,
          [a, b].map((r) => ({
            points: (r.metrics || [])
              .filter((e) => Object.hasOwn(e.metrics, pick.value))
              .map((e) => [e.step, e.metrics[pick.value]]),
          })),
          "step",
          pick.value,
        );
      pick.onchange = redraw;
      redraw();
    }
    for (const [title, changes] of [
      ["Configuration differences", d.configuration_diff],
      ["Environment differences", d.environment_diff],
    ]) {
      const section = element("details");
      section.open = title.startsWith("Configuration");
      section.append(element("summary", title));
      if (changes == null)
        section.append(element("p", "Environment evidence unavailable."));
      else if (!Object.keys(changes).length)
        section.append(element("p", "No differences in recorded fields."));
      else
        section.append(
          kvTable(
            ["Field", "Left", "Right"],
            Object.entries(changes).map(([key, v]) => [
              key,
              pretty(v.left),
              pretty(v.right),
            ]),
          ),
        );
      dest.append(section);
    }
  } catch (e) {
    showError(e);
  }
};
for (const state of states) $("state").add(new Option(state, state));
for (const id of ["search", "state", "sort"])
  $(id).oninput = () => {
    visibleLimit = 50;
    renderRows();
  };
$("more").onclick = () => {
  visibleLimit += 50;
  renderRows();
};
$("refresh").onclick = () => {
  showError(null);
  refresh(true);
};
$("series").onchange = renderCurve;
$("log-kind").onchange = renderLog;
$("attempt").onchange = () => {
  showError(null);
  selectedAttempt = $("attempt").value;
  loadDetail();
};
for (const button of document.querySelectorAll("nav button"))
  button.onclick = () => view(button.dataset.view);
window.addEventListener("resize", renderCurve);
refresh();
setInterval(() => {
  if ($("live").checked && document.visibilityState === "visible") refresh();
}, 4000);
