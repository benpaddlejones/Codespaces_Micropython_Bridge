/**
 * Raw-REPL protocol tests against a fake MicroPython board.
 *
 * The fake speaks plain raw REPL and (optionally) raw-paste mode with
 * board-paced flow control. Its replies are delivered the way the real
 * read loop delivers them: to the byte tap while one is set, otherwise as
 * decoded text through the store.
 */

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import {
  RawReplNotStoppingError,
  isRawBusy,
  newMarker,
  parseRawResult,
  rawPasteSupported,
  resetRawReplState,
  sendRawCommand,
  sendRawCommandAndCapture,
  sendRawCommandUntilMarker,
} from "../public/js/serial/rawRepl.js";
import {
  rankPortsForReopen,
  serialUnsupportedMessage,
} from "../public/js/serial/util.js";
import * as store from "../public/js/state/store.js";

const BANNER = "raw REPL; CTRL-B to exit\r\n>";
const enc = new TextEncoder();
const dec = new TextDecoder();

/**
 * A fake board.
 * @param {object} opts
 * @param {boolean} [opts.rawPaste] - supports raw-paste mode
 * @param {number} [opts.window] - raw-paste window size
 * @param {number} [opts.ignoreCtrlA] - how many Ctrl-As to ignore (a
 *   program swallowing interrupts)
 * @param {(code: string) => {stdout?: string, stderr?: string}} [opts.run]
 */
function fakeBoard({
  rawPaste = true,
  window = 128,
  ignoreCtrlA = 0,
  run = (code) => {
    const m = code.match(/print\('([^']*)'\)/);
    return { stdout: m ? `${m[1]}\r\n` : "" };
  },
} = {}) {
  const board = {
    mode: "friendly", // friendly | raw | paste
    code: [],
    pasteSinceAck: 0,
    executed: [],
    maxWindowOverrun: 0,
    pasteRequest: "",
    ctrlAIgnored: 0,
  };

  const emit = (data) => {
    const bytes = typeof data === "string" ? enc.encode(data) : data;
    setTimeout(() => {
      const tap = store.getByteTap();
      if (tap) tap(bytes);
      else store.pushSerialText(dec.decode(bytes));
    }, 1);
  };

  const execute = () => {
    const code = dec.decode(new Uint8Array(board.code));
    board.code = [];
    board.executed.push(code);
    const { stdout = "", stderr = "" } = run(code);
    return `${stdout}\x04${stderr}\x04>`;
  };

  const onByte = (b) => {
    if (board.mode === "paste") {
      if (b === 0x04) {
        emit("\x04");
        board.mode = "raw";
        emit(execute());
        return;
      }
      board.code.push(b);
      board.pasteSinceAck++;
      board.maxWindowOverrun = Math.max(
        board.maxWindowOverrun,
        board.pasteSinceAck - window,
      );
      if (board.pasteSinceAck === window) {
        board.pasteSinceAck = 0;
        emit(new Uint8Array([0x01]));
      }
      return;
    }
    if (b === 0x01) {
      if (board.ctrlAIgnored < ignoreCtrlA) {
        board.ctrlAIgnored++;
        return;
      }
      if (board.mode === "raw" && board.pasteRequest === "\x05A") {
        board.pasteRequest = "";
        board.code = [];
        if (rawPaste) {
          board.mode = "paste";
          board.pasteSinceAck = 0;
          emit(new Uint8Array([0x52, 0x01, window & 0xff, window >> 8]));
        } else {
          emit(BANNER); // old firmware: Ctrl-A re-enters raw REPL
        }
        return;
      }
      board.mode = "raw";
      board.code = [];
      emit(BANNER);
      return;
    }
    if (board.mode === "friendly") return;
    // raw mode
    if (b === 0x02) {
      board.mode = "friendly";
      emit("\r\n>>> ");
      return;
    }
    if (b === 0x03) return;
    if (b === 0x05) {
      board.pasteRequest = "\x05";
      return;
    }
    if (board.pasteRequest === "\x05" && b === 0x41) {
      board.pasteRequest = "\x05A";
      return;
    }
    board.pasteRequest = "";
    if (b === 0x04) {
      emit("OK" + execute());
      return;
    }
    board.code.push(b);
  };

  store.setSerialWriter({
    async write(data) {
      const bytes = typeof data === "string" ? enc.encode(data) : data;
      for (const b of bytes) onByte(b);
    },
    close: async () => {},
  });
  return board;
}

