/**
 * Centralized State Store
 * Manages all application state and provides subscription-based updates.
 */

// State structure
const state = {
  // Serial connection state
  serial: {
    port: null,
    reader: null,
    writer: null,
    connected: false,
    keepReading: false,
  },

  // Server/socket state
  server: {
    connected: false,
  },

  // Project detection state
  project: {
    detected: false,
    root: null, // Relative path to project root from workspace
  },

  // Device detection state
  device: {
    info: null, // { board, variant, name, version, buildDate }
    detected: false,
  },

  // UI state
  ui: {
    silentMode: false,
    showTimestamp: false,
    lastCharWasNewline: true,
  },

  // Plotter state
  plotter: {
    enabled: false,
    frozen: false,
    fullscreen: false,
    autoScale: true,
    data: {},
    lineBuffer: "",
    maxPoints: 500,
    labels: null, // Store header labels from first line (Arduino Serial Plotter style)
  },

  // Log buffer for download
  logBuffer: "",
};

// Subscribers for state changes
const subscribers = new Map();

/**
 * Get current state (readonly copy)
 */
export function getState() {
  return { ...state };
}

/**
 * Get specific state section
 */
export function getSection(section) {
  return state[section] ? { ...state[section] } : null;
}

/**
 * Update state section
 */
export function updateState(section, updates) {
  if (state[section]) {
    state[section] = { ...state[section], ...updates };
    notifySubscribers(section);
  }
}

/**
 * Set specific state value
 */
export function setState(section, key, value) {
  if (state[section]) {
    state[section][key] = value;
    notifySubscribers(section);
  }
}

/**
 * Subscribe to state changes
 * @param {string} section - State section to watch ('serial', 'plotter', etc.)
 * @param {function} callback - Called with new state when it changes
 * @returns {function} Unsubscribe function
 */
export function subscribe(section, callback) {
  if (!subscribers.has(section)) {
    subscribers.set(section, new Set());
  }
  subscribers.get(section).add(callback);

  // Return unsubscribe function
  return () => {
    subscribers.get(section).delete(callback);
  };
}

/**
 * Notify subscribers of state change
 */
function notifySubscribers(section) {
  const sectionSubscribers = subscribers.get(section);
  if (sectionSubscribers) {
    const sectionState = { ...state[section] };
    sectionSubscribers.forEach((callback) => callback(sectionState));
  }
}

// === Serial State Helpers ===

export function setSerialPort(port) {
  state.serial.port = port;
  state.serial.connected = port !== null;
  notifySubscribers("serial");
}

export function setSerialWriter(writer) {
  state.serial.writer = writer;
  notifySubscribers("serial");
}

export function setSerialReader(reader) {
  state.serial.reader = reader;
  notifySubscribers("serial");
}

export function setKeepReading(keepReading) {
  state.serial.keepReading = keepReading;
  notifySubscribers("serial");
}

export function isConnected() {
  return state.serial.connected && state.serial.writer !== null;
}

export function getWriter() {
  return state.serial.writer;
}

export function getReader() {
  return state.serial.reader;
}

export function getPort() {
  return state.serial.port;
}

// === Server State Helpers ===

export function setServerConnected(connected) {
  state.server.connected = connected;
  notifySubscribers("server");
}

export function isServerConnected() {
  return state.server.connected;
}

// === Project State Helpers ===

export function setProjectDetected(detected) {
  state.project.detected = detected;
  notifySubscribers("project");
}

export function isProjectDetected() {
  return state.project.detected;
}

export function setProjectRoot(root) {
  state.project.root = root;
  notifySubscribers("project");
}

export function getProjectRoot() {
  return state.project.root;
}

// === Device State Helpers ===

export function setDeviceInfo(info) {
  state.device.info = info;
  state.device.detected = info !== null;
  notifySubscribers("device");
}

export function getDeviceInfo() {
  return state.device.info;
}

export function isDeviceDetected() {
  return state.device.detected;
}

export function clearDeviceInfo() {
  state.device.info = null;
  state.device.detected = false;
  notifySubscribers("device");
}

// === UI State Helpers ===

export function setSilentMode(silent) {
  state.ui.silentMode = silent;
}

export function isSilentMode() {
  return state.ui.silentMode;
}

