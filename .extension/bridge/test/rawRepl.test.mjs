/**
 * Raw-REPL protocol tests against a fake MicroPython board.
 *
 * The board's replies go where the real read loop sends them: to the
 * byte tap while one is set, otherwise as decoded text through the store.
 */

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import {
  RawReplNotStoppingError,
  computeWaitMs,
  ensureDirectory,
  enterBootloader,
  isRawBusy,
  newMarker,
  parseRawResult,
  rawPasteSupported,
  resetRawReplState,
  sendHardReset,
  sendInterrupt,
  sendLine,
  sendRawCommand,
  sendRawCommandAndCapture,
  sendRawCommandUntilMarker,
  sendSoftReset,
  whenRawIdle,
} from "../public/js/serial/rawRepl.js";
import * as store from "../public/js/state/store.js";
import { createFakeBoard } from "./helpers/fakeBoard.mjs";

const PASTE_REQUEST = "\x05A\x01";

/** A fake board wired straight into the store, as the read loop would. */
function attachBoard(opts = {}) {
  const decoder = new TextDecoder();
  const board = createFakeBoard({
    ...opts,
    deliver: (bytes) => {
      const tap = store.getByteTap();
      if (tap) tap(bytes);
      else store.pushSerialText(decoder.decode(bytes, { stream: true }));
    },
  });
  store.setSerialWriter({
    async write(data) {
      if (board.unplugged) throw new Error("The board was disconnected.");
      board.receive(data);
    },
    close: async () => {},
  });
  return board;
}

const count = (haystack, needle) => haystack.split(needle).length - 1;

afterEach(async () => {
  await whenRawIdle();
  store.setSerialWriter(null);
  store.setByteTap(null);
  if (store.isCapturing()) store.stopCaptureAndGet();
  store.setSilentMode(false);
  resetRawReplState();
});

// --- Raw paste ----------------------------------------------------------------

test("raw paste: code is paced by the board's window and the job returns at the marker", async () => {
  const board = attachBoard({ window: 128 });
  const marker = newMarker("T");
  const code = `x = '${"a".repeat(1000)}'\nprint('${marker}')`;
  const r = await sendRawCommandUntilMarker(code, marker, 3000);
  assert.equal(r.found, true);
  assert.deepEqual(board.executed, [code]);
  assert.equal(board.pastedRuns, 1);
  assert.equal(board.maxWindowOverrun, 0, "never sent past the window");
  assert.equal(rawPasteSupported(), true);
  assert.equal(parseRawResult(r.output).stdout, `${marker}\r\n`);
  assert.equal(board.mode, "friendly", "left raw REPL afterwards");
});

test("raw paste: a 1-byte window still delivers the code intact", async () => {
  const board = attachBoard({ window: 1 });
  await sendRawCommand("print('tiny')", 3000);
  assert.deepEqual(board.executed, ["print('tiny')"]);
  assert.equal(board.maxWindowOverrun, 0);
});

test("raw paste: code exactly one window long", async () => {
  const board = attachBoard({ window: 64 });
  const code = "#".repeat(64);
  await sendRawCommand(code, 3000);
  assert.deepEqual(board.executed, [code]);
});

test("raw paste: empty code (used as a wait) runs and returns", async () => {
  const board = attachBoard();
  const r = await sendRawCommandUntilMarker("", "never-printed", 1000);
  assert.equal(r.found, true, "frame end counts as done");
  assert.deepEqual(board.executed, [""]);
});

test("raw paste: a late banner from a retried entry doesn't break negotiation", async () => {
  const board = attachBoard({ ignoreCtrlA: 1, lateBanner: true });
  const marker = newMarker("L");
  const code = `print('${marker}')`;
  const r = await sendRawCommandUntilMarker(code, marker, 3000);
  assert.equal(r.found, true);
  assert.deepEqual(board.executed, [code]);
  assert.equal(board.pastedRuns, 1);
});

test("raw paste: board aborting mid-transfer (Ctrl-C) ends the job cleanly", async () => {
  const board = attachBoard({ window: 32, abortPasteAfter: 40 });
  const out = await sendRawCommandAndCapture(`x='${"z".repeat(500)}'`, 3000);
  const parsed = parseRawResult(out);
  assert.match(parsed.stderr, /KeyboardInterrupt/);
  assert.equal(board.mode, "friendly");
  // The connection is still usable afterwards.
  const board2 = attachBoard();
  await sendRawCommand("print('after')", 2000);
  assert.deepEqual(board2.executed, ["print('after')"]);
  assert.equal(board.executed.length, 0, "aborted code never ran");
});

