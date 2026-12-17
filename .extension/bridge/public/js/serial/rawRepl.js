/**
 * Raw REPL Module
 * Handles MicroPython raw REPL protocol for executing code on Pico.
 *
 * - One raw-REPL job at a time: jobs queue behind each other, so a sync, an
 *   I2C scan and the RTC update can never interleave their bytes.
 * - Waits wake when the awaited text arrives (store.onSerialText), not on a
 *   polling timer.
 * - Entering raw REPL is retried, re-sending Ctrl-C each time, because a
 *   program with a bare `except:` swallows most interrupts. If the board
 *   never answers, RawReplNotStoppingError is thrown instead of sending
 *   code blind.
 * - Code is sent in raw-paste mode (MicroPython 1.14+) when the board has
 *   it: the board grants a window of bytes and asks for more with Ctrl-A,
 *   so a USB-serial buffer can't be overrun. Older firmware falls back to
 *   plain raw REPL with small paced chunks.
 *
 * Only depends on the store (no DOM), so it runs under Node's test runner.
 */

import * as store from "../state/store.js";
import { sleep } from "./util.js";

// --- Wait-budget heuristics ----------------------------------------------
// At 115200 8N1, the line carries ~10,400 bytes/sec (8 data + start + stop).
// We use the conservative wire estimate for the wait budget — overestimating
// is cheap, underestimating loses files.
const TX_BYTES_PER_SEC = 10400;
// Device-side budget: parse one long Python line, base64-decode it, write
// to LittleFS. Empirically a Pico W manages ≥ 50 KB/s for this path,
// so 0.1 ms/byte (= 10 KB/s) is a generous floor.
const DEVICE_BUDGET_PER_BYTE_MS = 0.1;
const WAIT_FLOOR_MS = 500;

/**
 * Compute a safe wait window for a given Python payload size.
 * @param {number} codeBytes - length of the Python source we're sending
 * @param {number} payloadBytes - additional bytes the device must process
 *   (e.g. the size of a file being written). Defaults to 0.
 */
export function computeWaitMs(codeBytes, payloadBytes = 0) {
  const txMs = Math.ceil((codeBytes / TX_BYTES_PER_SEC) * 1000);
  const procMs = Math.ceil(payloadBytes * DEVICE_BUDGET_PER_BYTE_MS);
  return WAIT_FLOOR_MS + txMs + procMs;
}

// --- Raw REPL protocol markers -------------------------------------------
// After Ctrl-A the device prints the banner; after Ctrl-D it replies `OK`,
// then stdout, then \x04, then any traceback, then \x04>.
const RAW_REPL_BANNER = "raw REPL; CTRL-B to exit\r\n>";
const EXEC_END_MARKER = "\x04>";
/** Ctrl-E, 'A', Ctrl-A: asks for raw-paste mode. */
const RAW_PASTE_REQUEST = "\x05A\x01";
/** Tries at entering raw REPL, each re-sending Ctrl-C. */
const RAW_ENTRY_TRIES = 4;
/** How long each try waits for the banner. */
const RAW_ENTRY_WAIT_MS = 700;
/** Plain raw REPL: chunk size and gap, well under the USB CDC FIFO. */
const PLAIN_CHUNK = 256;
const PLAIN_CHUNK_GAP_MS = 2;

/**
 * The board never reached raw REPL: no MicroPython there, or a program
 * that wouldn't stop.
 */
export class RawReplNotStoppingError extends Error {
  constructor() {
    super(
      "The board didn't answer when asked to stop its program. If the " +
        "program catches every error with a bare `except:`, that catches " +
        "Stop too: try again, and write `except Exception:` instead. If the " +
        "board was just plugged in, check it has MicroPython installed.",
    );
    this.name = "RawReplNotStoppingError";
  }
}

// --- One job at a time ----------------------------------------------------
let _queue = Promise.resolve();
let _pendingJobs = 0;

/**
 * Run `fn` once every earlier raw-REPL job has finished.
 * @template T
 * @param {() => Promise<T>} fn
 * @returns {Promise<T>}
 */
