/**
 * Tests for the Digital Inputs panel (emulator/webview/js/inputs.js).
 *
 * The script is a classic browser script, so it is run in a vm context against
 * a minimal fake DOM. The last tests check that the panel is actually wired
 * into the page, the stylesheet and the provider.
 *
 * Run with: npm run test:unit
 */

import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import * as vm from "node:vm";

const WEBVIEW = path.resolve(__dirname, "..", "..", "..", "..", "emulator", "webview");
const SRC = path.resolve(__dirname, "..", "..", "..", "..", "src");

type Handler = (event: Record<string, unknown>) => void;

class FakeClassList {
  private names = new Set<string>();
  add(name: string): void {
    this.names.add(name);
  }
  remove(name: string): void {
    this.names.delete(name);
  }
  contains(name: string): boolean {
    return this.names.has(name);
  }
  toggle(name: string, force?: boolean): boolean {
    const on = force === undefined ? !this.names.has(name) : force;
    if (on) {
      this.names.add(name);
    } else {
      this.names.delete(name);
    }
    return on;
  }
}

class FakeElement {
  children: FakeElement[] = [];
  attrs: Record<string, string> = {};
  listeners: Record<string, Handler[]> = {};
  classList = new FakeClassList();
  textContent = "";
  hidden = false;
  className = "";
  setAttribute(name: string, value: string): void {
    this.attrs[name] = value;
  }
  getAttribute(name: string): string | undefined {
    return this.attrs[name];
  }
  appendChild(child: FakeElement): FakeElement {
    this.children.push(child);
    return child;
  }
  removeChild(child: FakeElement): FakeElement {
    this.children = this.children.filter((c) => c !== child);
    return child;
  }
  addEventListener(type: string, handler: Handler): void {
    (this.listeners[type] ||= []).push(handler);
  }
  fire(type: string, event: Record<string, unknown> = {}): Record<string, unknown> {
    const full = { preventDefault: () => (full.prevented = true), prevented: false, ...event };
    for (const handler of this.listeners[type] || []) {
      handler(full);
    }
    return full;
  }
}


/** The part of the PicoInputs API the tests use. */
interface PicoInputsApi {
  createInputsPanel(options: object): PanelApi;
  pressedLevel(pull: string | null | undefined): number;
  releasedLevel(pull: string | null | undefined): number;
  pinLabel(pin: string): string;
}

interface PanelApi {
  addPin(pin: string, pull: string | null, value: number): void;
  removePin(pin: string): void;
  setLevel(pin: string, value: number): void;
  clear(): void;
  has(pin: string): boolean;
  size(): number;
}

function load(): { PicoInputs: PicoInputsApi } {
  const sandbox: Record<string, unknown> = {};
  vm.runInNewContext(fs.readFileSync(path.join(WEBVIEW, "js", "inputs.js"), "utf8"), sandbox);
  return sandbox as unknown as { PicoInputs: PicoInputsApi };
}

function setup() {
  const { PicoInputs } = load();
  const list = new FakeElement();
  const empty = new FakeElement();
  const sent: Array<[string, number]> = [];
  const counts: number[] = [];
  const panel = PicoInputs.createInputsPanel({
    document: { createElement: () => new FakeElement() },
    list,
    empty,
    send: (pin: string, value: number) => sent.push([pin, value]),
    onCount: (n: number) => counts.push(n),
  });
  const row = (i = 0): FakeElement => list.children[i];
  const part = (r: FakeElement, name: string): FakeElement =>
    r.children.find((c) => c.className.includes(name)) as FakeElement;
  const hold = (r: FakeElement) => r.children[3];
  const latch = (r: FakeElement) => r.children[4];
  return { PicoInputs, panel, list, empty, sent, counts, row, part, hold, latch };
}

test("pressed and released levels follow the pull resistor", () => {
  const { PicoInputs } = load();
  assert.deepEqual([PicoInputs.pressedLevel("UP"), PicoInputs.releasedLevel("UP")], [0, 1]);
  assert.deepEqual([PicoInputs.pressedLevel("DOWN"), PicoInputs.releasedLevel("DOWN")], [1, 0]);
  assert.deepEqual([PicoInputs.pressedLevel(null), PicoInputs.releasedLevel(undefined)], [1, 0]);
  assert.equal(PicoInputs.pinLabel("14"), "GP14");
  assert.equal(PicoInputs.pinLabel("LED"), "LED");
});

test("adding a pin builds one row and hides the placeholder", () => {
  const t = setup();
  assert.equal(t.empty.hidden, false);
  t.panel.addPin("14", "UP", 1);
  assert.equal(t.list.children.length, 1);
  const r = t.row();
  assert.equal(r.getAttribute("data-pin"), "14");
  assert.equal(t.part(r, "input-name").textContent, "GP14");
  assert.match(t.part(r, "input-badge").textContent, /pull-up.*pressed = 0/);
  assert.equal(t.part(r, "input-level").textContent, "1");
  assert.equal(t.part(r, "input-level").classList.contains("high"), true);
  assert.equal(t.empty.hidden, true);
  assert.deepEqual(t.counts, [1]);
});

test("Hold with a pull-up presses low and releases high, once each", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  const h = t.hold(t.row());
  h.fire("pointerdown", { button: 0, pointerId: 1 });
  h.fire("pointerdown", { button: 0, pointerId: 1 });
  h.fire("pointerup");
  h.fire("pointerup");
  assert.deepEqual(t.sent, [["14", 0], ["14", 1]]);
  assert.equal(h.classList.contains("active"), false);
});

