/**
 * Integration tests for the Web Serial connection (connection.js) and the
 * control buttons (picoControl.js), through the real read loop and writer,
 * against a fake Web Serial port with real Web Streams.
 *
 * Browser-only modules (terminal, socket, DOM panels) are replaced by
 * recording stubs via a module hook; see helpers/stubLoader.mjs.
 */

import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, beforeEach, test } from "node:test";

import { FakePort, installFakeSerial, installNoSerial } from "./helpers/fakeSerial.mjs";
import { record, resetRecord, termText } from "./helpers/stubs/record.mjs";

register(new URL("./helpers/stubLoader.mjs", import.meta.url));

const connection = await import("../public/js/serial/connection.js");
const rawRepl = await import("../public/js/serial/rawRepl.js");
const picoControl = await import("../public/js/tools/picoControl.js");
const store = await import("../public/js/state/store.js");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Wait until `fn()` is truthy, or fail after `ms`. */
async function until(fn, ms = 3000, what = "condition") {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (fn()) return;
    await sleep(10);
  }
  assert.fail(`timed out waiting for ${what}`);
}

let env;

beforeEach(() => {
  resetRecord();
  env = installFakeSerial();
  globalThis.confirm = () => true;
});

afterEach(async () => {
  await rawRepl.whenRawIdle();
  if (store.getPort()) await connection.disconnect();
  store.setSilentMode(false);
  store.clearDeviceInfo();
});

/** Connect to a new fake port; returns it. */
async function connectTo(portOpts = {}, connectOpts = {}) {
  const port = new FakePort(portOpts);
  env.pick = () => port;
  await connection.connect(115200, connectOpts);
  return port;
}

// --- Connecting -------------------------------------------------------------

test("connect lists only known boards by default", async () => {
  await connectTo();
  const filters = env.requests[0].filters;
  assert.ok(Array.isArray(filters) && filters.length >= 5);
  assert.ok(filters.some((f) => f.usbVendorId === 0x2e8a), "Raspberry Pi");
  assert.ok(filters.some((f) => f.usbVendorId === 0x303a), "Espressif");
});

test("'All ports' requests every port", async () => {
  await connectTo({}, { everyPort: true });
  assert.deepEqual(env.requests[0], {});
});

test("cancelling the picker is not an error and hints at 'All ports'", async () => {
  env.pick = null;
  await connection.connect(115200);
  assert.deepEqual(record.status.at(-1), ["Disconnected", "disconnected"]);
  assert.match(termText(), /cancelled/);
  assert.match(termText(), /All ports/);
  assert.equal(store.getPort(), null);

  resetRecord();
  await connection.connect(115200, { everyPort: true });
  assert.doesNotMatch(termText(), /All ports/, "no hint when already showing all");
});

test("no Web Serial: message in the terminal (iPad-specific on iPad), no alert", async () => {
  globalThis.alert = () => assert.fail("alert() must not be used");
  installNoSerial("Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)");
  await connection.connect(115200);
  assert.match(termText(), /iPad/);
  assert.equal(record.status.at(-1)[1], "error");

  resetRecord();
  installNoSerial("Mozilla/5.0 (X11; Linux) Firefox/130");
  await connection.connect(115200);
  assert.match(termText(), /Chrome, Edge/);
  delete globalThis.alert;
});

test("opening: baud rate, DTR on / RTS off, UI connected, board interrupted, detection started", async () => {
  const port = await connectTo();
  assert.deepEqual(port.opens, [{ baudRate: 115200 }]);
  assert.deepEqual(port.signals, [{ dataTerminalReady: true, requestToSend: false }]);
  assert.deepEqual(record.status.at(-1), ["Connected", "connected"]);
  assert.equal(record.toolButtons.at(-1), true);
  assert.equal(record.detectionStarts, 1);
  assert.deepEqual(record.usbInfo.at(-1), { usbVendorId: 0x2e8a, usbProductId: 0x0005 });
  assert.ok(port.board.sent().startsWith("\x03\x03\x02"), "Ctrl-C, Ctrl-C, Ctrl-B");
  assert.ok(record.socketEmits.some(([e, d]) => e === "connected" && d.baud === 115200));
  assert.equal(store.isConnected(), true);
});

test("a port without signal support still connects", async () => {
  await connectTo({ signalsThrow: true });
  assert.equal(store.isConnected(), true);
});