function withRawLock(fn) {
  _pendingJobs++;
  const run = async () => {
    try {
      return await fn();
    } finally {
      _pendingJobs--;
    }
  };
  const next = _queue.then(run, run);
  _queue = next.catch(() => {});
  return next;
}

/** True while a raw-REPL job is running or queued: typed keys are held off. */
export function isRawBusy() {
  return _pendingJobs > 0;
}

/** Resolves once every queued raw-REPL job has finished. */
export function whenRawIdle() {
  return _queue;
}

// --- Raw-paste support, learned per connection ------------------------------
/** null until the first exec finds out; reset on every new connection. */
let _rawPaste = null;
export function resetRawReplState() {
  _rawPaste = null;
}
/** For tests and diagnostics. */
export function rawPasteSupported() {
  return _rawPaste;
}

// --- Helpers ----------------------------------------------------------------

async function write(data) {
  const writer = store.getWriter();
  if (!writer) throw new Error("Not connected to Pico");
  await writer.write(data);
}

/**
 * Wait until `test(captureBuffer)` is true or `timeoutMs` passes, waking on
 * each chunk of incoming text rather than polling.
 * @param {(buf: string) => boolean} test
 * @param {number} timeoutMs
 * @returns {Promise<boolean>} true if `test` passed.
 */
function waitForCapture(test, timeoutMs) {
  if (test(store.peekCapture())) return Promise.resolve(true);
  return new Promise((resolve) => {
    let unsubscribe = () => {};
    const timer = setTimeout(() => {
      unsubscribe();
      resolve(test(store.peekCapture()));
    }, Math.max(0, timeoutMs));
    unsubscribe = store.onSerialText(() => {
      if (test(store.peekCapture())) {
        clearTimeout(timer);
        unsubscribe();
        resolve(true);
      }
    });
  });
}

/**
 * Parse a raw-REPL execution result frame.
 * Frame shape: `OK<stdout>\x04<stderr>\x04>`.
 * @param {string} buffer - capture buffer that contains the frame.
 * @returns {{ok: boolean, stdout: string, stderr: string}}
 */
export function parseRawResult(buffer) {
  const text = typeof buffer === "string" ? buffer : "";
  const endIdx = text.lastIndexOf(EXEC_END_MARKER);
  if (endIdx === -1) {
    // No frame end seen — treat the whole buffer as stdout.
    return { ok: true, stdout: text, stderr: "" };
  }
  const frame = text.slice(0, endIdx); // OK<stdout>\x04<stderr>
  const sepIdx = frame.lastIndexOf("\x04");
  const stderr = sepIdx === -1 ? "" : frame.slice(sepIdx + 1);
  const body = sepIdx === -1 ? frame : frame.slice(0, sepIdx); // OK<stdout>
  const okIdx = body.indexOf("OK");
  const stdout = okIdx === -1 ? body : body.slice(okIdx + 2);
  return { ok: stderr.trim() === "", stdout, stderr };
}

/**
 * Stop any running program and enter raw REPL. Each try sends `\r` and two
 * Ctrl-Cs (as pyboard.py does) then Ctrl-A, and waits for the banner.
 * @throws {RawReplNotStoppingError}
 */
async function enterRaw() {
  for (let attempt = 1; attempt <= RAW_ENTRY_TRIES; attempt++) {
    await write("\r\x03\x03");
    await sleep(60);
    const from = store.peekCapture().length;
    await write("\x01");
    const saw = await waitForCapture(
      (buf) => buf.indexOf(RAW_REPL_BANNER, from) !== -1,
      RAW_ENTRY_WAIT_MS,
    );
    if (!saw) continue;
    if (attempt > 1) {
      // An earlier try's banner may still be in flight: let it land so it
      // isn't mistaken for the raw-paste answer.
      await sleep(100);
    }
    return;
  }
  throw new RawReplNotStoppingError();
}

