/**
 * Serial Connection Module
 * Handles Web Serial API connection to Pi Pico.
 *
 * Bytes are read straight from port.readable (no pipeTo() pipelines), so:
 * - the raw-REPL code can take bytes undecoded while it negotiates
 *   raw-paste mode (store.setByteTap);
 * - teardown only has to cancel one reader: there are no piped streams
 *   holding locks on the port that would make port.close() fail.
 * Writes go through a small writer that encodes strings and serialises
 * every write, so fire-and-forget callers can't collide on the lock.
 */

import { getSocket } from "../socket/index.js";
import * as store from "../state/store.js";
import { setStatus, termWrite } from "../terminal/output.js";
import {
  feedDetectionData,
  setDetectionUsbInfo,
  startDetection,
} from "../tools/deviceDetect.js";
import { updateToolButtons } from "../ui/status.js";
import { isRawBusy, resetRawReplState } from "./rawRepl.js";
import {
  BOARD_FILTERS,
  rankPortsForReopen,
  serialUnsupportedMessage,
  sleep,
} from "./util.js";

export { sleep };

const DEFAULT_BAUD = 115200;

// The teardown in progress, if any: guards against duplicate cleanup when
// the read loop reports the device lost while a disconnect is underway.
let cleaningUp = null;

/** Settles when the current read loop has exited and released its lock. */
let readLoopDone = null;

/** The baud rate the port was last opened at (for reopen after restart). */
let currentBaud = DEFAULT_BAUD;

/**
 * Set while the board is being restarted on purpose (hard reset,
 * bootloader): its leaving USB is expected, so no "connection lost" alarm.
 */
let restarting = false;

/**
 * Determine whether an error represents an expected loss of the serial device
 * (unplugged, reset, or port closed) rather than a genuine fault.
 * @param {unknown} err
 * @returns {boolean}
 */
function isDeviceLostError(err) {
  if (!err) return false;
  const name = err.name || "";
  const message = err.message || "";
  return (
    name === "NetworkError" ||
    /device has been lost|unknown system error|the device has been closed/i.test(
      message,
    )
  );
}

/**
 * A writer for the port: accepts strings (UTF-8 encoded) or bytes, and
 * runs writes one after another.
 * @param {SerialPort} port
 */
function createPortWriter(port) {
  const encoder = new TextEncoder();
  let chain = Promise.resolve();
  return {
    write(data) {
      const bytes = typeof data === "string" ? encoder.encode(data) : data;
      const next = chain.then(async () => {
        const writable = port.writable;
        if (!writable) throw new Error("The board was disconnected.");
        const writer = writable.getWriter();
        try {
          await writer.write(bytes);
        } finally {
          writer.releaseLock();
        }
      });
      chain = next.catch(() => {});
      return next;
    },
    /** Resolves once every queued write has finished. */
    close() {
      return chain;
    },
  };
}

/**
 * Handle decoded text from the board: device detection, capture, terminal,
 * socket, then wake any raw-REPL waits.
 * @param {string} text
 */
function handleText(text) {
  if (!text) return;
  // Feed detection only until the device has been identified, so later
  // REPL prompts (e.g. during uploads) don't re-announce it.
  if (!store.getDeviceInfo()) {
    feedDetectionData(text);
  }
  // Capture before the silent-mode check so verification works even when
  // the caller hides raw REPL chatter from the user.
  store.appendCapture(text);
  if (!store.isSilentMode()) {
    termWrite(text);
  }
  const socket = getSocket();
  if (socket) {
    socket.emit("serial-data", text);
  }
  store.emitSerialText(text);
}

store.registerTextSink(handleText);

/**
 * Connect to Pico via Web Serial API
 * @param {number} baudRate - Baud rate for serial connection
 * @param {{everyPort?: boolean}} [options] - everyPort lists every serial
 *   port, not just known boards' (for a board whose USB chip isn't listed).
 */
export async function connect(baudRate = DEFAULT_BAUD, { everyPort = false } = {}) {
  if (!navigator.serial) {
    const msg = serialUnsupportedMessage(navigator);
    setStatus("Web Serial unavailable", "error");
    termWrite(`\r\n[Bridge] ${msg}\r\n`);
    return;
  }

  // Step 1: Request a port. Cancelling the picker throws
  // NotFoundError/NotAllowedError — a normal user action, not a fault.
  let port;
  try {
    port = await navigator.serial.requestPort(
      everyPort ? {} : { filters: BOARD_FILTERS },
    );
  } catch (err) {
    if (
      err &&
      (err.name === "NotFoundError" || err.name === "NotAllowedError")
    ) {
      setStatus("Disconnected", "disconnected");
      termWrite(
        "\r\n[Bridge] Connection cancelled — no serial port selected." +
          (everyPort
            ? ""
            : " Board not listed? Tick 'All ports' and try again.") +
          "\r\n",
      );
      return;
    }
    console.error("Port selection error:", err);
    setStatus("Error: " + (err?.message || "Unknown error"), "error");
    termWrite("\r\n[Error] " + (err?.message || "Unknown error") + "\r\n");
    return;
  }

  // Step 2: Open the port and wire up reading and writing.
  try {
    await openPort(port, baudRate);
  } catch (err) {
    console.error("Connection error:", err);
    setStatus("Error: " + (err?.message || "Unknown error"), "error");
    termWrite("\r\n[Error] " + (err?.message || "Unknown error") + "\r\n");
    // Leave no half-open port behind if opening/initialising failed.
    await resetConnectionState({ silent: true });
  }
}

