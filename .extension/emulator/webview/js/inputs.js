/* Digital Inputs panel: Hold / Latch buttons for the script's input pins.
 *
 * Loaded before main.js as a classic script and exposed as `PicoInputs`.
 * Kept independent of the rest of the webview (it only needs a few DOM calls)
 * so it can be unit-tested with a fake DOM: src/test/unit/inputsPanel.test.ts.
 */
(function (root) {
  "use strict";

  /** Level an input idles at when nothing presses it. */
  function releasedLevel(pull) {
    return pull === "UP" ? 1 : 0;
  }

  /** Level an input has while its button is pressed (a button to GND / to 3V3). */
  function pressedLevel(pull) {
    return pull === "UP" ? 0 : 1;
  }

  /** Human label for a pin id: "14" -> "GP14", "LED" stays "LED". */
  function pinLabel(pin) {
    return /^\d+$/.test(String(pin)) ? "GP" + pin : String(pin);
  }

  /**
   * Create the panel controller.
   *
   * @param {object} options
   * @param {Document} options.document  Document used to create elements.
   * @param {Element} options.list       Container the pin rows are added to.
   * @param {Element} [options.empty]    Placeholder shown while there are no rows.
   * @param {function(string, number): void} options.send  Called with (pin, level)
   *        whenever a button changes the level that should be applied to the pin.
   * @param {function(number): void} [options.onCount]  Called with the row count
   *        whenever it changes.
   * @returns {{addPin: Function, removePin: Function, setLevel: Function,
   *            clear: Function, has: Function, size: Function}}
   */
  function createInputsPanel(options) {
    var doc = options.document;
    var rows = new Map();

    function sync() {
      if (options.empty) {
        options.empty.hidden = rows.size > 0;
      }
      if (options.onCount) {
        options.onCount(rows.size);
      }
    }

    function showLevel(row, value) {
      row.level.textContent = String(value);
      row.level.classList.toggle("high", value === 1);
      row.level.classList.toggle("low", value !== 1);
    }

    function button(text, title) {
      var el = doc.createElement("button");
      el.className = "btn-small input-btn";
      el.textContent = text;
      el.setAttribute("type", "button");
      el.setAttribute("title", title);
      return el;
    }

    function describe(row) {
      var press = pressedLevel(row.pull);
      var pullText = row.pull === "UP" ? "pull-up" : row.pull === "DOWN" ? "pull-down" : "no pull";
      row.badge.textContent = pullText + " · pressed = " + press;
      row.hold.setAttribute("title", "Hold to press: drives the pin to " + press);
    }

    function buildRow(pin, pull) {
      var el = doc.createElement("div");
      el.className = "input-row";
      el.setAttribute("data-pin", String(pin));

      var name = doc.createElement("span");
      name.className = "input-name";
      name.textContent = pinLabel(pin);
      var badge = doc.createElement("span");
      badge.className = "input-badge";
      var level = doc.createElement("span");
      level.className = "input-level";
      level.setAttribute("aria-live", "polite");
      var hold = button("Hold", "");
      var latch = button("Latch", "Click to keep the button pressed");
      latch.setAttribute("aria-pressed", "false");

      el.appendChild(name);
      el.appendChild(badge);
      el.appendChild(level);
      el.appendChild(hold);
      el.appendChild(latch);

      var row = { el: el, pin: String(pin), pull: pull || null, level: level,
                  badge: badge, hold: hold, latch: latch, holding: false, latched: false };
      describe(row);

      function baseline() {
        return row.latched ? pressedLevel(row.pull) : releasedLevel(row.pull);
      }
      function press() {
        if (!row.holding) {
          row.holding = true;
          row.hold.classList.add("active");
          options.send(row.pin, pressedLevel(row.pull));
        }
      }
      function release() {
        if (row.holding) {
          row.holding = false;
          row.hold.classList.remove("active");
          options.send(row.pin, baseline());
        }
      }

      hold.addEventListener("pointerdown", function (e) {
        if (e.button !== undefined && e.button !== 0) {
          return;
        }
        if (hold.setPointerCapture && e.pointerId !== undefined) {
          try { hold.setPointerCapture(e.pointerId); } catch (err) { /* not capturable */ }
        }
        press();
      });
      ["pointerup", "pointercancel", "lostpointercapture", "blur"].forEach(function (type) {
        hold.addEventListener(type, release);
      });
      hold.addEventListener("keydown", function (e) {
        if ((e.key === " " || e.key === "Enter") && !e.repeat) {
          e.preventDefault();
          press();
        }
      });
      hold.addEventListener("keyup", function (e) {
        if (e.key === " " || e.key === "Enter") {
          e.preventDefault();
          release();
        }
      });
      latch.addEventListener("click", function () {
        row.latched = !row.latched;
        latch.classList.toggle("active", row.latched);
        latch.setAttribute("aria-pressed", String(row.latched));
        latch.textContent = row.latched ? "Latched" : "Latch";
        if (!row.holding) {
          options.send(row.pin, baseline());
        }
      });
      return row;
    }

    return {
      /** Add (or refresh, when the script re-configures it) an input pin row. */
      addPin: function (pin, pull, value) {
        var key = String(pin);
        var row = rows.get(key);
        if (row) {
          row.pull = pull || null;
          describe(row);
        } else {
          row = buildRow(pin, pull);
          rows.set(key, row);
          options.list.appendChild(row.el);
        }
        showLevel(row, value === 1 ? 1 : 0);
        sync();
      },
      /** Remove a pin's row (the script now uses the pin for something else). */
      removePin: function (pin) {
        var row = rows.get(String(pin));
        if (row) {
          rows.delete(String(pin));
          options.list.removeChild(row.el);
          sync();
        }
      },
      /** Show the level the pin currently has. */
      setLevel: function (pin, value) {
        var row = rows.get(String(pin));
        if (row) {
          showLevel(row, value === 1 ? 1 : 0);
        }
      },
      /** Remove every row (a new run starts or the script ended). */
      clear: function () {
        rows.forEach(function (row) {
          options.list.removeChild(row.el);
        });
        rows.clear();
        sync();
      },
      has: function (pin) { return rows.has(String(pin)); },
      size: function () { return rows.size; },
    };
  }

  root.PicoInputs = {
    createInputsPanel: createInputsPanel,
    pressedLevel: pressedLevel,
    releasedLevel: releasedLevel,
    pinLabel: pinLabel,
  };
})(typeof window !== "undefined" ? window : globalThis);