/**
 * Send code in raw-paste mode. The board answers `R\x01` + a 16-bit window
 * size, then sends Ctrl-A each time there is room for another window, and
 * Ctrl-D to acknowledge the end of the code.
 *
 * @param {string} code
 * @returns {Promise<boolean>} false if the board has no raw-paste mode (it
 *   is still in raw REPL, ready for code sent the plain way); true once it
 *   has the code and is running it.
 */
async function pasteCode(code) {
  const bytes = [];
  let wake = null;
  let used = 0;
  let pasted = false;
  store.setByteTap((chunk) => {
    for (const b of chunk) bytes.push(b);
    const w = wake;
    wake = null;
    if (w) w();
  });

  const untilBytes = async (ready, timeoutMs, what) => {
    const until = Date.now() + timeoutMs;
    while (!ready(bytes)) {
      const left = until - Date.now();
      if (left <= 0) throw new Error(`The board didn't answer (${what}).`);
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, left);
        wake = () => {
          clearTimeout(timer);
          resolve();
        };
      });
    }
  };

  try {
    await write(RAW_PASTE_REQUEST);
    // "R\x01": raw paste. "R\x00": understood, not available. Firmware
    // older than 1.14 takes Ctrl-E as code, and the Ctrl-A after it
    // reprints the raw banner.
    const banner = Array.from(new TextEncoder().encode(RAW_REPL_BANNER));
    const endsWithBanner = (b) =>
      b.length >= banner.length &&
      banner.every((c, i) => b[b.length - banner.length + i] === c);
    // A late banner from a retried entry can come before the answer.
    const answerAt = (b) => {
      for (let i = 0; i + 1 < b.length; i++) {
        if (b[i] === 0x52 && (b[i + 1] === 0 || b[i + 1] === 1)) return i;
      }
      return -1;
    };
    await untilBytes(
      (b) => answerAt(b) !== -1 || endsWithBanner(b),
      2000,
      "starting code",
    );
    if (answerAt(bytes) === -1) await sleep(100);
    const at = answerAt(bytes);
    if (at === -1 || bytes[at + 1] !== 1) {
      used = at === -1 ? bytes.length : at + 2;
      return false;
    }
    await untilBytes((b) => b.length >= at + 4, 2000, "starting code");
    const windowSize = bytes[at + 2] | (bytes[at + 3] << 8);
    used = at + 4;
    pasted = true;

    let room = windowSize;
    const data = new TextEncoder().encode(code);
    let i = 0;
    let stopped = false;
    while (i < data.length) {
      if (room === 0) {
        await untilBytes((b) => b.length > used, 5000, "receiving code");
      }
      while (used < bytes.length) {
        const c = bytes[used++];
        if (c === 0x01) room += windowSize;
        else if (c === 0x04) {
          // The board wants to stop (a Ctrl-C reached it).
          stopped = true;
          break;
        } else {
          throw new Error("The board sent an unexpected reply.");
        }
      }
      if (stopped) break;
      const n = Math.min(room, data.length - i);
      if (n > 0) {
        await write(data.subarray(i, i + n));
        room -= n;
        i += n;
      }
    }
    await write("\x04");
    if (stopped) return true;
    // The board acknowledges the end of the code with Ctrl-D (Ctrl-As for
    // the last window may come first).
    await untilBytes((b) => b.indexOf(0x04, used) !== -1, 5000, "starting code");
    used = bytes.indexOf(0x04, used) + 1;
    return true;
  } finally {
    store.setByteTap(null);
    // Plain raw REPL replies "OK" before the output; raw paste doesn't.
    // Supply it so every caller (and parseRawResult) sees the same frame.
    if (pasted) store.pushSerialText("OK");
    const rest = bytes.slice(used);
    if (rest.length) {
      store.pushSerialText(new TextDecoder().decode(new Uint8Array(rest)));
    }
  }
}

/** Send code the plain raw-REPL way: paced chunks, then Ctrl-D. */
async function sendPlain(code) {
  for (let i = 0; i < code.length; i += PLAIN_CHUNK) {
    await write(code.slice(i, i + PLAIN_CHUNK));
    await sleep(PLAIN_CHUNK_GAP_MS);
  }
  await write("\x04");
}

