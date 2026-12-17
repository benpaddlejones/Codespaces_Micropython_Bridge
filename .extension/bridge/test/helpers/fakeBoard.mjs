/**
 * A fake MicroPython board for protocol tests.
 *
 * It is fed the bytes the bridge writes (`board.receive(bytes)`) and
 * answers through `deliver(bytes)`, which a test wires either straight
 * into the store (unit tests) or into a fake serial port's readable
 * stream (integration tests through the real read loop).
 *
 * Modes: friendly REPL (records typed lines), raw REPL (code until
 * Ctrl-D, answers "OK<out>\x04<err>\x04>") and raw paste (window-paced,
 * Ctrl-A per window, Ctrl-D ack).
 *
 * Misbehaviours for testing the bridge's error handling:
 *   rawPaste: true | false (pre-1.14: Ctrl-E is taken as code, Ctrl-A
 *             reprints the banner) | "unavailable" ("R\x00") | "silent"
 *             (never answers the request)
 *   ignoreCtrlA: n   swallow the first n Ctrl-As (program ignoring Stop)
 *   lateBanner:      after a swallowed Ctrl-A, send that banner late,
 *                    just after the next one
 *   abortPasteAfter: n  send Ctrl-D (abort) after n pasted bytes
 *   neverFinish:     run code but never send the end of the frame
 *   onLine(line):    called for each line typed at the friendly prompt
 *   run(code):       returns { stdout, stderr }; default prints the
 *                    literal from print('...')
 */

const enc = new TextEncoder();
const dec = new TextDecoder();
export const BANNER = "raw REPL; CTRL-B to exit\r\n>";

export function defaultRun(code) {
  const out = [];
  for (const m of code.matchAll(/print\('([^']*)'\)/g)) out.push(`${m[1]}\r\n`);
  return { stdout: out.join(""), stderr: "" };
}

export function createFakeBoard({
  deliver,
  rawPaste = true,
  window = 128,
  ignoreCtrlA = 0,
  lateBanner = false,
  abortPasteAfter = Infinity,
  neverFinish = false,
  run = defaultRun,
  delayMs = 1,
  onLine = null,
} = {}) {
  const board = {
    mode: "friendly", // friendly | raw | paste
    code: [],
    line: "",
    lines: [], // lines typed at the friendly prompt
    executed: [], // code run in raw REPL / raw paste
    pastedRuns: 0,
    plainRuns: 0,
    received: [], // every byte the bridge wrote
    maxWindowOverrun: 0,
    softResets: 0,
    ctrlCs: 0,
    ctrlAIgnored: 0,
    pendingLateBanner: false,
    pasteReq: "",
    pasteSinceAck: 0,
    pastedTotal: 0,
    aborted: false,
  };

  board.emit = (data) => {
    const bytes = typeof data === "string" ? enc.encode(data) : data;
    setTimeout(() => deliver(bytes), delayMs);
  };

  const execute = () => {
    const code = dec.decode(new Uint8Array(board.code));
    board.code = [];
    board.executed.push(code);
    const { stdout = "", stderr = "" } = run(code) || {};
    if (neverFinish) return stdout;
    return `${stdout}\x04${stderr}\x04>`;
  };

  const onByte = (b) => {
    board.received.push(b);
    if (board.mode === "paste") {
      if (b === 0x04) {
        board.mode = "raw";
        if (board.aborted) {
          // Host acknowledged our abort: report as an interrupted run.
          board.aborted = false;
          board.code = [];
          board.emit("\x04Traceback: KeyboardInterrupt\r\n\x04>");
          return;
        }
        board.emit("\x04");
        board.pastedRuns++;
        board.emit(execute());
        return;
      }
      if (board.aborted) return; // ignore anything after our abort
      board.code.push(b);
      board.pasteSinceAck++;
      board.pastedTotal++;
      board.maxWindowOverrun = Math.max(
        board.maxWindowOverrun,
        board.pasteSinceAck - window,
      );
      if (board.pastedTotal >= abortPasteAfter) {
        board.aborted = true;
        board.emit(new Uint8Array([0x04]));
        return;
      }
      if (board.pasteSinceAck === window) {
        board.pasteSinceAck = 0;
        board.emit(new Uint8Array([0x01]));
      }
      return;
    }

    if (b === 0x03) board.ctrlCs++;

    if (b === 0x01) {
      if (board.ctrlAIgnored < ignoreCtrlA) {
        board.ctrlAIgnored++;
        if (lateBanner) board.pendingLateBanner = true;
        return;
      }
      if (board.mode === "raw" && board.pasteReq === "\x05A") {
        board.pasteReq = "";
        if (rawPaste === true) {
          board.code = [];
          board.mode = "paste";
          board.pasteSinceAck = 0;
          board.pastedTotal = 0;
          board.emit(new Uint8Array([0x52, 0x01, window & 0xff, window >> 8]));
        } else if (rawPaste === "unavailable") {
          board.code = [];
          board.emit(new Uint8Array([0x52, 0x00]));
        } else if (rawPaste === "silent") {
          // say nothing
        } else {
          // Pre-1.14: Ctrl-E 'A' were taken as code; Ctrl-A re-enters raw.
          board.code = [];
          board.emit(BANNER);
        }
        return;
      }
      board.mode = "raw";
      board.code = [];
      board.pasteReq = "";
      board.emit(BANNER);
      if (board.pendingLateBanner) {
        board.pendingLateBanner = false;
        board.emit(BANNER);
      }
      return;
    }

    if (board.mode === "friendly") {
      if (b === 0x04) {
        board.softResets++;
        board.emit("MPY: soft reboot\r\nMicroPython v1.24.0 on 2024-10-25; Raspberry Pi Pico with RP2040\r\n>>> ");
        return;
      }
      if (b === 0x02) {
        board.emit("\r\nMicroPython v1.24.0 on 2024-10-25; Raspberry Pi Pico with RP2040\r\n>>> ");
        return;
      }
      if (b === 0x03) {
        board.line = "";
        board.emit("\r\n>>> ");
        return;
      }
      if (b === 0x0d) {
        const typed = board.line;
        board.line = "";
        if (typed) {
          board.lines.push(typed);
          if (onLine) onLine(typed);
        }
        board.emit("\r\n>>> ");
        return;
      }
      if (b >= 0x20) board.line += String.fromCharCode(b);
      return;
    }

    // raw mode
    if (b === 0x02) {
      board.mode = "friendly";
      board.code = [];
      board.emit("\r\n>>> ");
      return;
    }
    if (b === 0x03) {
      board.code = [];
      return;
    }
    if (b === 0x05) {
      board.pasteReq = "\x05";
      return;
    }
    if (board.pasteReq === "\x05" && b === 0x41) {
      board.pasteReq = "\x05A";
      return;
    }
    if (board.pasteReq) {
      // Not a paste request after all: keep the bytes as code.
      for (const c of board.pasteReq) board.code.push(c.charCodeAt(0));
      board.pasteReq = "";
    }
    if (b === 0x04) {
      board.plainRuns++;
      board.emit("OK" + execute());
      return;
    }
    board.code.push(b);
  };

  board.receive = (data) => {
    const bytes = typeof data === "string" ? enc.encode(data) : data;
    for (const b of bytes) onByte(b);
  };

  /** Bytes the bridge wrote, as a string (control chars kept). */
  board.sent = () => dec.decode(new Uint8Array(board.received));

  return board;
}