// --- Serial capture (for upload verification, etc.) ----------------------
// When capturing is enabled, the serial read loop appends every received
// chunk to an internal buffer so a caller can later inspect what the
// device printed in response to a known command. Independent of silentMode
// so callers can choose to also hide the captured output from the user.
let _captureActive = false;
let _captureBuffer = "";
export function startCapture() {
  _captureBuffer = "";
  _captureActive = true;
}
export function isCapturing() {
  return _captureActive;
}
export function appendCapture(chunk) {
  if (_captureActive) _captureBuffer += chunk;
}
/**
 * Read the current capture buffer WITHOUT clearing it. Used by polling
 * code (e.g. marker-based upload completion) that needs to inspect the
 * buffer repeatedly without disturbing other readers.
 */
export function peekCapture() {
  return _captureBuffer;
}
export function stopCaptureAndGet() {
  _captureActive = false;
  const out = _captureBuffer;
  _captureBuffer = "";
  return out;
}

// --- Serial text listeners -----------------------------------------------
// Called after each decoded chunk has been handled (captured, shown), so a
// raw-REPL wait can wake the moment its marker arrives instead of polling.
const _textListeners = new Set();
/**
 * @param {(text: string) => void} fn
 * @returns {() => void} Unsubscribe.
 */
export function onSerialText(fn) {
  _textListeners.add(fn);
  return () => _textListeners.delete(fn);
}
export function emitSerialText(text) {
  for (const fn of [..._textListeners]) fn(text);
}

// --- Text sink -----------------------------------------------------------
// The connection registers how incoming text is handled (detection,
// capture, terminal, socket). The raw-REPL code uses it to hand back bytes
// it collected in binary form, as if they had just arrived.
let _textSink = null;
export function registerTextSink(fn) {
  _textSink = fn;
}
export function pushSerialText(text) {
  if (_textSink) _textSink(text);
  else {
    appendCapture(text);
    emitSerialText(text);
  }
}

// --- Byte tap ------------------------------------------------------------
// While set, incoming bytes go here undecoded (raw-paste negotiation sends
// binary window sizes that a text decoder would mangle).
let _byteTap = null;
export function setByteTap(fn) {
  _byteTap = fn;
}
export function getByteTap() {
  return _byteTap;
}

export function setShowTimestamp(show) {
  state.ui.showTimestamp = show;
}

export function isShowTimestamp() {
  return state.ui.showTimestamp;
}

export function setLastCharWasNewline(value) {
  state.ui.lastCharWasNewline = value;
}

export function getLastCharWasNewline() {
  return state.ui.lastCharWasNewline;
}

// === Log Buffer Helpers ===

export function appendToLogBuffer(text) {
  state.logBuffer += text;
}

export function getLogBuffer() {
  return state.logBuffer;
}

export function clearLogBuffer() {
  state.logBuffer = "";
}

// === Plotter State Helpers ===

export function getPlotterState() {
  return { ...state.plotter };
}

export function setPlotterEnabled(enabled) {
  state.plotter.enabled = enabled;
  notifySubscribers("plotter");
}

export function isPlotterEnabled() {
  return state.plotter.enabled;
}

export function setPlotterFrozen(frozen) {
  state.plotter.frozen = frozen;
  notifySubscribers("plotter");
}

export function isPlotterFrozen() {
  return state.plotter.frozen;
}

export function setPlotterFullscreen(fullscreen) {
  state.plotter.fullscreen = fullscreen;
  notifySubscribers("plotter");
}

export function isPlotterFullscreen() {
  return state.plotter.fullscreen;
}

export function setPlotterAutoScale(autoScale) {
  state.plotter.autoScale = autoScale;
  notifySubscribers("plotter");
}

export function getPlotterData() {
  return state.plotter.data;
}

export function setPlotterData(data) {
  state.plotter.data = data;
}

export function addPlotterValue(label, value) {
  if (!state.plotter.data[label]) {
    state.plotter.data[label] = [];
  }
  state.plotter.data[label].push(value);

  // Limit data points
  if (state.plotter.data[label].length > state.plotter.maxPoints) {
    state.plotter.data[label].shift();
  }
}
export function clearPlotterData() {
  state.plotter.data = {};
  state.plotter.lineBuffer = "";
  state.plotter.labels = null; // Clear labels when clearing data
  notifySubscribers("plotter");
}

export function getPlotterLineBuffer() {
  return state.plotter.lineBuffer;
}

export function setPlotterLineBuffer(buffer) {
  state.plotter.lineBuffer = buffer;
}

export function getPlotterMaxPoints() {
  return state.plotter.maxPoints;
}

export function getPlotterLabels() {
  return state.plotter.labels;
}

export function setPlotterLabels(labels) {
  state.plotter.labels = labels;
}