/**
 * Open `port`, start reading, interrupt any running program and start
 * device detection.
 * @param {SerialPort} port
 * @param {number} baudRate
 * @param {{reopened?: boolean}} [options]
 */
async function openPort(port, baudRate, { reopened = false } = {}) {
  const usbInfo = typeof port.getInfo === "function" ? port.getInfo() : null;

  await port.open({ baudRate });
  currentBaud = baudRate;

  // Some boards (ESP32 dev kits) reset or wait unless DTR/RTS are set.
  try {
    await port.setSignals({ dataTerminalReady: true, requestToSend: false });
  } catch {
    /* not every port supports signals */
  }

  resetRawReplState();
  store.setSerialPort(port);
  store.setSerialWriter(createPortWriter(port));
  setStatus("Connected", "connected");
  updateToolButtons(true);

  termWrite(
    reopened
      ? `\r\n[Bridge] Reconnected at ${baudRate} baud\r\n`
      : `\r\n[Bridge] Serial Port Opened at ${baudRate} baud\r\n`,
  );
  termWrite(
    "[Bridge] Detecting device… (probing MicroPython/CircuitPython banner)\r\n",
  );

  store.setKeepReading(true);
  readLoopDone = readLoop(port);

  // Interrupt any running program and make sure we're at the friendly
  // REPL so the banner can be detected.
  const writer = store.getWriter();
  await sleep(200);
  await writer.write("\x03");
  await sleep(100);
  await writer.write("\x03");
  await sleep(100);
  await writer.write("\x02");

  const socket = getSocket();
  if (socket) {
    socket.emit("connected", { baud: baudRate });
  }

  setDetectionUsbInfo(usbInfo);
  startDetection();
}

/**
 * Read bytes until disconnected. Non-fatal errors (framing, break, buffer
 * overrun) replace port.readable with a fresh stream, so reading resumes;
 * a lost device leaves port.readable null and ends the loop.
 * @param {SerialPort} port
 */
async function readLoop(port) {
  const decoder = new TextDecoder();
  let lastError = null;
  // Recoverable errors in a row; a port that errors on every read is
  // treated as lost rather than spun on forever.
  let errorsInRow = 0;

  while (
    store.getState().serial.keepReading &&
    port.readable &&
    errorsInRow < 5
  ) {
    const reader = port.readable.getReader();
    store.setSerialReader(reader);
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        errorsInRow = 0;
        if (!value || value.length === 0) continue;
        const tap = store.getByteTap();
        if (tap) {
          tap(value);
        } else {
          handleText(decoder.decode(value, { stream: true }));
        }
      }
    } catch (err) {
      lastError = err;
      errorsInRow++;
      if (
        store.getState().serial.keepReading &&
        port.readable &&
        !isDeviceLostError(err)
      ) {
        console.warn("Serial read error (continuing):", err);
      }
    } finally {
      try {
        reader.releaseLock();
      } catch {
        /* already released */
      }
      store.setSerialReader(null);
    }
  }

  if (store.getState().serial.keepReading) {
    onDeviceLost(lastError);
  }
}

/**
 * Handle an unexpected loss of the serial device (unplug/reset).
 * @param {unknown} err
 */
function onDeviceLost(err) {
  if (!store.getState().serial.keepReading) return;
  if (restarting) {
    void resetConnectionState({ silent: true });
    return;
  }
  const reason =
    !err || isDeviceLostError(err)
      ? "Device connection lost — please reconnect."
      : "Serial connection closed unexpectedly — please reconnect.";
  void resetConnectionState({ reason });
}

/**
 * Disconnect from Pico (user-initiated).
 */
export async function disconnect() {
  await resetConnectionState();
}

/**
 * Tear down the serial connection and reset all related state/UI.
 *
 * The single cleanup path for user disconnects, failed connects and
 * device loss. Every step is guarded so one failure can't leave the app
 * half-connected.
 *
 * @param {{ silent?: boolean, reason?: string }} [options]
 */
function resetConnectionState(options = {}) {
  // A second caller (device lost during a deliberate restart, say) waits
  // for the teardown already underway rather than returning early.
  if (cleaningUp) return cleaningUp;
  cleaningUp = doResetConnectionState(options).finally(() => {
    cleaningUp = null;
  });
  return cleaningUp;
}