test("a port that fails to open leaves nothing half-open, and the next try works", async () => {
  const port = await connectTo({ failOpens: 1 });
  assert.equal(store.getPort(), null);
  assert.equal(record.status.at(-1)[1] !== "connected", true);
  await connection.connect(115200);
  assert.equal(store.getPort(), port);
  assert.equal(port.isOpen, true);
});

// --- Reading ------------------------------------------------------------------

test("board text reaches the terminal, detection, socket and capture", async () => {
  const port = await connectTo();
  store.startCapture();
  port.push(new TextEncoder().encode("hello from pico\r\n"));
  await until(() => termText().includes("hello from pico"), 1000, "terminal text");
  assert.ok(record.detectionFed.join("").includes("hello from pico"));
  assert.ok(record.socketEmits.some(([e, d]) => e === "serial-data" && d.includes("hello")));
  assert.match(store.stopCaptureAndGet(), /hello from pico/);
});

test("silent mode hides text from the terminal but still captures it", async () => {
  const port = await connectTo();
  await sleep(20);
  store.setSilentMode(true);
  store.startCapture();
  const before = termText().length;
  port.push(new TextEncoder().encode("secret chatter"));
  await until(() => store.peekCapture().includes("secret chatter"), 1000, "capture");
  assert.ok(!termText().slice(before).includes("secret chatter"));
  store.stopCaptureAndGet();
});

test("a multi-byte character split across two reads is decoded correctly", async () => {
  const port = await connectTo();
  // Let the board's reply to the connect-time Ctrl-B arrive first.
  await until(() => termText().includes("MicroPython v1.24"), 1000, "banner");
  const bytes = new TextEncoder().encode("tick ✓ done");
  port.push(bytes.slice(0, 6)); // splits the 3-byte ✓
  await sleep(10);
  port.push(bytes.slice(6));
  await until(() => termText().includes("done"), 1000, "text");
  assert.ok(termText().includes("tick ✓ done"));
  assert.ok(!termText().includes("�"), "no replacement characters");
});

test("a recoverable read error (break) doesn't drop the connection", async () => {
  const port = await connectTo();
  port.recoverableError("BreakError");
  await sleep(30);
  port.push(new TextEncoder().encode("still here"));
  await until(() => termText().includes("still here"), 1000, "text after break");
  assert.equal(store.isConnected(), true);
  assert.doesNotMatch(termText(), /connection lost/i);
});

test("a port that errors on every read is reported lost, not spun on", async () => {
  const port = await connectTo();
  port.brokenForever();
  await until(() => store.getPort() === null, 3000, "give up on broken port");
  port.alwaysError = false;
  assert.match(termText(), /please reconnect/);
});

// --- Raw REPL through the real read loop ----------------------------------------

test("raw paste end-to-end through the read loop (binary window byte 0x80)", async () => {
  const port = await connectTo({ board: { window: 128 } });
  await sleep(50);
  const marker = rawRepl.newMarker("E2E");
  const code = `data = '${"x".repeat(2000)}'\nprint('${marker}')`;
  const r = await rawRepl.sendRawCommandUntilMarker(code, marker, 5000);
  assert.equal(r.found, true);
  assert.deepEqual(port.board.executed, [code]);
  assert.equal(port.board.pastedRuns, 1);
  assert.equal(port.board.maxWindowOverrun, 0);
  assert.equal(rawRepl.rawPasteSupported(), true);
  assert.equal(rawRepl.parseRawResult(r.output).stdout, `${marker}\r\n`);
  assert.equal(store.getByteTap(), null);
});

test("a new connection re-learns raw-paste support", async () => {
  await connectTo({ board: { rawPaste: false } });
  await rawRepl.sendRawCommand("1", 2000);
  assert.equal(rawRepl.rawPasteSupported(), false);
  await connection.disconnect();
  const port = await connectTo({ board: { rawPaste: true } });
  await rawRepl.sendRawCommand("2", 2000);
  assert.equal(port.board.pastedRuns, 1);
});

test("non-silent jobs show board output in the terminal (I2C scan style)", async () => {
  await connectTo({ board: { run: () => ({ stdout: "Found 0x3c\r\n" }) } });
  await rawRepl.sendRawCommand("scan()", 2000);
  await until(() => termText().includes("Found 0x3c"), 1000, "streamed output");
});

