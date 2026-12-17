/**
 * What the stubbed UI modules were asked to do, for assertions.
 * Shared by every stub (same module URL, same instance).
 */
export const record = {
  term: [],
  status: [],
  toolButtons: [],
  detectionFed: [],
  detectionStarts: 0,
  usbInfo: [],
  syncCleared: 0,
  socketEmits: [],
  socket: null,
  terminal: null,
};

/** Everything written to the terminal so far, as one string. */
export function termText() {
  return record.term.join("");
}

export function resetRecord() {
  record.term.length = 0;
  record.status.length = 0;
  record.toolButtons.length = 0;
  record.detectionFed.length = 0;
  record.detectionStarts = 0;
  record.usbInfo.length = 0;
  record.syncCleared = 0;
  record.socketEmits.length = 0;
  record.socket = {
    emit: (event, data) => record.socketEmits.push([event, data]),
  };
}
resetRecord();
