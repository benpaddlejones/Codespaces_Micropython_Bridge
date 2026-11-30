/**
 * Commands sent from the emulator panel to the running emulator process.
 *
 * Kept free of any `vscode` import so it can be unit-tested under plain Node
 * (see src/test/unit/panelCommands.test.ts).
 *
 * Commands are written one per line to the process's stdin as
 * `__EMU_IN__{"type":"pin_input","pin":"14","value":0}`. The runner only reads
 * stdin when started with `EMULATOR_STDIN_COMMANDS=1`. ADC and I2C overrides
 * persist in the panel across runs, so the extension also remembers them and
 * passes them to each new process in `EMULATOR_INITIAL_COMMANDS`.
 */

/** Prefix that marks a stdin line as a command (matches runner.py). */
export const COMMAND_PREFIX = "__EMU_IN__";

/** A validated command, as understood by runner.py's `apply_command`. */
export type PanelCommand =
  | { type: "pin_input"; pin: string; value: 0 | 1 }
  | { type: "adc_set_value"; pin: string; value: number }
  | { type: "adc_clear_override"; pin: string }
  | { type: "i2c_read_response"; data: number[] }
  | { type: "i2c_clear_response" };

/** Pin names the panel may address: GPIO numbers or names such as "LED". */
const PIN_NAME = /^[A-Za-z0-9_]{1,16}$/;

/** The most bytes an I2C read response may hold. */
const MAX_I2C_BYTES = 256;

function isInt(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= min && value <= max;
}

function isPin(value: unknown): value is string {
  return typeof value === "string" && PIN_NAME.test(value);
}

/**
 * Validate a message from the webview and normalise it into a command.
 *
 * The webview is trusted but its messages are still validated, because the
 * result is written straight into another process. Unknown fields are
 * dropped.
 *
 * @param message - The raw message posted by the webview
 * @returns The command, or undefined if the message is not a valid command
 */
export function parsePanelCommand(message: unknown): PanelCommand | undefined {
  if (typeof message !== "object" || message === null) {
    return undefined;
  }
  const m = message as Record<string, unknown>;
  switch (m.type) {
    case "pin_input":
      if (isPin(m.pin) && (m.value === 0 || m.value === 1)) {
        return { type: "pin_input", pin: m.pin, value: m.value };
      }
      return undefined;
    case "adc_set_value":
      if (isPin(m.pin) && isInt(m.value, 0, 65535)) {
        return { type: "adc_set_value", pin: m.pin, value: m.value };
      }
      return undefined;
    case "adc_clear_override":
      return isPin(m.pin) ? { type: "adc_clear_override", pin: m.pin } : undefined;
    case "i2c_read_response":
      if (
        Array.isArray(m.data) &&
        m.data.length > 0 &&
        m.data.length <= MAX_I2C_BYTES &&
        m.data.every((b) => isInt(b, 0, 255))
      ) {
        return { type: "i2c_read_response", data: [...(m.data as number[])] };
      }
      return undefined;
    case "i2c_clear_response":
      return { type: "i2c_clear_response" };
    default:
      return undefined;
  }
}

/**
 * Encode a command as the stdin line the runner expects.
 *
 * @param command - A validated command
 * @returns The line, including the trailing newline
 */
export function encodeCommandLine(command: PanelCommand): string {
  return `${COMMAND_PREFIX}${JSON.stringify(command)}\n`;
}

/**
 * Remember (or forget) a command that keeps its effect across runs.
 *
 * `adc_set_value` / `i2c_read_response` are stored; their `clear` counterparts
 * remove them. `pin_input` is ignored: a held button does not outlive the run,
 * because the panel drops its pin rows when a run ends.
 *
 * @param overrides - The remembered overrides (mutated)
 * @param command - The command just sent
 */
export function rememberOverride(
  overrides: Map<string, PanelCommand>,
  command: PanelCommand,
): void {
  switch (command.type) {
    case "adc_set_value":
      overrides.set(`adc:${command.pin}`, command);
      break;
    case "adc_clear_override":
      overrides.delete(`adc:${command.pin}`);
      break;
    case "i2c_read_response":
      overrides.set("i2c", command);
      break;
    case "i2c_clear_response":
      overrides.delete("i2c");
      break;
    default:
      break;
  }
}

/**
 * Serialise the remembered overrides for `EMULATOR_INITIAL_COMMANDS`.
 *
 * @param overrides - The remembered overrides
 * @returns A JSON list of command objects
 */
export function initialCommandsJson(overrides: Map<string, PanelCommand>): string {
  return JSON.stringify([...overrides.values()]);
}