// --- Writing --------------------------------------------------------------------

test("fire-and-forget writes are serialised (no 'stream is locked' errors)", async () => {
  const port = await connectTo();
  port.writeDelayMs = 3;
  const writer = store.getWriter();
  const writes = "print(42)".split("").map((c) => writer.write(c));
  writes.push(writer.write("\r"));
  await Promise.all(writes);
  assert.equal(port.board.lines.at(-1), "print(42)");
});

test("the writer accepts bytes as well as strings", async () => {
  const port = await connectTo();
  await store.getWriter().write(new TextEncoder().encode("abc\r"));
  assert.equal(port.board.lines.at(-1), "abc");
});

test("sendData is held off while a raw-REPL job owns the line", async () => {
  const port = await connectTo({ board: { delayMs: 20 } });
  const job = rawRepl.sendRawCommand(`x='${"y".repeat(500)}'`, 3000);
  await sleep(5);
  await connection.sendData("typed\r");
  await job;
  assert.match(termText(), /Busy/);
  assert.ok(!port.board.lines.includes("typed"));
  await connection.sendData("typed\r");
  assert.equal(port.board.lines.at(-1), "typed");
});

// --- Disconnecting ----------------------------------------------------------------

test("disconnect closes the port, resets the UI, and the same port reconnects", async () => {
  const port = await connectTo();
  await connection.disconnect();
  assert.equal(port.isOpen, false);
  assert.equal(port.closes, 1, "port.close() succeeded (no locked streams)");
  assert.equal(store.getPort(), null);
  assert.equal(store.getWriter(), null);
  assert.deepEqual(record.status.at(-1), ["Disconnected", "disconnected"]);
  assert.equal(record.toolButtons.at(-1), false);
  assert.ok(record.syncCleared >= 1);
  assert.ok(record.socketEmits.some(([e]) => e === "disconnected"));
  assert.match(termText(), /Disconnected/);

  await connection.connect(115200);
  assert.equal(store.getPort(), port);
  assert.equal(port.opens.length, 2);
  port.push(new TextEncoder().encode("back again"));
  await until(() => termText().includes("back again"), 1000, "data after reconnect");
});

test("disconnect during a raw-REPL job releases everything", async () => {
  const port = await connectTo({ board: { delayMs: 15 } });
  const job = rawRepl
    .sendRawCommandUntilMarker(`x='${"w".repeat(2000)}'`, "M", 3000)
    .catch((e) => e);
  await sleep(30);
  await connection.disconnect();
  await job;
  assert.equal(rawRepl.isRawBusy(), false);
  assert.equal(store.getByteTap(), null);
  assert.equal(port.closes, 1);
});

test("two disconnects at once tear down only once", async () => {
  const port = await connectTo();
  await Promise.all([connection.disconnect(), connection.disconnect()]);
  assert.equal(port.closes, 1);
  assert.equal(store.getPort(), null);
});

test("unplugging the board is reported and cleaned up", async () => {
  const port = await connectTo();
  port.unplug();
  await until(() => store.getPort() === null, 2000, "cleanup after unplug");
  assert.match(termText(), /Device connection lost/);
  assert.equal(record.toolButtons.at(-1), false);
});

test("changing baud rate reopens the same port at the new rate", async () => {
  const port = await connectTo();
  await connection.changeBaudRate(9600);
  assert.deepEqual(port.opens.at(-1), { baudRate: 9600 });
  assert.equal(store.getPort(), port);
  assert.equal(store.isConnected(), true);
  assert.match(termText(), /Baud rate changed to 9600/);
  port.push(new TextEncoder().encode("at 9600"));
  await until(() => termText().includes("at 9600"), 1000, "data at new rate");
});

// --- Restarts -----------------------------------------------------------------------

/**
 * A board that leaves USB when told to reset, and comes back (as a new
 * port object with the same USB ids, as Chrome reports it) after `backMs`.
 */
function rebootingPort({ backMs = 300, returnAs = {} } = {}) {
  const holder = {};
  holder.port = new FakePort({
    board: {
      onLine: (line) => {
        if (!/machine\.(reset|bootloader)\(\)/.test(line)) return;
        setTimeout(() => holder.port.unplug(), 5);
        if (backMs !== null) {
          setTimeout(() => {
            holder.reborn = new FakePort(returnAs);
            env.ports.push(holder.reborn);
          }, backMs);
        }
      },
    },
  });
  return holder;
}