test("raw paste: board that never answers the request -> found=false, then plain mode", async () => {
  const board = attachBoard({ rawPaste: "silent" });
  const marker = newMarker("S");
  const r = await sendRawCommandUntilMarker(`print('${marker}')`, marker, 3000);
  assert.equal(r.found, false, "callers' verify/retry path runs");
  assert.equal(rawPasteSupported(), false);
  assert.equal(store.getByteTap(), null, "byte tap removed");
  assert.equal(isRawBusy(), false);
  // Next job goes the plain way and works.
  const board2 = attachBoard({ rawPaste: "silent" });
  const r2 = await sendRawCommandUntilMarker(`print('${marker}')`, marker, 3000);
  assert.equal(r2.found, true);
  assert.equal(board2.plainRuns, 1);
  assert.equal(count(board2.sent(), PASTE_REQUEST), 0, "no second paste request");
  assert.ok(board.received.length > 0);
});

// --- Plain raw REPL fallback ----------------------------------------------------

test("pre-1.14 firmware: falls back to plain raw REPL and remembers it", async () => {
  const board = attachBoard({ rawPaste: false });
  const marker = newMarker("T");
  const code = `print('${marker}')`;
  const r = await sendRawCommandUntilMarker(code, marker, 3000);
  assert.equal(r.found, true);
  assert.deepEqual(board.executed, [code]);
  assert.equal(rawPasteSupported(), false);
  assert.equal(parseRawResult(r.output).stdout, `${marker}\r\n`);
  await sendRawCommand("print('second')", 3000);
  assert.equal(count(board.sent(), PASTE_REQUEST), 1, "asked only once");
  assert.equal(board.plainRuns, 2);
});

test("'R\\x00' (raw paste understood but unavailable) falls back to plain", async () => {
  const board = attachBoard({ rawPaste: "unavailable" });
  await sendRawCommand("print('x')", 3000);
  assert.deepEqual(board.executed, ["print('x')"]);
  assert.equal(board.plainRuns, 1);
  assert.equal(rawPasteSupported(), false);
});

test("plain mode sends long code intact across chunks", async () => {
  const board = attachBoard({ rawPaste: false });
  const code = Array.from({ length: 60 }, (_, i) => `v${i} = ${i} * 2`).join("\n");
  assert.ok(code.length > 600);
  await sendRawCommand(code, 3000);
  assert.deepEqual(board.executed, [code]);
});

test("resetRawReplState makes the next connection ask about raw paste again", async () => {
  attachBoard({ rawPaste: false });
  await sendRawCommand("1", 2000);
  assert.equal(rawPasteSupported(), false);
  resetRawReplState();
  assert.equal(rawPasteSupported(), null);
  const board = attachBoard({ rawPaste: true });
  await sendRawCommand("2", 2000);
  assert.equal(rawPasteSupported(), true);
  assert.equal(board.pastedRuns, 1);
});

// --- Output parsing is the same either way ---------------------------------------

for (const rawPaste of [true, false]) {
  test(`captured output parses the same (rawPaste=${rawPaste})`, async () => {
    attachBoard({
      rawPaste,
      run: () => ({ stdout: "hello\r\nBOOK OK\r\n", stderr: "Traceback: boom\r\n" }),
    });
    const parsed = parseRawResult(await sendRawCommandAndCapture("whatever", 2000));
    assert.equal(parsed.stdout, "hello\r\nBOOK OK\r\n");
    assert.equal(parsed.stderr, "Traceback: boom\r\n");
    assert.equal(parsed.ok, false);
  });

  test(`multi-byte UTF-8 survives the trip (rawPaste=${rawPaste})`, async () => {
    const board = attachBoard({ rawPaste, window: 16, run: () => ({ stdout: "✓ 🐍 é\r\n" }) });
    const code = "print('héllo ✓ 🐍')";
    const out = await sendRawCommandAndCapture(code, 2000);
    assert.deepEqual(board.executed, [code]);
    assert.equal(parseRawResult(out).stdout, "✓ 🐍 é\r\n");
  });
}

// --- One job at a time -------------------------------------------------------------

test("concurrent jobs run one at a time and never interleave", async () => {
  const board = attachBoard({ window: 32 });
  const m1 = newMarker("A");
  const m2 = newMarker("B");
  const c1 = `a = '${"1".repeat(300)}'\nprint('${m1}')`;
  const c2 = `b = '${"2".repeat(300)}'\nprint('${m2}')`;
  const p1 = sendRawCommandUntilMarker(c1, m1, 3000);
  const p2 = sendRawCommandUntilMarker(c2, m2, 3000);
  assert.equal(isRawBusy(), true);
  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(r1.found, true);
  assert.equal(r2.found, true);
  assert.deepEqual(board.executed, [c1, c2]);
  assert.equal(isRawBusy(), false);
});

