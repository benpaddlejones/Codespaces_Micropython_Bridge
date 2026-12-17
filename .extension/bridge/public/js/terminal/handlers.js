/**
 * Terminal Keyboard Handlers
 * Handles keyboard input for terminal and global shortcuts.
 */

import { isRawBusy } from "../serial/rawRepl.js";
import * as store from "../state/store.js";
import { getTerminal } from "./setup.js";

/**
 * Send typed keys to the board. While a raw-REPL job (upload, sync, scan)
 * owns the line, keys would be pasted into the code being sent, so they
 * are dropped — except Ctrl-C, which still stops the job's program.
 * @param {string} data
 * @returns {boolean} true if a board is connected (the key was handled).
 */
function sendKeys(data) {
  const writer = store.getWriter();
  if (!writer) return false;
  if (isRawBusy() && data !== "\x03") return true;
  writer.write(data).catch(() => {
    /* device gone: the read loop reports it */
  });
  return true;
}

/**
 * Setup terminal keyboard handlers
 */
export function setupKeyboardHandlers() {
  const term = getTerminal();
  if (!term) return;

  // Terminal data input (direct typing)
  term.onData((data) => {
    sendKeys(data);
  });

  // Capture Ctrl+C, Ctrl+B, Ctrl+D, Ctrl+A before the browser does
  const ctrlKeys = { c: "\x03", b: "\x02", d: "\x04", a: "\x01" };
  term.attachCustomKeyEventHandler((event) => {
    if (
      event.type === "keydown" &&
      event.ctrlKey &&
      !event.shiftKey &&
      !event.altKey
    ) {
      const code = ctrlKeys[event.key.toLowerCase()];
      if (code && sendKeys(code)) {
        return false; // Prevent default and stop propagation
      }
    }
    return true; // Let other keys pass through
  });

  // Setup global keyboard handler
  setupGlobalKeyboardHandler();
}

/**
 * Setup global keyboard handler as fallback when terminal doesn't have focus
 */
function setupGlobalKeyboardHandler() {
  const ctrlKeys = { c: "\x03", b: "\x02", d: "\x04" };
  document.addEventListener("keydown", (event) => {
    // Only if Pico is connected and Ctrl is pressed
    if (
      !store.getWriter() ||
      !event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }

    // Check if focus is on an input element - if so, don't intercept
    if (
      document.activeElement.tagName === "INPUT" ||
      document.activeElement.tagName === "TEXTAREA"
    ) {
      return;
    }

    const code = ctrlKeys[event.key.toLowerCase()];
    if (code) {
      event.preventDefault();
      sendKeys(code);
    }
  });
}
