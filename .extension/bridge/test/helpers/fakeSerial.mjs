/**
 * A fake Web Serial API (navigator.serial + SerialPort) built on real
 * Web Streams, so locking rules match the browser: getWriter() on a
 * locked stream throws, and close() rejects while a stream is locked.
 */

import { createFakeBoard } from "./fakeBoard.mjs";

let nextId = 1;

export class FakePort {
  /**
   * @param {object} [opts]
   * @param {number} [opts.vendorId]
   * @param {number} [opts.productId]
   * @param {object} [opts.board] - options for the fake board behind it
   * @param {boolean} [opts.signalsThrow] - setSignals() rejects
   * @param {number} [opts.failOpens] - how many open() calls fail first
   */
  constructor({
    vendorId = 0x2e8a,
    productId = 0x0005,
    board = {},
    signalsThrow = false,
    failOpens = 0,
  } = {}) {
    this.id = nextId++;
    this.info = { usbVendorId: vendorId, usbProductId: productId };
    this.readable = null;
    this.writable = null;
    this.isOpen = false;
    this.opens = []; // options passed to every open()
    this.closes = 0;
    this.signals = [];
    this.signalsThrow = signalsThrow;
    this.failOpens = failOpens;
    this.unplugged = false;
    this.writeDelayMs = 0;
    this.boardOptions = board;
    this.board = createFakeBoard({
      ...board,
      deliver: (bytes) => this.push(bytes),
    });
  }

  getInfo() {
    return { ...this.info };
  }

  async open(options) {
    this.opens.push(options);
    if (this.unplugged) throw new DOMException("Device lost", "NetworkError");
    if (this.failOpens > 0) {
      this.failOpens--;
      throw new DOMException("Failed to open serial port.", "NetworkError");
    }
    if (this.isOpen) {
      throw new DOMException("The port is already open.", "InvalidStateError");
    }
    this.isOpen = true;
    this.baudRate = options.baudRate;
    this._makeReadable();
    const port = this;
    this.writable = new WritableStream({
      async write(chunk) {
        if (port.writeDelayMs) {
          await new Promise((r) => setTimeout(r, port.writeDelayMs));
        }
        if (port.unplugged) {
          throw new DOMException("The device has been lost.", "NetworkError");
        }
        port.board.receive(chunk);
      },
    });
  }

  _makeReadable() {
    this.readable = new ReadableStream({
      start: (controller) => {
        this.controller = controller;
      },
    });
  }

  /** Bytes from the board to the host. */
  push(bytes) {
    if (!this.isOpen || !this.controller) return;
    try {
      this.controller.enqueue(bytes);
    } catch {
      /* stream closed or errored */
    }
  }

  async setSignals(signals) {
    if (this.signalsThrow) throw new DOMException("Not supported", "NotSupportedError");
    this.signals.push(signals);
  }

  async close() {
    if (!this.isOpen) {
      throw new DOMException("The port is already closed.", "InvalidStateError");
    }
    if (this.readable?.locked || this.writable?.locked) {
      throw new TypeError("Cannot cancel a locked stream");
    }
    this.closes++;
    this.isOpen = false;
    this.readable = null;
    this.writable = null;
    this.controller = null;
  }

  /**
   * A recoverable read error (framing, break, overrun): the current
   * readable errors and a fresh one replaces it, as Chrome does.
   */
  recoverableError(name = "BreakError") {
    const c = this.controller;
    this._makeReadable();
    c.error(new DOMException("Break received", name));
  }

  /** Errors the readable and replaces it, but the new one errors too. */
  brokenForever() {
    this.alwaysError = true;
    const errorAgain = () => {
      if (!this.isOpen || !this.alwaysError) return;
      const c = this.controller;
      this._makeReadable();
      c.error(new DOMException("Framing error", "FramingError"));
      setTimeout(errorAgain, 2);
    };
    errorAgain();
  }

  /** The device leaves USB: streams error, port becomes unusable. */
  unplug() {
    this.unplugged = true;
    const c = this.controller;
    this.readable = null;
    this.writable = null;
    this.isOpen = false;
    this.controller = null;
    c?.error(new DOMException("The device has been lost.", "NetworkError"));
  }
}

/**
 * Install a fake navigator with serial support.
 * @returns {{serial: object, ports: FakePort[], requests: object[], nextPick: Function}}
 */
export function installFakeSerial({ userAgent = "Mozilla/5.0 (X11; Linux) Chrome/130" } = {}) {
  const env = {
    ports: [], // ports this page is allowed to use (getPorts)
    requests: [], // options passed to requestPort
    pick: null, // () => FakePort | throws
  };
  env.serial = {
    async requestPort(options) {
      env.requests.push(options);
      if (!env.pick) throw new DOMException("No port selected by the user.", "NotFoundError");
      const port = env.pick(options);
      if (!env.ports.includes(port)) env.ports.push(port);
      return port;
    },
    async getPorts() {
      return env.ports.filter((p) => !p.unplugged);
    },
  };
  Object.defineProperty(globalThis, "navigator", {
    value: { userAgent, maxTouchPoints: 0, serial: env.serial },
    configurable: true,
    writable: true,
  });
  return env;
}

/** Install a navigator without Web Serial. */
export function installNoSerial(userAgent, maxTouchPoints = 0) {
  Object.defineProperty(globalThis, "navigator", {
    value: { userAgent, maxTouchPoints },
    configurable: true,
    writable: true,
  });
}