test("whenRawIdle resolves only once every queued job has released the line", async () => {
  const board = attachBoard();
  const jobs = [1, 2, 3].map((i) => sendRawCommand(`print('${i}')`, 2000));
  await whenRawIdle();
  assert.equal(isRawBusy(), false);
  assert.equal(board.executed.length, 3);
  assert.equal(board.mode, "friendly", "last job left raw REPL");
  await Promise.all(jobs);
});

test("a failing job doesn't block the queue", async () => {
  // Swallows the first job's 4 tries, then behaves.
  const board = attachBoard({ ignoreCtrlA: 4 });
  const failing = sendRawCommand("print('x')", 500);
  const next = sendRawCommand("print('y')", 2000);
  await assert.rejects(failing, RawReplNotStoppingError);
  await next;
  assert.deepEqual(board.executed, ["print('y')"]);
});

test("output of one job doesn't leak into the next job's capture", async () => {
  attachBoard({ run: (code) => ({ stdout: code.includes("1") ? "one\r\n" : "two\r\n" }) });
  const a = await sendRawCommandAndCapture("job1", 2000);
  const b = await sendRawCommandAndCapture("job2", 2000);
  assert.equal(parseRawResult(a).stdout, "one\r\n");
  assert.equal(parseRawResult(b).stdout, "two\r\n");
  assert.ok(!b.includes("one"));
});

test("an outer capture survives an inner job", async () => {
  attachBoard();
  store.startCapture();
  await sendRawCommand("print('inner')", 2000);
  assert.equal(store.isCapturing(), true, "outer capture still active");
  assert.match(store.peekCapture(), /inner/);
  store.stopCaptureAndGet();
});

// --- Entering raw REPL ---------------------------------------------------------------

test("entering raw REPL retries when a program swallows interrupts", async () => {
  const board = attachBoard({ ignoreCtrlA: 2 });
  await sendRawCommand("print('ok')", 2000);
  assert.deepEqual(board.executed, ["print('ok')"]);
  assert.ok(board.ctrlCs >= 6, "each try re-sends Ctrl-C");
});

test("a board that never enters raw REPL raises RawReplNotStoppingError and gets no code", async () => {
  const board = attachBoard({ ignoreCtrlA: Infinity });
  await assert.rejects(sendRawCommand("print('x')", 500), RawReplNotStoppingError);
  assert.deepEqual(board.executed, []);
  assert.equal(count(board.sent(), "\x01"), 4, "exactly 4 tries");
  assert.equal(isRawBusy(), false, "lock released after failure");
  assert.equal(store.isCapturing(), false, "capture released");
  assert.ok(board.sent().endsWith("\x02\r"), "still tells the board to leave raw REPL");
});

test("the not-stopping error explains the bare except: cause", () => {
  assert.match(new RawReplNotStoppingError().message, /except Exception:/);
});

// --- Timeouts, errors, state restored --------------------------------------------------

test("a job that never finishes returns found=false after its cap and frees the line", async () => {
  const board = attachBoard({ neverFinish: true });
  const t0 = Date.now();
  const r = await sendRawCommandUntilMarker("print('x')", "MISSING", 300);
  const took = Date.now() - t0;
  assert.equal(r.found, false);
  assert.ok(took >= 280 && took < 2000, `took ${took} ms`);
  assert.equal(isRawBusy(), false);
  assert.equal(board.mode, "friendly", "Ctrl-B sent");
});

test("the marker completes a job even before the frame ends", async () => {
  attachBoard({ neverFinish: true, run: () => ({ stdout: "MARK_123\r\n" }) });
  const t0 = Date.now();
  const r = await sendRawCommandUntilMarker("x", "MARK_123", 5000);
  assert.equal(r.found, true);
  assert.ok(Date.now() - t0 < 2000);
});

test("not connected: rejects without touching the lock", async () => {
  store.setSerialWriter(null);
  await assert.rejects(sendRawCommand("print(1)"), /Not connected/);
  assert.equal(isRawBusy(), false);
});

test("board unplugged mid-job: rejects, and lock/tap/capture are all released", async () => {
  const board = attachBoard({ window: 16 });
  let writes = 0;
  store.setSerialWriter({
    async write(data) {
      if (++writes > 6) throw new Error("The board was disconnected.");
      board.receive(data);
    },
    close: async () => {},
  });
  const r = await sendRawCommandUntilMarker(`x='${"q".repeat(200)}'`, "M", 2000).catch((e) => e);
  // Either a rejection or found=false is acceptable; nothing may stay locked.
  if (!(r instanceof Error)) assert.equal(r.found, false);
  assert.equal(isRawBusy(), false);
  assert.equal(store.getByteTap(), null);
  assert.equal(store.isCapturing(), false);
});