async function doResetConnectionState({ silent = false, reason = "" } = {}) {
  store.setKeepReading(false);
  store.setByteTap(null);
  setDetectionUsbInfo(null);

  // Let queued writes finish (or fail) before closing.
  const writer = store.getWriter();
  store.setSerialWriter(null);
  if (writer) {
    try {
      await Promise.race([writer.close(), sleep(500)]);
    } catch {
      /* device gone */
    }
  }

  // Stop the reader; the loop then exits and releases its lock.
  const reader = store.getReader();
  if (reader) {
    try {
      await reader.cancel();
    } catch {
      /* already released or errored */
    }
  }
  if (readLoopDone) {
    await readLoopDone;
    readLoopDone = null;
  }

  const port = store.getPort();
  if (port) {
    try {
      await port.close();
    } catch (err) {
      console.warn("Serial port close failed:", err);
    }
    store.setSerialPort(null);
  }

  setStatus("Disconnected", "disconnected");
  updateToolButtons(false);

  if (reason) {
    termWrite(`\r\n[Bridge] ${reason}\r\n`);
  } else if (!silent) {
    termWrite("\r\n[Bridge] Disconnected\r\n");
  }

  store.clearDeviceInfo();

  // Clear the Device Files panel - its listing describes a device that
  // is no longer connected. Dynamic import avoids a static import cycle.
  try {
    const { clearSyncStatus } = await import("../tools/syncStatus.js");
    clearSyncStatus();
  } catch {
    /* panel module optional */
  }

  const socket = getSocket();
  if (socket) {
    socket.emit("disconnected");
  }
}

/**
 * Mark the start of a deliberate restart (hard reset, bootloader): the
 * board leaving USB is then expected and not reported as a fault.
 * @returns {{port: SerialPort|null, baudRate: number}} What to reopen.
 */
export function beginRestart() {
  restarting = true;
  return { port: store.getPort(), baudRate: currentBaud };
}

/**
 * Close our side of a deliberately restarted connection (if the board
 * hasn't already dropped it) and clear the restart flag.
 */
export async function finishRestart() {
  try {
    await resetConnectionState({ silent: true });
  } finally {
    restarting = false;
  }
}

/**
 * Reopen a board that just restarted and came back on USB. Polls the
 * ports this page is allowed to use, preferring the same port, then the
 * same USB ids, then any other known board.
 * @param {SerialPort|null} previous - The port the board was on.
 * @param {number} baudRate
 * @param {number} [timeoutMs]
 * @returns {Promise<boolean>} true if a board was reopened.
 */
export async function reconnectAfterRestart(
  previous,
  baudRate = currentBaud,
  timeoutMs = 10_000,
) {
  if (!navigator.serial) return false;
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    await sleep(500);
    if (store.getPort()) return true; // user reconnected by hand
    const ports = rankPortsForReopen(
      await navigator.serial.getPorts(),
      previous,
    );
    for (const port of ports) {
      try {
        await openPort(port, baudRate, { reopened: true });
        return true;
      } catch {
        // Still enumerating, or open in another tab; tidy up and retry.
        if (store.getPort()) {
          await resetConnectionState({ silent: true });
        } else {
          try {
            await port.close();
          } catch {
            /* not open */
          }
        }
      }
    }
  }
  return false;
}

/**
 * Restart a board that isn't running MicroPython (a C/C++ or Arduino
 * program, CircuitPython) into its UF2 bootloader: the "1200 baud touch".
 * The Pico SDK and Arduino cores reboot to the bootloader when the port is
 * opened at 1200 baud. Our connection closes.
 */
export async function touchBootloader() {
  const { port } = beginRestart();
  try {
    await finishRestart();
    if (!port) throw new Error("Not connected");
    await port.open({ baudRate: 1200 });
    await sleep(100);
    await port.close();
  } finally {
    restarting = false;
  }
}

/**
 * Send data to Pico (the serial input box). Held off while a raw-REPL job
 * owns the line, as typing into it would corrupt the code being sent.
 * @param {string} data - Data to send
 */
export async function sendData(data) {
  const writer = store.getWriter();
  if (!writer) return;
  if (isRawBusy()) {
    termWrite("\r\n[Bridge] Busy talking to the board — try again in a moment.\r\n");
    return;
  }
  try {
    await writer.write(data);
  } catch (err) {
    console.error("Write error:", err);
    termWrite("\r\n[Error] Write error: " + err.message + "\r\n");
  }
}

/**
 * Change baud rate (reconnect with new rate)
 * @param {number} newBaud - New baud rate
 */
export async function changeBaudRate(newBaud) {
  const port = store.getPort();
  if (!port) return;

  termWrite(`\r\n[Bridge] Changing baud rate to ${newBaud}...\r\n`);

  await resetConnectionState({ silent: true });

  try {
    await openPort(port, newBaud);
    termWrite(`[Bridge] Baud rate changed to ${newBaud}\r\n`);
  } catch (err) {
    console.error("Failed to change baud rate:", err);
    termWrite(`[Error] Failed to change baud rate: ${err.message}\r\n`);
    await resetConnectionState({ silent: true });
  }
}