test("pull-down and no-pull inputs press high and release low", () => {
  const t = setup();
  t.panel.addPin("15", "DOWN", 0);
  t.panel.addPin("16", null, 0);
  for (const i of [0, 1]) {
    const h = t.hold(t.row(i));
    h.fire("pointerdown", { button: 0 });
    h.fire("pointercancel");
  }
  assert.deepEqual(t.sent, [["15", 1], ["15", 0], ["16", 1], ["16", 0]]);
});

test("only the primary mouse button presses", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  t.hold(t.row()).fire("pointerdown", { button: 2 });
  assert.deepEqual(t.sent, []);
});

test("losing focus or pointer capture releases a held button", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  const h = t.hold(t.row());
  h.fire("pointerdown", { button: 0 });
  h.fire("blur");
  h.fire("pointerdown", { button: 0 });
  h.fire("lostpointercapture");
  assert.deepEqual(t.sent, [["14", 0], ["14", 1], ["14", 0], ["14", 1]]);
});

test("Space and Enter hold the button from the keyboard", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  const h = t.hold(t.row());
  const down = h.fire("keydown", { key: " " });
  h.fire("keydown", { key: " ", repeat: true });
  h.fire("keyup", { key: " " });
  h.fire("keydown", { key: "a" });
  h.fire("keydown", { key: "Enter" });
  h.fire("keyup", { key: "Enter" });
  assert.equal(down.prevented, true);
  assert.deepEqual(t.sent, [["14", 0], ["14", 1], ["14", 0], ["14", 1]]);
});

test("Latch keeps the button pressed until toggled off", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  const l = t.latch(t.row());
  l.fire("click");
  assert.equal(l.getAttribute("aria-pressed"), "true");
  assert.equal(l.textContent, "Latched");
  l.fire("click");
  assert.equal(l.getAttribute("aria-pressed"), "false");
  assert.equal(l.textContent, "Latch");
  assert.deepEqual(t.sent, [["14", 0], ["14", 1]]);
});

test("releasing Hold while latched stays pressed; latching mid-hold sends nothing", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  const h = t.hold(t.row());
  const l = t.latch(t.row());
  l.fire("click");           // latched: pressed (0)
  h.fire("pointerdown", { button: 0 });
  h.fire("pointerup");       // back to the latched level, not released
  assert.deepEqual(t.sent, [["14", 0], ["14", 0], ["14", 0]]);
  t.sent.length = 0;
  l.fire("click");           // unlatch: released
  h.fire("pointerdown", { button: 0 });
  l.fire("click");           // latch while holding: no message
  h.fire("pointerup");
  assert.deepEqual(t.sent, [["14", 1], ["14", 0], ["14", 0]]);
});

test("setLevel shows the pin's level and ignores unknown pins", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  t.panel.setLevel("14", 0);
  const level = t.part(t.row(), "input-level");
  assert.equal(level.textContent, "0");
  assert.equal(level.classList.contains("low"), true);
  assert.equal(level.classList.contains("high"), false);
  t.panel.setLevel("99", 1);
  assert.equal(t.panel.size(), 1);
});

test("re-registering a pin refreshes its row instead of duplicating it", () => {
  const t = setup();
  t.panel.addPin("14", null, 0);
  t.hold(t.row()).fire("pointerdown", { button: 0 });
  t.hold(t.row()).fire("pointerup");
  t.panel.addPin("14", "UP", 1);
  assert.equal(t.list.children.length, 1);
  assert.match(t.part(t.row(), "input-badge").textContent, /pull-up/);
  t.sent.length = 0;
  t.hold(t.row()).fire("pointerdown", { button: 0 });
  assert.deepEqual(t.sent, [["14", 0]], "uses the new pull for the pressed level");
});

test("removePin and clear drop rows and bring back the placeholder", () => {
  const t = setup();
  t.panel.addPin("14", "UP", 1);
  t.panel.addPin("15", "DOWN", 0);
  t.panel.removePin("14");
  t.panel.removePin("14");
  assert.equal(t.panel.has("14"), false);
  assert.equal(t.panel.size(), 1);
  assert.equal(t.empty.hidden, true);
  t.panel.clear();
  assert.equal(t.list.children.length, 0);
  assert.equal(t.empty.hidden, false);
  assert.deepEqual(t.counts, [1, 2, 1, 0]);
});

test("the panel is wired into the page, styles, script and provider", () => {
  const html = fs.readFileSync(path.join(WEBVIEW, "index.html"), "utf8");
  assert.ok(html.includes('id="inputsPanel"') && html.includes('id="inputsList"') && html.includes('id="inputsEmpty"'));
  assert.ok(html.indexOf("js/inputs.js") > 0 && html.indexOf("js/inputs.js") < html.indexOf("js/main.js"),
    "inputs.js must load before main.js");

  const main = fs.readFileSync(path.join(WEBVIEW, "js", "main.js"), "utf8");
  for (const needle of ['type: "pin_input"', "inputsPanel.addPin(", "inputsPanel.removePin(",
    "inputsPanel.setLevel(", "inputsPanel?.clear()", "setupPanelToggle(inputsPanelEl)"]) {
    assert.ok(main.includes(needle), "main.js is missing " + needle);
  }

  const css = fs.readFileSync(path.join(WEBVIEW, "style.css"), "utf8");
  assert.ok(css.includes(".panel.collapsed .inputs-content"), "collapsed panels must hide the inputs content");

  const provider = fs.readFileSync(path.join(SRC, "emulator", "webviewProvider.ts"), "utf8");
  assert.ok(provider.includes('"js/inputs.js"') && provider.includes('"inputs.js"'),
    "the provider must resolve inputs.js to a webview URI");

  const manager = fs.readFileSync(path.join(SRC, "emulator", "index.ts"), "utf8");
  assert.ok(manager.includes('case "pin_input"') && manager.includes("EMULATOR_STDIN_COMMANDS"),
    "the manager must forward pin_input and enable the command channel");
});