/**
 * Core raw-REPL exec shared by {@link sendRawCommand} and
 * {@link sendRawCommandUntilMarker}. Queues behind any other job, enters
 * raw REPL, sends the code, waits for a caller marker and/or the `\x04>`
 * frame end, and always leaves raw REPL again.
 *
 * @param {string} code - Python source to run.
 * @param {{waitMs?: number, marker?: string, hardCap?: number}} [opts]
 * @returns {Promise<{found: boolean, elapsedMs: number, output: string}>}
 * @throws {RawReplNotStoppingError} if the board never entered raw REPL.
 */
function rawExec(code, opts = {}) {
  if (!store.getWriter()) {
    return Promise.reject(new Error("Not connected to Pico"));
  }
  return withRawLock(() => rawExecLocked(code, opts));
}

async function rawExecLocked(code, opts) {
  const { marker } = opts;
  const effectiveWait =
    typeof opts.waitMs === "number" ? opts.waitMs : computeWaitMs(code.length);
  // Marker payloads keep the historical 3x headroom; otherwise the frame
  // end arrives promptly and the budget is only a safety net.
  const hardCap =
    typeof opts.hardCap === "number"
      ? opts.hardCap
      : marker
        ? Math.max(2000, effectiveWait * 3)
        : effectiveWait;

  // Only manage capture if nobody upstream already is, so we never clobber
  // an outer capture (e.g. sendRawCommandAndCapture).
  const ownsCapture = !store.isCapturing();
  if (ownsCapture) store.startCapture();

  const t0 = performance.now();
  let found = false;
  try {
    await enterRaw();
    const execFrom = store.peekCapture().length;

    let pasted = false;
    if (_rawPaste !== false) {
      try {
        pasted = await pasteCode(code);
        if (_rawPaste === null) _rawPaste = pasted;
      } catch (err) {
        // Negotiation went wrong: don't try raw paste again on this
        // connection. Report "not found" so callers' verify/retry runs.
        console.warn("Raw-paste failed:", err);
        _rawPaste = false;
        return {
          found: false,
          elapsedMs: performance.now() - t0,
          output: store.peekCapture(),
        };
      }
    }
    if (!pasted) await sendPlain(code);

    // Completion: the caller marker or the frame end, whichever lands
    // first. The cap (measured from when the code was sent) stops a
    // stuck device hanging the UI.
    found = await waitForCapture((buf) => {
      const tail = buf.slice(execFrom);
      return (
        (marker !== undefined && marker !== "" && tail.includes(marker)) ||
        tail.includes(EXEC_END_MARKER)
      );
    }, hardCap);

    return {
      found,
      elapsedMs: performance.now() - t0,
      output: store.peekCapture(),
    };
  } finally {
    // Leave raw REPL (Ctrl-B), then nudge the friendly prompt to redraw.
    try {
      await write("\x02");
      await sleep(20);
      await write("\r");
    } catch {
      /* connection may have closed mid-flight */
    }
    if (ownsCapture && store.isCapturing()) store.stopCaptureAndGet();
  }
}

/**
 * Send raw command to Pico via raw REPL mode.
 * @param {string} code - Python code to execute.
 * @param {number} [waitMs] - Optional hard upper bound on the completion
 *   wait. If omitted, a value is derived from the code length via
 *   computeWaitMs(); execution still returns early as soon as the device
 *   closes the exec frame (`\x04>`).
 */
export async function sendRawCommand(code, waitMs) {
  await rawExec(code, { waitMs });
}

/**
 * Like sendRawCommand but captures everything the device prints during
 * execution and returns it. Used by upload verification.
 *
 * silentMode is on for the duration so raw REPL chatter (\x04 markers, OK
 * acks) doesn't leak into the terminal. Restored even on error.
 */
