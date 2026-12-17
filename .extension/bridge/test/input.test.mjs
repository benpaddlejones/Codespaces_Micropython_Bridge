/**
 * Input gating tests: keys typed in the terminal and data relayed from
 * the server (mpremote via the PTY) must not reach the board while a
 * raw-REPL job owns the line — except Ctrl-C, which must always get
 * through to stop a program.
 *
 * Uses the real terminal/handlers.js and socket/index.js; xterm, the DOM
 * and socket.io are faked.
 */

import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, before, beforeEach, test } from "node:test";

import { createFakeBoard } from "./helpers/fakeBoard.mjs";
import { record, resetRecord } from "./helpers/stubs/record.mjs";

register(new URL("./helpers/stubLoader.mjs", import.meta.url));

const store = await import("../public/js/state/store.js");
const rawRepl = await import("../public/js/serial/rawRepl.js");

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// --- Fakes: xterm terminal, document, socket.io --------------------------------

const term = {
  onData(cb) {
    this.dataCb = cb;
  },
  attachCustomKeyEventHandler(fn) {
    this.keyFn = fn;
  },
};
record.terminal = term;

const docListeners = {};
globalThis.document = {
  activeElement: { tagName: "BODY" },
  addEventListener(type, fn) {
    docListeners[type] = fn;
  },
  // Status widgets the socket module updates; inert stand-ins.
  getElementById() {
    return {
      classList: { add() {}, remove() {}, toggle() {} },
      style: {},
      dataset: {},
      textContent: "",
      title: "",
      setAttribute() {},
      addEventListener() {},
    };
  },
};

const fakeSocket = {
  handlers: {},
  on(event, cb) {
    this.handlers[event] = cb;
  },
  emit() {},
  io: { on() {} },
};
globalThis.io = () => fakeSocket;

const { setupKeyboardHandlers } = await import("../public/js/terminal/handlers.js");
const { initSocket } = await import("../public/js/socket/index.js");

before(() => {
  setupKeyboardHandlers();
  initSocket();
});

let board;
beforeEach(() => {
  resetRecord();
  record.terminal = term;
  const decoder = new TextDecoder();
  board = createFakeBoard({
    delayMs: 10,
    deliver: (bytes) => {
      const tap = store.getByteTap();
      if (tap) tap(bytes);
      else store.pushSerialText(decoder.decode(bytes, { stream: true }));
    },
  });
  store.setSerialWriter({
    async write(data) {
      board.receive(data);
    },
    close: async () => {},
  });
  globalThis.document.activeElement = { tagName: "BODY" };
});

afterEach(async () => {
  await rawRepl.whenRawIdle();
  store.setSerialWriter(null);
  rawRepl.resetRawReplState();
});

const key = (k, extra = {}) => ({
  type: "keydown",
  key: k,
  ctrlKey: true,
  shiftKey: false,
  altKey: false,
  preventDefault() {
    this.prevented = true;
  },
  ...extra,
});

/** Start a raw-REPL job that takes a while; returns its promise. */
function slowJob() {
  return rawRepl.sendRawCommand(`x='${"j".repeat(400)}'`, 3000);
}

// --- Terminal typing ------------------------------------------------------------

test("typing reaches the board when no job is running", async () => {
  term.dataCb("print(1)\r");
  await sleep(5);
  assert.equal(board.lines.at(-1), "print(1)");
});

test("typing during a job is dropped, so it can't corrupt the code", async () => {
  const job = slowJob();
  await sleep(2);
  term.dataCb("oops");
  await job;
  assert.deepEqual(board.executed, [`x='${"j".repeat(400)}'`], "code arrived intact");
  assert.ok(!board.sent().includes("oops"));
});

test("Ctrl-C typed during a job still reaches the board", async () => {
  const job = slowJob();
  await sleep(2);
  const before = board.ctrlCs;
  term.dataCb("\x03");
  await job;
  assert.ok(board.ctrlCs > before);
});

test("Ctrl key handler: Ctrl-C/B/D/A sent when idle, only Ctrl-C during a job", async () => {
  for (const [k, code] of [["c", "\x03"], ["b", "\x02"], ["d", "\x04"], ["a", "\x01"]]) {
    const start = board.received.length;
    assert.equal(term.keyFn(key(k)), false, `Ctrl-${k} handled`);
    await sleep(2);
    assert.equal(
      new TextDecoder().decode(new Uint8Array(board.received.slice(start, start + 1))),
      code,
    );
    await sleep(30); // let the board settle (Ctrl-A enters raw, etc.)
  }
  board.mode = "friendly";

  const job = slowJob();
  await sleep(2);
  const sentBefore = board.sent().length;
  assert.equal(term.keyFn(key("b")), false, "swallowed, not passed to the browser");
  assert.equal(term.keyFn(key("d")), false);
  await job;
  const during = board.sent().slice(sentBefore);
  // The job itself ends with Ctrl-B + CR; no extra Ctrl-D from the user.
  assert.equal(during.split("\x04").length - 1, 1, "only the job's own Ctrl-D");
});

test("keys pass through to the browser when not connected", () => {
  store.setSerialWriter(null);
  assert.equal(term.keyFn(key("c")), true);
  assert.equal(term.keyFn(key("x", { ctrlKey: false })), true);
});

test("global shortcut: ignored in text inputs, gated during jobs", async () => {
  globalThis.document.activeElement = { tagName: "INPUT" };
  const e1 = key("d");
  docListeners.keydown(e1);
  assert.equal(e1.prevented, undefined, "left alone while typing in a field");
  assert.equal(board.softResets, 0);

  globalThis.document.activeElement = { tagName: "BODY" };
  docListeners.keydown(key("d"));
  await sleep(30);
  assert.equal(board.softResets, 1);

  const job = slowJob();
  await sleep(2);
  docListeners.keydown(key("d"));
  await job;
  await sleep(30);
  assert.equal(board.softResets, 1, "Ctrl-D dropped during the job");
});

test("a failed key write (board gone) doesn't cause an unhandled rejection", async () => {
  let unhandled = null;
  const onUnhandled = (err) => {
    unhandled = err;
  };
  process.on("unhandledRejection", onUnhandled);
  store.setSerialWriter({
    write: () => Promise.reject(new Error("The board was disconnected.")),
    close: async () => {},
  });
  term.dataCb("x");
  term.keyFn(key("c"));
  docListeners.keydown(key("c"));
  await sleep(20);
  process.off("unhandledRejection", onUnhandled);
  assert.equal(unhandled, null);
});

// --- Server data (mpremote via the PTY) -----------------------------------------------

test("server data is written straight away when the line is free", async () => {
  await fakeSocket.handlers["serial-data"]("hello\r");
  assert.equal(board.lines.at(-1), "hello");
});

test("server data waits for a running job, then goes out after it", async () => {
  const job = slowJob();
  await sleep(2);
  const relay = fakeSocket.handlers["serial-data"]("SERVER\r");
  await Promise.all([job, relay]);
  const sent = board.sent();
  assert.ok(sent.indexOf("SERVER") > sent.lastIndexOf("\x02"), "after the job left raw REPL");
  assert.deepEqual(board.executed, [`x='${"j".repeat(400)}'`]);
  assert.equal(board.lines.at(-1), "SERVER");
});

test("several server chunks during a job keep their order", async () => {
  const job = slowJob();
  await sleep(2);
  const relays = ["a", "b", "c", "\r"].map((d) => fakeSocket.handlers["serial-data"](d));
  await Promise.all([job, ...relays]);
  assert.equal(board.lines.at(-1), "abc");
});
