import { ChildProcessWithoutNullStreams, spawn } from "child_process";
import * as path from "path";
import * as vscode from "vscode";
import { Logger, resolvePythonExecutableOrWarn, resolveUri } from "../utils";
import {
  encodeCommandLine,
  initialCommandsJson,
  PanelCommand,
  parsePanelCommand,
  rememberOverride,
} from "./panelCommands";
import { EmulatorWebview } from "./webviewProvider";

// Re-export Pylance configuration functions
export { configurePylanceForMock, removePylanceConfig } from "./pylanceConfig";

/**
 * Message received from the emulator webview panel.
 *
 * Used to communicate user interactions (play, stop, board change)
 * and bidirectional hardware simulation data (I2C, ADC) between
 * the webview and the extension host.
 */
interface PanelMessage {
  /** The message type (e.g. 'play', 'stop', 'board_change', 'adc_set_value') */
  type: string;
  /** The board identifier, used with 'board_change' messages */
  board?: string;
  /** Raw data bytes, used with I2C read/write messages */
  data?: number[];
  /** Pin identifier, used with ADC messages */
  pin?: string;
  /** Numeric value, used with ADC override messages */
  value?: number;
}

const EVENT_PREFIX = "__EMU__";

/**
 * Manages the MicroPython emulator functionality.
 *
 * This class handles:
 * - Running Python scripts through the mock MicroPython environment
 * - Communication between the emulator process and webview
 * - Process lifecycle (start, stop, restart)
 * - Parsing emulator events from stdout
 *
 * The emulator allows testing MicroPython code without physical hardware
 * by using Python mock modules that simulate hardware behavior.
 */
export class EmulatorManager {
  private webview: EmulatorWebview;
  private process: ChildProcessWithoutNullStreams | undefined;
  private stdoutBuffer = "";
  private lastScriptPath: string | undefined;
  /** ADC / I2C overrides set in the panel; they outlive any single run. */
  private readonly overrides = new Map<string, PanelCommand>();