export async function sendRawCommandAndCapture(code, waitMs) {
  const wasSilent = store.isSilentMode();
  store.setSilentMode(true);
  store.startCapture();
  try {
    await sendRawCommand(code, waitMs);
    // Small grace period so trailing bytes already in flight land.
    await sleep(100);
    return store.stopCaptureAndGet();
  } finally {
    if (store.isCapturing()) store.stopCaptureAndGet();
    store.setSilentMode(wasSilent);
  }
}

// --- Marker-based completion ------------------------------------------------
let _markerSeq = 0;

/**
 * Generate a fresh unique marker token for a `print(...)` at the end of a
 * Python payload. ASCII-only, safe inside string literals.
 */
export function newMarker(tag = "DONE") {
  _markerSeq = (_markerSeq + 1) & 0x7fffffff;
  return `__BRIDGE_${tag}_${Date.now().toString(36)}_${_markerSeq}__`;
}

/**
 * Send `code` over raw REPL and resolve as soon as the device prints
 * `marker`, with `maxWaitMs` as a hard upper bound.
 *
 * @param {string} code - Python source that prints `marker` when done.
 * @param {string} marker - Unique sentinel string (use {@link newMarker}).
 * @param {number} [maxWaitMs] - Hard timeout (default 3x the estimate).
 * @returns {Promise<{found: boolean, elapsedMs: number, output: string}>}
 */
export async function sendRawCommandUntilMarker(code, marker, maxWaitMs) {
  if (!marker || typeof marker !== "string") {
    throw new Error("sendRawCommandUntilMarker: marker is required");
  }
  const wasSilent = store.isSilentMode();
  store.setSilentMode(true);
  try {
    return await rawExec(code, { marker, hardCap: maxWaitMs });
  } finally {
    store.setSilentMode(wasSilent);
  }
}

// --- Control ------------------------------------------------------------------

/**
 * Stop the running program (two Ctrl-Cs). If a raw-REPL job is running,
 * that's all: the job sees the KeyboardInterrupt and leaves raw REPL
 * itself. Otherwise also make sure the board is at the friendly prompt.
 */
export async function sendInterrupt() {
  if (!store.getWriter()) return;
  await write("\x03\x03");
  if (isRawBusy()) return;
  await sleep(100);
  await write("\x02"); // Ctrl-B: leave raw REPL if a tool left it there
  try {
    await write("\r"); // redraw the >>> prompt
  } catch {
    /* ignore */
  }
}

/**
 * Stop any program and type one line at the friendly prompt without
 * waiting for an answer: for machine.reset() / machine.bootloader(), after
 * which the board leaves USB. Waits for any raw-REPL job first.
 * @param {string} line
 */
export function sendLine(line) {
  if (!store.getWriter()) return Promise.resolve();
  return withRawLock(async () => {
    await write("\r\x03\x03");
    await sleep(60);
    await write("\x02"); // in case a tool left the board in raw REPL
    await sleep(20);
    await write(`${line}\r`);
  });
}

/** Soft reset (Ctrl-D at the friendly prompt): restarts and runs main.py. */
export function sendSoftReset() {
  if (!store.getWriter()) return Promise.resolve();
  return withRawLock(async () => {
    await write("\x03\x03");
    await sleep(60);
    await write("\x02");
    await sleep(20);
    await write("\x04");
  });
}

/** Hard reset via machine.reset(): the board reboots and leaves USB. */
export function sendHardReset() {
  return sendLine("import machine; machine.reset()");
}

/** Restart into the UF2 bootloader via machine.bootloader(). */
export function enterBootloader() {
  return sendLine("import machine; machine.bootloader()");
}

/**
 * Ensure a directory exists on Pico (creates nested dirs)
 * @param {string} dirPath - Directory path to create
 */
export async function ensureDirectory(dirPath) {
  const parts = dirPath.split("/").filter((p) => p);
  let currentPath = "";

  for (const part of parts) {
    currentPath += "/" + part;
    await sendRawCommand(
      `import os\ntry:\n    os.mkdir('${currentPath}')\nexcept:\n    pass`,
    );
  }
}
