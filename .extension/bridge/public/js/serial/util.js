/**
 * Serial helpers with no DOM or socket dependencies, so the raw-REPL
 * protocol code that uses them can run under Node's test runner.
 */

/**
 * Resolve after `ms` milliseconds.
 * @param {number} ms
 * @returns {Promise<void>}
 */
export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * USB vendor ids offered in the port picker: Raspberry Pi (Pico), Espressif,
 * Silicon Labs and WCH USB-serial bridges (ESP32 dev kits), Arm DAPLink
 * (micro:bit), Arduino and Adafruit. Anything else needs "All ports".
 */
export const BOARD_FILTERS = [
  { usbVendorId: 0x2e8a },
  { usbVendorId: 0x303a },
  { usbVendorId: 0x10c4 },
  { usbVendorId: 0x1a86 },
  { usbVendorId: 0x0d28 },
  { usbVendorId: 0x2341 },
  { usbVendorId: 0x239a },
];

/**
 * Whether a USB vendor id belongs to one of the known board makers.
 * @param {number|undefined} vendorId
 * @returns {boolean}
 */
export function isKnownBoardVendor(vendorId) {
  return (
    vendorId !== undefined &&
    BOARD_FILTERS.some((f) => f.usbVendorId === vendorId)
  );
}

/**
 * Order ports for reopening a board that just restarted: the same port
 * object first, then ports with the same USB vendor/product ids, then any
 * other known board. Unknown devices are dropped so a stray USB-serial
 * adapter the page was once allowed is never picked up instead.
 *
 * @param {Array<{getInfo(): {usbVendorId?: number, usbProductId?: number}}>} ports
 * @param {object|null} previous - The port the board was on.
 * @returns {Array} Candidate ports, best first.
 */
export function rankPortsForReopen(ports, previous) {
  const was = previous?.getInfo?.();
  const rank = (port) => {
    if (port === previous) return 0;
    const info = port.getInfo();
    if (
      was &&
      info.usbVendorId === was.usbVendorId &&
      info.usbProductId === was.usbProductId
    ) {
      return 1;
    }
    return 2;
  };
  return ports
    .filter(
      (p) => rank(p) < 2 || isKnownBoardVendor(p.getInfo().usbVendorId),
    )
    .sort((a, b) => rank(a) - rank(b));
}

/**
 * Whether this is an iPad or iPhone, where Web Serial never exists in any
 * browser. An iPad can report itself as a Mac; touch points tell it apart.
 * @param {{userAgent: string, maxTouchPoints?: number}} nav
 * @returns {boolean}
 */
export function isAppleTouch(nav) {
  if (!nav) return false;
  return (
    /iPad|iPhone|iPod/.test(nav.userAgent) ||
    (/Macintosh/.test(nav.userAgent) && (nav.maxTouchPoints || 0) > 1)
  );
}

/**
 * What to say when this browser has no Web Serial.
 * @param {{userAgent: string, maxTouchPoints?: number}} nav
 * @returns {string}
 */
export function serialUnsupportedMessage(nav) {
  return isAppleTouch(nav)
    ? "Web Serial isn't available on iPad or iPhone, so a board can't be " +
        "connected here. Open this page in Chrome or Edge on a computer."
    : "This browser doesn't have Web Serial, so it can't connect to a board. " +
        "Use Chrome, Edge or Opera on a computer.";
}
