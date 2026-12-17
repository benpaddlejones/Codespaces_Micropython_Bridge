/**
 * Pico Control Module
 * Handles device control operations (stop, reset, bootloader).
 */

import * as store from "../state/store.js";
import { termWrite } from "../terminal/output.js";
import {
  sendInterrupt,
  sendSoftReset,
  sendHardReset,
  enterBootloader as rawEnterBootloader,
} from "../serial/rawRepl.js";
import {
  beginRestart,
  finishRestart,
  reconnectAfterRestart,
  touchBootloader,
} from "../serial/connection.js";
import { sleep } from "../serial/util.js";

/**
 * Stop running code (Ctrl+C) - Returns to REPL
 */
export async function stopCode() {
  if (!store.isConnected()) {
    termWrite("\r\n[Bridge] Please connect to Pico first\r\n");
    return;
  }

  try {
    await sendInterrupt();
    termWrite("\r\n[Bridge] ✓ Stop signal sent\r\n");
  } catch (err) {
    termWrite(`[Error] ${err.message}\r\n`);
  }
}

/**
 * Soft reset Pico (Ctrl+D in normal REPL) - Restarts and runs main.py
 */
export async function softReset() {
  if (!store.isConnected()) {
    termWrite("\r\n[Bridge] Please connect to Pico first\r\n");
    return;
  }

  termWrite("\r\n[Bridge] Soft resetting Pico...\r\n");

  try {
    await sendSoftReset();
    termWrite("[Bridge] ✓ Soft reset sent\r\n");
  } catch (err) {
    termWrite(`[Error] ${err.message}\r\n`);
  }
}

/**
 * Hard reset - trigger machine.reset() - Full reboot, USB disconnects.
 * The board is then reopened automatically when it comes back on USB.
 */
export async function hardReset() {
  if (!store.isConnected()) {
    termWrite("\r\n[Bridge] Please connect to Pico first\r\n");
    return;
  }

  termWrite("\r\n[Bridge] Hard resetting Pico...\r\n");

  const { port, baudRate } = beginRestart();
  try {
    await sendHardReset();
    // Give the line time to reach the board before we close our side.
    await sleep(300);
  } catch (err) {
    termWrite(`[Error] ${err.message}\r\n`);
  }
  await finishRestart();

  termWrite("[Bridge] Pico is rebooting — waiting for it to come back...\r\n");
  const ok = await reconnectAfterRestart(port, baudRate);
  if (!ok) {
    termWrite(
      "[Bridge] The board didn't come back within 10 s — press Connect Pico.\r\n",
    );
  }
}

/**
 * Bootloader mode - Enter UF2 mode for firmware updates.
 * MicroPython boards get machine.bootloader(); anything else (a C/C++ or
 * Arduino program, CircuitPython, an undetected board) gets the 1200 baud
 * touch, which the Pico SDK and Arduino cores answer by rebooting into the
 * bootloader.
 */
export async function enterBootloader() {
  if (!store.isConnected()) {
    termWrite("\r\n[Bridge] Please connect to Pico first\r\n");
    return;
  }

  if (
    !confirm(
      "⚠️ This will enter bootloader (UF2) mode for firmware updates.\n\n" +
        "The Pico will appear as a USB drive.\n" +
        "You'll need to reconnect after.\n\n" +
        "Continue?"
    )
  ) {
    termWrite("\r\n[Bridge] Bootloader cancelled\r\n");
    return;
  }

  termWrite("\r\n[Bridge] Entering bootloader mode...\r\n");

  const isMicroPython = store.getDeviceInfo()?.variant === "micropython";
  try {
    if (isMicroPython) {
      beginRestart();
      try {
        await rawEnterBootloader();
        await sleep(300);
      } finally {
        await finishRestart();
      }
    } else {
      termWrite(
        "[Bridge] MicroPython not detected — using the 1200 baud reset.\r\n",
      );
      await touchBootloader();
    }
    termWrite(
      "[Bridge] ✓ Pico should appear as a USB drive (RPI-RP2 or RP2350)\r\n",
    );
    termWrite("[Bridge] Drag .uf2 firmware file to update\r\n");
  } catch (err) {
    termWrite(`[Error] ${err.message}\r\n`);
  }
}