afterEach(() => {
  store.setSerialWriter(null);
  store.setByteTap(null);
  if (store.isCapturing()) store.stopCaptureAndGet();
  store.setSilentMode(false);
  resetRawReplState();
});

test("raw paste: sends code paced by the board's window and returns at the marker", async () => {
  const board = fakeBoard({ window: 128 });
  const marker = newMarker("T");
  // Long enough to need several windows.
  const code = `x = '${"a".repeat(1000)}'\nprint('${marker}')`;
  const r = await sendRawCommandUntilMarker(code, marker, 3000);
  assert.equal(r.found, true);
  assert.deepEqual(board.executed, [code]);
  assert.equal(board.maxWindowOverrun, 0, "never sent past the window");
  assert.equal(rawPasteSupported(), true);
  assert.equal(parseRawResult(r.output).stdout, `${marker}\r\n`);
  assert.equal(board.mode, "friendly", "left raw REPL afterwards");
});

test("falls back to plain raw REPL on firmware without raw paste", async () => {
  const board = fakeBoard({ rawPaste: false });
  const marker = newMarker("T");
  const code = `print('${marker}')`;
  const r = await sendRawCommandUntilMarker(code, marker, 3000);
  assert.equal(r.found, true);
  assert.deepEqual(board.executed, [code]);
  assert.equal(rawPasteSupported(), false);
  assert.equal(parseRawResult(r.output).stdout, `${marker}\r\n`);
});

test("captured output parses the same with and without raw paste", async () => {
  for (const rawPaste of [true, false]) {
    resetRawReplState();
    fakeBoard({
      rawPaste,
      run: () => ({ stdout: "hello\r\n", stderr: "Traceback: boom\r\n" }),
    });
    const out = await sendRawCommandAndCapture("whatever", 2000);
    const parsed = parseRawResult(out);
    assert.equal(parsed.stdout, "hello\r\n", `rawPaste=${rawPaste}`);
    assert.equal(parsed.stderr, "Traceback: boom\r\n");
    assert.equal(parsed.ok, false);
  }
});

test("concurrent jobs run one at a time and never interleave", async () => {
  const board = fakeBoard({ window: 32 });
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

test("entering raw REPL retries when a program swallows interrupts", async () => {
  const board = fakeBoard({ ignoreCtrlA: 2 });
  await sendRawCommand("print('ok')", 2000);
  assert.deepEqual(board.executed, ["print('ok')"]);
});

test("a board that never enters raw REPL raises RawReplNotStoppingError and gets no code", async () => {
  const board = fakeBoard({ ignoreCtrlA: Infinity });
  await assert.rejects(
    sendRawCommand("print('x')", 500),
    RawReplNotStoppingError,
  );
  assert.deepEqual(board.executed, []);
  assert.equal(isRawBusy(), false, "lock released after failure");
});

test("multi-byte UTF-8 survives raw paste", async () => {
  const board = fakeBoard({ window: 16 });
  const code = "print('héllo ✓ 🐍')";
  await sendRawCommand(code, 2000);
  assert.deepEqual(board.executed, [code]);
});

test("rankPortsForReopen prefers same port, then same ids, drops unknown vendors", () => {
  const mk = (v, p) => ({ getInfo: () => ({ usbVendorId: v, usbProductId: p }) });
  const prev = mk(0x2e8a, 0x0005);
  const sameIds = mk(0x2e8a, 0x0005);
  const otherPico = mk(0x2e8a, 0x000a);
  const unknown = mk(0x1234, 0x0001);
  const ranked = rankPortsForReopen([unknown, otherPico, sameIds, prev], prev);
  assert.deepEqual(ranked, [prev, sameIds, otherPico]);
});

test("serialUnsupportedMessage names iPad when on one", () => {
  assert.match(
    serialUnsupportedMessage({ userAgent: "Mozilla (iPad; CPU OS 17)" }),
    /iPad/,
  );
  assert.match(
    serialUnsupportedMessage({
      userAgent: "Mozilla (Macintosh; Intel Mac OS X)",
      maxTouchPoints: 5,
    }),
    /iPad/,
  );
  assert.match(
    serialUnsupportedMessage({ userAgent: "Mozilla (X11; Linux) Firefox" }),
    /Chrome, Edge/,
  );
});