  /**
   * Create a new EmulatorManager instance.
   *
   * @param context - The extension context for resource paths and subscriptions
   * @param logger - Logger instance for debugging and status messages
   */
  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly logger: Logger,
  ) {
    this.webview = new EmulatorWebview(context, logger, (message) => {
      this.handlePanelMessage(message as PanelMessage);
    });
  }

  /**
   * Register all emulator-related VS Code commands with the extension context.
   *
   * Commands registered:
   * - `picoBridge.openEmulator` — Open the hardware visualizer webview
   * - `picoBridge.runActiveFileInEmulator` — Run the active/selected Python file
   * - `picoBridge.getMockRunnerPath` — Return path to `runner.py` (for external tools)
   * - `picoBridge.getMockPath` — Return path to mock modules directory
   * - `picoBridge.getSelectedBoard` — Return the currently selected board type
   */
  public registerCommands(): void {
    const openDisposable = vscode.commands.registerCommand(
      "picoBridge.openEmulator",
      () => {
        this.logger.info("Command: openEmulator");
        this.webview.show();
        this.webview.postMessage({ type: "reset" });
      },
    );

    const runDisposable = vscode.commands.registerCommand(
      "picoBridge.runActiveFileInEmulator",
      async (resource?: unknown) => {
        this.logger.info("Command: runActiveFileInEmulator");

        let targetUri = resolveUri(resource);
        this.logger.debug(`Resolved targetUri: ${targetUri?.toString()}`);
        if (!targetUri) {
          const editor = vscode.window.activeTextEditor;
          if (!editor || editor.document.languageId !== "python") {
            vscode.window.showWarningMessage(
              "Open a Python file to run it in the emulator",
            );
            return;
          }

          if (editor.document.isUntitled) {
            vscode.window.showWarningMessage(
              "Save the Python file before running it in the emulator",
            );
            return;
          }

          if (editor.document.isDirty) {
            await editor.document.save();
          }
          targetUri = editor.document.uri;
        }

        if (targetUri.scheme !== "file") {
          vscode.window.showWarningMessage(
            "Only filesystem-based Python files can run in the emulator",
          );
          return;
        }

        const document = await vscode.workspace.openTextDocument(targetUri);
        if (document.languageId !== "python") {
          vscode.window.showWarningMessage(
            "The selected file is not a Python file",
          );
          return;
        }

        if (document.isUntitled) {
          vscode.window.showWarningMessage(
            "Save the Python file before running it in the emulator",
          );
          return;
        }

        if (document.isDirty) {
          await document.save();
        }

        this.webview.show();
        this.webview.postMessage({ type: "reset" });
        await this.runScript(document.uri);
      },
    );

    // Command to get the mock runner path (used by external tools/integrations)
    const getRunnerPathDisposable = vscode.commands.registerCommand(
      "picoBridge.getMockRunnerPath",
      () => {
        return path.join(
          this.context.extensionPath,
          "emulator",
          "mock",
          "runner.py",
        );
      },
    );

    // Command to get the mock module path (used by external tools/integrations)
    const getMockPathDisposable = vscode.commands.registerCommand(
      "picoBridge.getMockPath",
      () => {
        return path.join(this.context.extensionPath, "emulator", "mock");
      },
    );

    // Command to get the currently selected board type
    const getSelectedBoardDisposable = vscode.commands.registerCommand(
      "picoBridge.getSelectedBoard",
      () => {
        return this.webview.getCurrentBoard();
      },
    );

    this.context.subscriptions.push(
      openDisposable,
      runDisposable,
      getRunnerPathDisposable,
      getMockPathDisposable,
      getSelectedBoardDisposable,
    );
  }

  /** Stop any running emulator process and release resources. */
  public dispose(): void {
    this.stopProcess();
  }

  /**
   * Spawn the Python mock runner as a child process for the given script.
   *
   * Sets the `MICROPYTHON_MOCK=1` environment variable so mock modules are
   * activated, wires up stdout/stderr handlers, and connects the process
   * exit event back to the webview.
   *
   * @param uri - Filesystem URI of the `.py` script to run
   */
  private async runScript(uri: vscode.Uri): Promise<void> {
    this.stopProcess();

    // Save the script path for replay
    this.lastScriptPath = uri.fsPath;

    const pythonExecutable = await resolvePythonExecutableOrWarn(uri);
    if (!pythonExecutable) {
      // resolvePythonExecutableOrWarn already showed the user an error
      return;
    }

    const runnerPath = path.join(
      this.context.extensionPath,
      "emulator",
      "mock",
      "runner.py",
    );

    this.logger.info(
      `Starting emulator runner: ${pythonExecutable} ${runnerPath} ${uri.fsPath}`,
    );

    const cwd = path.dirname(uri.fsPath);
    this.process = spawn(pythonExecutable, [runnerPath, uri.fsPath], {
      cwd,
      env: {
        ...process.env,
        MICROPYTHON_MOCK: "1",
        // Keep the run alive while a machine.Timer is active, as a board
        // does after a script ends. The panel's Stop button ends the run.
        EMULATOR_WAIT_FOR_TIMERS: "1",
        // Let the panel's buttons send pin inputs on stdin.
        EMULATOR_STDIN_COMMANDS: "1",
        // The panel's ADC / I2C overrides persist across runs; hand them to
        // the new process so the script's very first read already sees them.
        EMULATOR_INITIAL_COMMANDS: initialCommandsJson(this.overrides),
      },
    });

    this.process.stdout.setEncoding("utf8");
    this.process.stdout.on("data", (data: string) => {
      this.handleStdout(data);
    });

    this.process.stderr.setEncoding("utf8");
    this.process.stderr.on("data", (data: string) => {
      this.logger.error(`[emulator] ${data}`);
      this.webview.postMessage({ type: "log", level: "error", data });
    });

    this.process.on("exit", (code) => {
      this.logger.info(`Emulator runner exited with code ${code}`);
      this.webview.postMessage({ type: "exit", code });
      this.process = undefined;
    });

    this.process.on("error", (error) => {
      const errorMessage =
        error instanceof Error ? error.message : String(error);
      this.logger.error(`Failed to launch emulator runner: ${errorMessage}`);

      let userMessage = "Failed to launch MicroPython emulator.";
      if (errorMessage.includes("EACCES") || errorMessage.includes("EPERM")) {
        userMessage = `Permission denied running Python. Check file permissions for "${pythonExecutable}".`;
      } else {
        userMessage += ` Error: ${errorMessage}`;
      }

      vscode.window
        .showErrorMessage(userMessage, "Show Logs", "Open Settings")
        .then((selection) => {
          if (selection === "Show Logs") {
            vscode.commands.executeCommand("picoBridge.showLogs");
          } else if (selection === "Open Settings") {
            vscode.commands.executeCommand(
              "workbench.action.openSettings",
              "picoBridge.emulator",
            );
          }
        });

      this.stopProcess();
    });
  }

  /**
   * Process a chunk of stdout from the emulator process.
   *
   * Buffers the incoming data, splits on newlines, and for each complete line:
   * - Lines prefixed with `__EMU__` are parsed as JSON hardware-state events
   *   and forwarded to the webview.
   * - All other non-empty lines are logged and forwarded as `log` messages.
   *
   * @param chunk - Raw stdout data chunk from the child process
   */
  private handleStdout(chunk: string): void {
    this.stdoutBuffer += chunk;

    let newlineIndex = this.stdoutBuffer.indexOf("\n");
    while (newlineIndex !== -1) {
      const line = this.stdoutBuffer.slice(0, newlineIndex).trim();
      this.stdoutBuffer = this.stdoutBuffer.slice(newlineIndex + 1);

      if (line.startsWith(EVENT_PREFIX)) {
        const payload = line.slice(EVENT_PREFIX.length);
        try {
          const event = JSON.parse(payload);
          this.webview.postMessage(event);
        } catch (error) {
          this.logger.error(
            `Failed to parse emulator event: ${
              error instanceof Error ? error.message : String(error)
            }`,
          );
        }
      } else if (line) {
        this.logger.info(`[emulator] ${line}`);
        this.webview.postMessage({ type: "log", level: "info", data: line });
      }

      newlineIndex = this.stdoutBuffer.indexOf("\n");
    }
  }

  /**
   * Dispatch a message received from the emulator webview panel.
   *
   * Handles control messages (`play`, `restart`, `stop`, `pause`, `resume`,
   * `reset`, `board_change`) and future bidirectional messages (`i2c_*`, `adc_*`).
   *
   * @param message - The message object sent from the webview JS
   */
  private handlePanelMessage(message: PanelMessage): void {
    if (!message || typeof message !== "object") {
      return;
    }

    switch (message.type) {
      case "play":
      case "restart":
        if (this.lastScriptPath) {
          this.logger.info(
            `Panel requested ${message.type}, replaying: ${this.lastScriptPath}`,
          );
          this.webview.postMessage({ type: "reset" });
          this.runScript(vscode.Uri.file(this.lastScriptPath));
        } else {
          this.logger.warn("No script to replay");
          this.webview.postMessage({
            type: "log",
            level: "warn",
            data: "No script loaded. Right-click a Python file and select 'Run in MicroPython Emulator'",
          });
        }
        break;
      case "pin_input":
      case "adc_set_value":
      case "adc_clear_override":
      case "i2c_read_response":
      case "i2c_clear_response":
        this.forwardPanelCommand(message);
        break;
      case "stop":
        this.logger.info("Panel requested stop");
        this.stopProcess();
        break;
      case "pause":
        this.logger.info("Panel requested pause");
        if (this.process) {
          this.process.kill("SIGSTOP");
        }
        break;
      case "resume":
        this.logger.info("Panel requested resume");
        if (this.process) {
          this.process.kill("SIGCONT");
        }
        break;
      case "reset":
        this.logger.info("Panel requested reset");
        this.stopProcess();
        this.webview.postMessage({ type: "reset" });
        break;
      case "board_change":
        this.logger.info(`Board changed to: ${message.board}`);
        // Board changes update the webview's visual representation
        break;
      default:
        this.logger.debug(`Unhandled panel message type: ${message.type}`);
        break;
    }
  }

  /**
   * Validate a panel command, remember it if it is an override, and send it.
   *
   * @param message - The raw message from the webview
   */
  private forwardPanelCommand(message: PanelMessage): void {
    const command = parsePanelCommand(message);
    if (command === undefined) {
      this.logger.warn(`Ignoring invalid ${message.type} message from the panel`);
      return;
    }
    rememberOverride(this.overrides, command);
    this.sendToProcess(encodeCommandLine(command));
  }

  /**
   * Write one command line to the running emulator's stdin.
   *
   * Does nothing when no script is running (the panel keeps its own state and
   * the next run starts from the pins' pull levels).
   *
   * @param line - A complete command line, including the trailing newline
   */
  private sendToProcess(line: string): void {
    const stdin = this.process?.stdin;
    if (stdin && stdin.writable) {
      stdin.write(line, (error) => {
        if (error) {
          this.logger.debug(`Could not send command to emulator: ${error.message}`);
        }
      });
    }
  }

  /**
   * Kill the running emulator child process and reset internal state.
   *
   * Safe to call when no process is running (no-op in that case).
   */
  private stopProcess(): void {
    if (this.process) {
      this.logger.info("Stopping emulator runner");
      this.process.kill();
      this.process = undefined;
    }
    this.stdoutBuffer = "";
  }
}
