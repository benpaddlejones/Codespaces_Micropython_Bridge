/**
 * Port Manager
 * Handles port conflicts and ensures the server can always bind to its port.
 */

const net = require("net");
const { exec } = require("child_process");
const util = require("util");

const execAsync = util.promisify(exec);

// Default port
const DEFAULT_PORT = 3000;

/**
 * Check if a port is available
 */
function isPortAvailable(port) {
  return new Promise((resolve) => {
    const server = net.createServer();

    server.once("error", (err) => {
      if (err.code === "EADDRINUSE") {
        resolve(false);
      } else {
        resolve(false);
      }
    });

    server.once("listening", () => {
      server.close();
      resolve(true);
    });

    server.listen(port, "0.0.0.0");
  });
}

/**
 * Whether a process command line looks like this bridge's server.
 * Mirrors the check the VS Code extension performs before killing a PID,
 * so neither side ever kills an unrelated process that shares the port.
 *
 * @param {string} cmdline - Full process command line (`ps -o args=`)
 * @returns {boolean}
 */
function isBridgeCommand(cmdline) {
  return /(^|[\s/\\])server\.js(\s|$)/.test(String(cmdline || ""));
}

/**
 * Read a process's full command line.
 *
 * @param {number} pid
 * @returns {Promise<string>} Command line, or "" if it cannot be read.
 */
async function getProcessCommand(pid) {
  try {
    const { stdout } = await execAsync(
      `ps -p ${Number(pid)} -o args= 2>/dev/null || true`
    );
    return stdout.trim();
  } catch (_error) {
    return "";
  }
}

/**
 * Find the processes LISTENING on a port. Processes that merely hold a
 * client connection to the port (browsers, the VS Code port forwarder,
 * health pollers) are deliberately excluded.
 *
 * @param {number|string} port
 * @returns {Promise<number[]>} PIDs of listeners.
 */
async function findProcessOnPort(port) {
  const portNum = Number(port);
  if (!Number.isInteger(portNum) || portNum <= 0 || portNum > 65535) {
    return [];
  }
  try {
    // Try lsof first (Linux/Mac)
    const { stdout } = await execAsync(
      `lsof -nP -iTCP:${portNum} -sTCP:LISTEN -t 2>/dev/null || true`
    );
    const pids = stdout.trim().split("\n").filter(Boolean);
    return pids.map((pid) => parseInt(pid, 10)).filter((pid) => !isNaN(pid));
  } catch (error) {
    console.log(
      `[portManager] Could not find process on port ${port}:`,
      error.message
    );
    return [];
  }
}

/**
 * Kill stale bridge servers listening on a port. Listeners that are not a
 * bridge `server.js` are left alone.
 *
 * @param {number|string} port
 * @returns {Promise<boolean>} false if an unrelated process holds the port
 *   (so the caller should fall back to another port), true otherwise.
 */
async function killProcessOnPort(port) {
  const pids = await findProcessOnPort(port);

  if (pids.length === 0) {
    console.log(`[portManager] No process found on port ${port}`);
    return true;
  }

  // Don't kill ourselves!
  const ourPid = process.pid;
  const candidates = pids.filter((pid) => pid !== ourPid);

  if (candidates.length === 0) {
    console.log(`[portManager] Only our process is using port ${port}`);
    return true;
  }

  // Only kill processes that are verifiably a stale bridge server.
  const otherPids = [];
  let foreignHolder = false;
  for (const pid of candidates) {
    const cmdline = await getProcessCommand(pid);
    if (isBridgeCommand(cmdline)) {
      otherPids.push(pid);
    } else {
      foreignHolder = true;
      console.log(
        `[portManager] Port ${port} held by unrelated process ` +
          `(PID ${pid}: ${cmdline || "unknown"}) - not killing`
      );
    }
  }

  if (otherPids.length === 0) {
    return !foreignHolder;
  }

  console.log(
    `[portManager] Killing processes on port ${port}: ${otherPids.join(", ")}`
  );

  for (const pid of otherPids) {
    try {
      // Send SIGTERM first (graceful)
      process.kill(pid, "SIGTERM");
      console.log(`[portManager] Sent SIGTERM to PID ${pid}`);
    } catch (error) {
      if (error.code === "ESRCH") {
        console.log(`[portManager] PID ${pid} already dead`);
      } else {
        console.error(
          `[portManager] Failed to kill PID ${pid}:`,
          error.message
        );
      }
    }
  }

  // Wait a bit for processes to die
  await new Promise((resolve) => setTimeout(resolve, 1000));

  // Check if port is now free
  const stillBlocked = await findProcessOnPort(port);
  const stillOther = stillBlocked.filter((pid) => otherPids.includes(pid));

  if (stillOther.length > 0) {
    console.log(`[portManager] Processes still on port, sending SIGKILL...`);
    for (const pid of stillOther) {
      try {
        process.kill(pid, "SIGKILL");
      } catch (error) {
        // Ignore
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }

  return !foreignHolder;
}

/**
 * Wait for port to become available with retry
 */
async function waitForPort(port, options = {}) {
  const { maxAttempts = 10, retryDelay = 1000, forceKill = true } = options;

  console.log(`[portManager] Waiting for port ${port} to become available...`);

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const available = await isPortAvailable(port);

    if (available) {
      console.log(`[portManager] Port ${port} is available`);
      return true;
    }

    console.log(
      `[portManager] Port ${port} in use (attempt ${attempt}/${maxAttempts})`
    );

    // On first attempt with forceKill, try to kill the process
    if (attempt === 1 && forceKill) {
      await killProcessOnPort(port);
    }

    if (attempt < maxAttempts) {
      await new Promise((resolve) => setTimeout(resolve, retryDelay));
    }
  }

  console.error(
    `[portManager] Port ${port} still not available after ${maxAttempts} attempts`
  );
  return false;
}

/**
 * Get an available port, starting from the preferred port
 */
async function getAvailablePort(preferredPort = DEFAULT_PORT, maxOffset = 10) {
  // Coerce: a port from the environment is a string, and "3000" + 1 is
  // "30001", not 3001.
  preferredPort = Number(preferredPort);
  for (let offset = 0; offset <= maxOffset; offset++) {
    const port = preferredPort + offset;
    const available = await isPortAvailable(port);
    if (available) {
      if (offset > 0) {
        console.log(
          `[portManager] Preferred port ${preferredPort} unavailable, using ${port}`
        );
      }
      return port;
    }
  }

  throw new Error(
    `No available ports found in range ${preferredPort}-${
      preferredPort + maxOffset
    }`
  );
}

/**
 * Ensure a specific port is available (will kill conflicting processes)
 */
async function ensurePortAvailable(port, options = {}) {
  const available = await isPortAvailable(port);

  if (available) {
    return true;
  }

  console.log(
    `[portManager] Port ${port} is not available, attempting to free it...`
  );

  if (options.forceKill !== false) {
    await killProcessOnPort(port);
    await new Promise((resolve) => setTimeout(resolve, 500));
  }

  return await isPortAvailable(port);
}

module.exports = {
  isPortAvailable,
  isBridgeCommand,
  findProcessOnPort,
  killProcessOnPort,
  waitForPort,
  getAvailablePort,
  ensurePortAvailable,
  DEFAULT_PORT,
};
