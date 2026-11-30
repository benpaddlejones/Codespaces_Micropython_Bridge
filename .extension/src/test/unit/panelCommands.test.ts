/**
 * Unit tests for the panel -> emulator commands (no VS Code host needed).
 *
 * Run with: npm run test:unit
 */

import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import {
  COMMAND_PREFIX,
  encodeCommandLine,
  initialCommandsJson,
  PanelCommand,
  parsePanelCommand,
  rememberOverride,
} from "../../emulator/panelCommands";

test("validates and normalises every command type", () => {
  assert.deepEqual(parsePanelCommand({ type: "pin_input", pin: "14", value: 0 }), {
    type: "pin_input",
    pin: "14",
    value: 0,
  });
  assert.deepEqual(parsePanelCommand({ type: "pin_input", pin: "LED", value: 1 }), {
    type: "pin_input",
    pin: "LED",
    value: 1,
  });
  assert.deepEqual(parsePanelCommand({ type: "adc_set_value", pin: "26", value: 65535 }), {
    type: "adc_set_value",
    pin: "26",
    value: 65535,
  });
  assert.deepEqual(parsePanelCommand({ type: "adc_clear_override", pin: "4" }), {
    type: "adc_clear_override",
    pin: "4",
  });
  assert.deepEqual(parsePanelCommand({ type: "i2c_read_response", data: [0, 255, 16] }), {
    type: "i2c_read_response",
    data: [0, 255, 16],
  });
  assert.deepEqual(parsePanelCommand({ type: "i2c_clear_response" }), { type: "i2c_clear_response" });
});

test("drops unexpected extra fields instead of forwarding them", () => {
  const command = parsePanelCommand({ type: "adc_set_value", pin: "26", value: 1, exploit: "x" });
  assert.equal(JSON.stringify(command).includes("exploit"), false);
  const data = [1, 2];
  const copy = parsePanelCommand({ type: "i2c_read_response", data }) as { data: number[] };
  assert.notEqual(copy.data, data, "the byte list is copied, not shared with the message");
});

test("rejects anything that is not a valid command", () => {
  const bad: unknown[] = [
    undefined, null, "pin_input", 42, [], {}, { type: "boom" },
    { type: "pin_input", value: 1 },
    { type: "pin_input", pin: 14, value: 1 },
    { type: "pin_input", pin: "14", value: 2 },
    { type: "pin_input", pin: "14", value: "1" },
    { type: "pin_input", pin: "14", value: true },
    { type: "pin_input", pin: "1\n__EMU_IN__{}", value: 1 },
    { type: "pin_input", pin: "a".repeat(17), value: 1 },
    { type: "pin_input", pin: "../x", value: 1 },
    { type: "adc_set_value", pin: "26", value: -1 },
    { type: "adc_set_value", pin: "26", value: 65536 },
    { type: "adc_set_value", pin: "26", value: 1.5 },
    { type: "adc_set_value", pin: "26", value: "5" },
    { type: "adc_set_value", pin: "26", value: NaN },
    { type: "adc_set_value", value: 5 },
    { type: "adc_clear_override" },
    { type: "adc_clear_override", pin: "" },
    { type: "i2c_read_response" },
    { type: "i2c_read_response", data: [] },
    { type: "i2c_read_response", data: "0102" },
    { type: "i2c_read_response", data: [256] },
    { type: "i2c_read_response", data: [-1] },
    { type: "i2c_read_response", data: [1.5] },
    { type: "i2c_read_response", data: ["1"] },
    { type: "i2c_read_response", data: new Array(257).fill(0) },
  ];
  for (const message of bad) {
    assert.equal(parsePanelCommand(message), undefined, JSON.stringify(message));
  }
  assert.notEqual(parsePanelCommand({ type: "i2c_read_response", data: new Array(256).fill(0) }), undefined);
});

test("encodes one prefixed JSON line that round-trips", () => {
  const command: PanelCommand = { type: "pin_input", pin: "14", value: 0 };
  const line = encodeCommandLine(command);
  assert.equal(line, `${COMMAND_PREFIX}{"type":"pin_input","pin":"14","value":0}\n`);
  assert.equal(line.indexOf("\n"), line.length - 1, "exactly one line");
  assert.deepEqual(JSON.parse(line.slice(COMMAND_PREFIX.length)), command);
});

test("remembers ADC and I2C overrides across runs and forgets cleared ones", () => {
  const overrides = new Map<string, PanelCommand>();
  assert.equal(initialCommandsJson(overrides), "[]");
  rememberOverride(overrides, { type: "adc_set_value", pin: "26", value: 100 });
  rememberOverride(overrides, { type: "adc_set_value", pin: "27", value: 200 });
  rememberOverride(overrides, { type: "adc_set_value", pin: "26", value: 300 });
  rememberOverride(overrides, { type: "i2c_read_response", data: [1] });
  rememberOverride(overrides, { type: "i2c_read_response", data: [9, 9] });
  rememberOverride(overrides, { type: "pin_input", pin: "14", value: 0 });
  const remembered = JSON.parse(initialCommandsJson(overrides)) as PanelCommand[];
  assert.deepEqual(remembered, [
    { type: "adc_set_value", pin: "26", value: 300 },
    { type: "adc_set_value", pin: "27", value: 200 },
    { type: "i2c_read_response", data: [9, 9] },
  ]);
  rememberOverride(overrides, { type: "adc_clear_override", pin: "26" });
  rememberOverride(overrides, { type: "i2c_clear_response" });
  assert.deepEqual(JSON.parse(initialCommandsJson(overrides)), [
    { type: "adc_set_value", pin: "27", value: 200 },
  ]);
});

test("the emulator manager forwards all five commands and seeds each run", () => {
  const manager = fs.readFileSync(
    path.resolve(__dirname, "..", "..", "..", "..", "src", "emulator", "index.ts"),
    "utf8",
  );
  for (const type of ["pin_input", "adc_set_value", "adc_clear_override", "i2c_read_response", "i2c_clear_response"]) {
    assert.ok(manager.includes(`case "${type}":`), `index.ts does not handle ${type}`);
  }
  assert.ok(manager.includes("EMULATOR_INITIAL_COMMANDS: initialCommandsJson(this.overrides)"));
  assert.ok(manager.includes("rememberOverride(this.overrides, command)"));
  assert.equal(manager.includes("Future: Implement stdin"), false, "stale placeholder comments remain");
});