test("silent mode is restored after a job, including after failure", async () => {
  store.setSilentMode(false);
  attachBoard();
  await sendRawCommandUntilMarker("print('m')", "m", 2000);
  assert.equal(store.isSilentMode(), false);
  attachBoard({ ignoreCtrlA: Infinity });
  await assert.rejects(sendRawCommandUntilMarker("x", "m", 300));
  assert.equal(store.isSilentMode(), false);
  store.setSilentMode(true);
  attachBoard();
  await sendRawCommandAndCapture("print('a')", 2000);
  assert.equal(store.isSilentMode(), true, "keeps the caller's setting");
  store.setSilentMode(false);
});

test("sendRawCommandUntilMarker requires a marker", async () => {
  attachBoard();
  await assert.rejects(sendRawCommandUntilMarker("x", ""), /marker is required/);
  await assert.rejects(sendRawCommandUntilMarker("x"), /marker is required/);
});

// --- Control sequences --------------------------------------------------------------------

test("sendInterrupt when idle: two Ctrl-Cs, Ctrl-B, then CR", async () => {
  const board = attachBoard();
  await sendInterrupt();
  assert.equal(board.sent(), "\x03\x03\x02\r");
});

test("sendInterrupt during a job only sends Ctrl-Cs and the job still finishes", async () => {
  const board = attachBoard({ rawPaste: false, delayMs: 30 });
  const job = sendRawCommand("print('slow')", 3000);
  await new Promise((r) => setTimeout(r, 5));
  const before = board.received.length;
  await sendInterrupt();
  const sentByInterrupt = new TextDecoder().decode(
    new Uint8Array(board.received.slice(before)),
  );
  assert.ok(!sentByInterrupt.includes("\x02"), "no Ctrl-B in the middle of a job");
  await job;
  assert.equal(isRawBusy(), false);
});

test("sendLine waits for a running job, then types at the friendly prompt", async () => {
  const board = attachBoard();
  const job = sendRawCommand(`x='${"k".repeat(300)}'`, 3000);
  const line = sendLine("import machine; machine.reset()");
  await Promise.all([job, line]);
  assert.deepEqual(board.lines, ["import machine; machine.reset()"]);
  const sent = board.sent();
  assert.ok(
    sent.indexOf("machine.reset()") > sent.lastIndexOf("\x04"),
    "typed after the job's code was sent",
  );
});

test("sendHardReset and enterBootloader type the right lines", async () => {
  const board = attachBoard();
  await sendHardReset();
  await enterBootloader();
  assert.deepEqual(board.lines, [
    "import machine; machine.reset()",
    "import machine; machine.bootloader()",
  ]);
});

test("sendSoftReset reaches the board as a soft reset even from raw REPL", async () => {
  const board = attachBoard();
  board.mode = "raw"; // a tool left it in raw REPL
  await sendSoftReset();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(board.softResets, 1);
});

test("control commands are no-ops when not connected", async () => {
  store.setSerialWriter(null);
  await sendInterrupt();
  await sendLine("x");
  await sendSoftReset();
  assert.equal(isRawBusy(), false);
});

test("ensureDirectory creates each level in order", async () => {
  const board = attachBoard();
  await ensureDirectory("/lib/sub/deep/");
  const made = board.executed.map((c) => c.match(/os\.mkdir\('([^']+)'\)/)?.[1]);
  assert.deepEqual(made, ["/lib", "/lib/sub", "/lib/sub/deep"]);
});

// --- Pure helpers ----------------------------------------------------------------------------

test("computeWaitMs: floor, wire time and device time", () => {
  assert.equal(computeWaitMs(0), 500);
  assert.equal(computeWaitMs(10400), 1500);
  assert.equal(computeWaitMs(0, 10000), 1500);
  assert.ok(computeWaitMs(5000, 5000) > computeWaitMs(5000));
});

test("parseRawResult edge cases", () => {
  assert.deepEqual(parseRawResult("OKhi\x04\x04>"), { ok: true, stdout: "hi", stderr: "" });
  assert.deepEqual(parseRawResult("OK\x04Err\x04>"), { ok: false, stdout: "", stderr: "Err" });
  assert.deepEqual(parseRawResult("no frame"), { ok: true, stdout: "no frame", stderr: "" });
  assert.deepEqual(parseRawResult(undefined), { ok: true, stdout: "", stderr: "" });
  // Banner before OK is skipped.
  assert.equal(
    parseRawResult("raw REPL; CTRL-B to exit\r\n>OKout\x04\x04>").stdout,
    "out",
  );
});

test("newMarker is unique and safe in a Python string", () => {
  const seen = new Set();
  for (let i = 0; i < 1000; i++) {
    const m = newMarker("X");
    assert.match(m, /^[A-Za-z0-9_]+$/);
    seen.add(m);
  }
  assert.equal(seen.size, 1000);
});
