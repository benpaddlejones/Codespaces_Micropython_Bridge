/**
 * Tests for the bridge's port manager. The kill tests spawn real child
 * listeners so the lsof / ps / kill path is exercised end-to-end.
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { after, before, test } from "node:test";

const require = createRequire(import.meta.url);
const portManager = require("../src/resilience/portManager.js");

const LISTENER_SRC = `
const srv = require("net").createServer((s) => s.on("error", () => {}));
srv.listen(0, "127.0.0.1", () => console.log("PORT=" + srv.address().port));
setInterval(() => {}, 1000);
`;

let tmpDir;
const children = [];

before(() => {
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "portmgr-"));
});

after(() => {
  for (const child of children) {
    if (child.exitCode === null) child.kill("SIGKILL");
  }
  fs.rmSync(tmpDir, { recursive: true, force: true });
});

/**
 * Spawn `node <tmpDir>/<fileName>` running a TCP listener.
 * @returns {Promise<{child: import('child_process').ChildProcess, port: number}>}
 */
function spawnListener(fileName) {
  const file = path.join(tmpDir, fileName);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, LISTENER_SRC);
  const child = spawn(process.execPath, [file], { stdio: ["ignore", "pipe", "inherit"] });
  children.push(child);
  return new Promise((resolve, reject) => {
    let buf = "";
    child.stdout.on("data", (d) => {
      buf += d;
      const m = buf.match(/PORT=(\d+)/);
      if (m) resolve({ child, port: Number(m[1]) });
    });
    child.once("exit", (code) => reject(new Error(`listener exited ${code}`)));
  });
}

/** Resolve when `child` exits, or reject after `ms`. */
function waitForExit(child, ms = 3000) {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error("child did not exit")), ms);
    child.once("exit", () => {
      clearTimeout(t);
      resolve();
    });
  });
}

/** Get a currently-free TCP port. */
function freePort() {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

test("isBridgeCommand recognises only a server.js entry point", () => {
  for (const cmd of [
    "node /ext/bridge/server.js",
    "/usr/bin/node server.js",
    "node --expose-gc server.js",
    "node C:\\ext\\bridge\\server.js",
  ]) {
    assert.equal(portManager.isBridgeCommand(cmd), true, cmd);
  }
  for (const cmd of [
    "node /app/my-server.js",
    "node /app/server.jsx",
    "python3 -m http.server 3000",
    "/usr/lib/code-server --port 3000",
    "",
    undefined,
  ]) {
    assert.equal(portManager.isBridgeCommand(cmd), false, String(cmd));
  }
});

test("findProcessOnPort returns the listener, not connected clients", async () => {
  const { child, port } = await spawnListener("foreign/app.js");
  // This test process becomes a *client* of the port. The old
  // `lsof -i :PORT` listed clients too, which made them kill targets.
  const sock = net.connect(port, "127.0.0.1");
  await new Promise((r) => sock.once("connect", r));
  try {
    const pids = await portManager.findProcessOnPort(port);
    assert.deepEqual(pids, [child.pid]);
    assert.ok(!pids.includes(process.pid), "client PID must not be listed");
  } finally {
    sock.destroy();
  }
});

test("findProcessOnPort rejects non-numeric ports", async () => {
  assert.deepEqual(await portManager.findProcessOnPort("3000; echo hi"), []);
});

test("killProcessOnPort leaves an unrelated listener alive", async () => {
  const { child, port } = await spawnListener("foreign/other-app.js");
  const freed = await portManager.killProcessOnPort(port);
  assert.equal(freed, false, "should report the port is still held");
  assert.equal(child.exitCode, null, "foreign process must not be killed");
  assert.equal(child.signalCode, null, "foreign process must not be signalled");
});

test("killProcessOnPort stops a stale bridge server.js", async () => {
  const { child, port } = await spawnListener("bridge/server.js");
  const freed = await portManager.killProcessOnPort(port);
  assert.equal(freed, true);
  await waitForExit(child);
  assert.equal(await portManager.isPortAvailable(port), true);
});

test("getAvailablePort treats a string port as a number", async () => {
  const port = await freePort();
  const result = await portManager.getAvailablePort(String(port), 0);
  assert.equal(result, port);
  assert.equal(typeof result, "number");
});

test("config.server.port is numeric when PORT comes from the env", () => {
  const configPath = require.resolve("../config/index.js");
  const saved = process.env.PORT;
  try {
    process.env.PORT = "4123";
    delete require.cache[configPath];
    assert.equal(require(configPath).server.port, 4123);

    delete process.env.PORT;
    delete require.cache[configPath];
    assert.equal(require(configPath).server.port, 3000);
  } finally {
    if (saved === undefined) delete process.env.PORT;
    else process.env.PORT = saved;
    delete require.cache[configPath];
  }
});
