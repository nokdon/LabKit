// Optional Linux browser check: LABKIT_PYTHON=.venv/bin/python node tests/browser/dashboard_smoke.mjs
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";

const dir = await mkdtemp(join(tmpdir(), "labkit-browser-"));
const python = process.env.LABKIT_PYTHON || "python";
const env = { ...process.env, PYTHONPATH: resolve("src") };
const project = join(dir, "project");
const children = [];
try {
  await mkdir(project);
  await writeFile(
    join(project, "demo.yaml"),
    "name: 'model <test>'\nentrypoint: main.py\nmetrics: [loss]\nsweep: {n: [1, 2]}\nseeds: [3, 5]\n",
  );
  await writeFile(
    join(project, "main.py"),
    "from labkit import Experiment\nwith Experiment.from_environment() as e:\n for step in range(3):\n" +
      "  e.log(step=step,metrics={'loss':e.config['n']+e.seed+step})\n e.save_artifact('final.txt','value')\n",
  );
  execFileSync(
    python,
    ["-m", "labkit", "--project", project, "run", "demo.yaml"],
    { env, stdio: "pipe" },
  );
  const listener = spawn(
    python,
    ["-m", "labkit", "--project", project, "dashboard", "--port", "0"],
    { env, stdio: ["ignore", "ignore", "pipe"] },
  );
  children.push(listener);
  const [welcome] = await Promise.race([
    once(listener.stderr, "data"),
    once(listener, "exit").then(() => {
      throw Error("dashboard stopped");
    }),
  ]);
  const address = String(welcome).match(/http:\/\/127\.0\.0\.1:\d+\//)?.[0];
  assert.ok(address, welcome.toString());

  const chrome = spawn(
    process.env.CHROME || "google-chrome",
    [
      "--headless=new",
      "--remote-debugging-pipe",
      "--user-data-dir=" + join(dir, "browser"),
      "--disable-background-networking",
      "--no-first-run",
      "--disable-component-update",
      "--disable-sync",
      "--disable-extensions",
      "--disable-gpu",
      "--no-proxy-server",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost",
      "about:blank",
    ],
    { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] },
  );
  children.push(chrome);
  let stderr = "";
  chrome.stderr.on("data", (b) => {
    stderr = (stderr + b).slice(-2000);
  });
  const pending = new Map();
  let seq = 0,
    buffer = "";
  const ended = new Promise((_, reject) =>
    chrome.on("exit", () => reject(Error("Chrome exited: " + stderr))),
  );
  ended.catch(() => {});
  chrome.stdio[4].setEncoding("utf8");
  chrome.stdio[4].on("data", (chunk) => {
    buffer += chunk;
    for (let n = buffer.indexOf("\0"); n >= 0; n = buffer.indexOf("\0")) {
      const r = JSON.parse(buffer.slice(0, n));
      buffer = buffer.slice(n + 1);
      const cb = pending.get(r.id);
      if (cb) {
        pending.delete(r.id);
        cb(r);
      }
    }
  });
  async function send(method, params = {}, sessionId = undefined) {
    const id = ++seq,
      p = new Promise((resolve) => pending.set(id, resolve));
    chrome.stdio[3].write(
      JSON.stringify({ id, method, params, sessionId }) + "\0",
    );
    const r = await Promise.race([p, ended]);
    if (r.error) throw Error(JSON.stringify(r.error));
    return r.result;
  }
  const { targetId } = await send("Target.createTarget", { url: address });
  const { sessionId } = await send("Target.attachToTarget", {
    targetId,
    flatten: true,
  });
  async function evaluate(expression) {
    const r = await send(
      "Runtime.evaluate",
      { expression, returnByValue: true, awaitPromise: true },
      sessionId,
    );
    if (r.exceptionDetails)
      throw Error(
        r.exceptionDetails.exception?.description || r.exceptionDetails.text,
      );
    return r.result.value;
  }
  async function until(expression) {
    for (let i = 0; i < 120; i++) {
      if (await evaluate(expression)) return;
      await delay(60);
    }
    throw Error(
      "Timed out: " +
        expression +
        " :: " +
        (await evaluate("document.body.innerText")),
    );
  }
  await until("document.querySelectorAll('.row-button').length===4");
  assert.equal(
    await evaluate("document.querySelector('.row-button').textContent"),
    "model <test>",
  );
  assert.equal(
    await evaluate("document.querySelector('.row-button test')===null"),
    true,
  );
  await evaluate(
    "document.getElementById('live').checked=false;document.querySelector('.row-button').click()",
  );
  await until(
    "document.getElementById('outputs').textContent.includes('final.txt')",
  );
  assert.equal(
    await evaluate("document.getElementById('series').value"),
    "loss",
  );
  await evaluate(
    "document.querySelector('[data-view=analysis]').click();const f=document.getElementById('stats-form');f.elements.metric.value='loss';f.elements.step.value='2';f.elements.method.value='mean';f.requestSubmit()",
  );
  await until("document.querySelectorAll('#stats-result .group').length===2");
  await evaluate(
    "const p=document.getElementById('pair-form');p.elements.method.value='mean_difference';p.requestSubmit()",
  );
  await until(
    "document.getElementById('pairs').textContent.includes('mean_difference')",
  );
  await evaluate(
    "document.querySelector('[data-view=compare]').click();const c=document.getElementById('compare-form');c.elements.left.selectedIndex=1;c.elements.right.selectedIndex=2;c.requestSubmit()",
  );
  await until(
    "document.getElementById('differences').textContent.includes('Observed endpoints')",
  );
  await evaluate("document.querySelector('[data-view=resources]').click()");
  await until(
    "document.getElementById('cpu').textContent.includes('load averages')",
  );
  assert.equal(await evaluate("document.getElementById('error').hidden"), true);
  // Only provider telemetry uses offline fixtures. All research records come from the project.
  await evaluate(`(async () => {
    const original = window.fetch;
    try {
      window.fetch = async (...args) => {
        const response = await original(...args);
        if (!new URL(args[0], location.href).pathname.endsWith("/resources")) return response;
        const body = await response.json();
        const report = {amount_usd: "0.49", since: "2026-01-01", until: "2026-02-01", scope: "instance contract"};
        body.rentals = [{plan_id: "fixture", instance_id: 24, state: "STOPPED", reported_usage: report}];
        body.sandboxes = [{batch_id: "fixture", sandbox_id: "sb-Test", state: "TERMINATED",
          reported_usage: {...report, amount_usd: null, scope: "matching tags"}}];
        return new Response(JSON.stringify(body), {headers: {"Content-Type": "application/json"}});
      };
      await loadResources();
    } finally { window.fetch = original; }
  })()`);
  assert.ok(await evaluate("document.getElementById('rental-rows').textContent.includes('0.49 · 2026-01-01 to 2026-02-01 · instance contract')"));
  assert.ok(await evaluate("document.getElementById('sandbox-rows').textContent.includes('Unknown · 2026-01-01 to 2026-02-01 · matching tags')"));
  await writeFile(
    join(project, "precision.yaml"),
    "name: precision\nentrypoint: precision.py\nmetrics: [observed]\nseeds: [0, 1, 2]\n",
  );
  await writeFile(
    join(project, "precision.py"),
    `from labkit import Experiment
with Experiment.from_environment() as exp:
    limit = 2**53 - 1
    step = (limit, limit + 2, 1)[exp.seed]
    value = (limit, 2, limit + 2)[exp.seed]
    exp.log(step=step - 1, metrics={"observed": value - 1})
    exp.log(step=step, metrics={"observed": value})
`,
  );
  execFileSync(
    python,
    ["-m", "labkit", "--project", project, "run", "precision.yaml"],
    { env, stdio: "pipe" },
  );
  const runs = await evaluate(`(async () => {
    const data = await (await fetch("/api/overview")).json();
    return data.runs.filter(r => r.name === "precision").sort((a,b) => a.seed-b.seed);
  })()`);
  assert.deepEqual(runs.map(r => r.state), Array(3).fill("SUCCEEDED"));
  const endpoints = await evaluate(`Promise.all(${JSON.stringify(runs.map(r => r.id))}.map(async id => {
    const resp = await fetch("/api/run?run=" + id);
    const data = await resp.json();
    return [resp.status, resp.ok ? data.metrics.at(-1) : data.error];
  }))`);
  assert.deepEqual(endpoints[0], [200, {
    step: Number.MAX_SAFE_INTEGER,
    metrics: { observed: Number.MAX_SAFE_INTEGER },
  }]);
  for (const [status, message] of endpoints.slice(1)) {
    assert.equal(status, 400);
    assert.match(message, /exact integer range/);
  }
  await evaluate("document.querySelector('[data-view=explorer]').click(); document.getElementById('refresh').click()");
  await until("document.querySelectorAll('.row-button').length === 7");
  function chooseRun(id) {
    return evaluate(`document.querySelector('.row-button[title="${id}"]').click()`);
  }
  const validDetail = `!document.getElementById('detail').hidden && document.getElementById('run-evidence').textContent.includes("${runs[0].id}")`;
  await chooseRun(runs[0].id);
  await until(validDetail);
  for (const rejected of runs.slice(1)) {
    await chooseRun(rejected.id);
    await until("document.getElementById('detail').hidden && document.getElementById('error').textContent.includes('exact integer range')");
    await chooseRun(runs[0].id);
    await until(validDetail);
    assert.equal(await evaluate("document.getElementById('error').hidden"), true,
      "Selecting a valid run left the previous run's precision error visible");
  }
  await writeFile(join(project, "labkit.profiles.json"), JSON.stringify({
    campus: {host: "offline.example.invalid", root: "/study", python: "/python"}
  }));
  const staged = JSON.parse(execFileSync(python, [
    "-m", "labkit", "--project", project, "run", "demo.yaml", "--backend", "ssh",
    "--profile", "campus", "--enqueue"
  ], { env, encoding: "utf8" }));
  await evaluate("document.getElementById('refresh').click()");
  await until("document.querySelectorAll('.row-button').length === 11");
  await chooseRun(staged.run_ids[0]);
  await until("!document.getElementById('remote-info').hidden && document.getElementById('remote-observation').textContent.includes('UNCONTACTED')");
  assert.ok(await evaluate("document.getElementById('run-state').textContent.includes('PREPARED')"));
  assert.ok(await evaluate("document.getElementById('remote-info').textContent.includes('campus')"));
  assert.ok(await evaluate("document.getElementById('metric-panel').hidden"));
  console.log(
    "Browser verified run explorer, literal text, trajectory, artifact, seed summary, paired comparison, run comparison, resource monitor, scoped provider charge fixtures, integer precision guards and an offline staged SSH run.",
  );
} finally {
  for (const proc of children.reverse()) {
    if (proc.exitCode === null && proc.signalCode === null) {
      const done = once(proc, "exit");
      proc.kill();
      await done;
    }
  }
  await rm(dir, {
    recursive: true,
    force: true,
    maxRetries: 5,
    retryDelay: 100,
  });
}