test("Hard Reset reconnects automatically when the board comes back", async () => {
  const h = rebootingPort({ backMs: 300 });
  env.pick = () => h.port;
  await connection.connect(115200);
  await picoControl.hardReset();
  assert.deepEqual(h.port.board.lines.at(-1), "import machine; machine.reset()");
  assert.ok(h.reborn, "board came back");
  assert.equal(store.getPort(), h.reborn, "reopened the board that came back");
  assert.equal(h.reborn.isOpen, true);
  assert.match(termText(), /Reconnected/);
  assert.doesNotMatch(termText(), /connection lost/i, "no false alarm");
});

test("Hard Reset says so when the board doesn't come back", async () => {
  const h = rebootingPort({ backMs: null });
  env.pick = () => h.port;
  await connection.connect(115200);
  // Shorten the wait for the test: reconnect is tested directly.
  const { port, baudRate } = connection.beginRestart();
  await rawRepl.sendHardReset();
  await sleep(300);
  await connection.finishRestart();
  const ok = await connection.reconnectAfterRestart(port, baudRate, 1200);
  assert.equal(ok, false);
  assert.equal(store.getPort(), null);
  assert.doesNotMatch(termText(), /connection lost/i);
});

test("reconnect prefers the same USB ids over another known board", async () => {
  const previous = new FakePort({ productId: 0x0005 });
  const otherPico = new FakePort({ productId: 0x000a });
  const sameIds = new FakePort({ productId: 0x0005 });
  const stranger = new FakePort({ vendorId: 0x1234 });
  env.ports.push(stranger, otherPico, sameIds);
  const ok = await connection.reconnectAfterRestart(previous, 115200, 2000);
  assert.equal(ok, true);
  assert.equal(store.getPort(), sameIds);
  assert.equal(stranger.opens.length, 0, "unknown devices are never opened");
});

test("reconnect keeps trying while the board is still enumerating", async () => {
  const previous = new FakePort();
  const slow = new FakePort({ failOpens: 2 });
  env.ports.push(slow);
  const ok = await connection.reconnectAfterRestart(previous, 115200, 4000);
  assert.equal(ok, true);
  assert.equal(store.getPort(), slow);
  assert.equal(slow.opens.length, 3);
});

test("Bootloader on MicroPython types machine.bootloader() and disconnects quietly", async () => {
  const h = rebootingPort({ backMs: null });
  env.pick = () => h.port;
  await connection.connect(115200);
  store.setDeviceInfo({ variant: "micropython", board: "pico" });
  await picoControl.enterBootloader();
  assert.equal(h.port.board.lines.at(-1), "import machine; machine.bootloader()");
  await until(() => store.getPort() === null, 2000, "disconnected");
  assert.doesNotMatch(termText(), /connection lost/i);
  assert.match(termText(), /USB drive/);
});

test("Bootloader without MicroPython uses the 1200 baud touch", async () => {
  const port = await connectTo();
  store.setDeviceInfo(null); // e.g. a C/C++ program: nothing detected
  await picoControl.enterBootloader();
  assert.deepEqual(port.opens.at(-1), { baudRate: 1200 });
  assert.equal(port.isOpen, false, "closed again after the touch");
  assert.equal(store.getPort(), null);
  assert.match(termText(), /1200 baud/);
  assert.equal(port.board.lines.length, 0, "no MicroPython typed at it");
});

test("Bootloader cancelled in the confirm dialog does nothing", async () => {
  const port = await connectTo();
  globalThis.confirm = () => false;
  await picoControl.enterBootloader();
  assert.equal(store.getPort(), port);
  assert.match(termText(), /cancelled/);
});

test("Stop and Soft Reset work while a program runs", async () => {
  const port = await connectTo();
  await picoControl.stopCode();
  assert.match(termText(), /Stop signal sent/);
  await picoControl.softReset();
  await until(() => port.board.softResets === 1, 1000, "soft reset");
});

test("control buttons ask to connect first when disconnected", async () => {
  await picoControl.stopCode();
  await picoControl.softReset();
  await picoControl.hardReset();
  await picoControl.enterBootloader();
  assert.equal(termText().match(/Please connect to Pico first/g)?.length, 4);
});
