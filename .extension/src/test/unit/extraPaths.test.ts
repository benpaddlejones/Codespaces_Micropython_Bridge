/**
 * Unit tests for the Pylance extraPaths cleanup (no VS Code host needed).
 *
 * Run with: npm run test:unit
 */

import * as assert from "node:assert/strict";
import { test } from "node:test";
import { isExtensionMockPath, mergeExtraPaths } from "../../emulator/extraPaths";

const EXT_ROOT = "/home/node/.vscode-remote/extensions";
const current = `${EXT_ROOT}/benpaddlejones.pico-bridge-2.3.46/emulator/mock`;
const CURRENT_PATHS = [`${current}/typings`, `${current}/micropython`];

test("matches real publisher-prefixed install folders", () => {
  // Regression: the old pattern required `/pico-bridge-` right after a slash,
  // so `benpaddlejones.pico-bridge-X` never matched and paths piled up.
  for (const version of ["2.1.19", "2.3.0", "2.3.45"]) {
    for (const leaf of ["typings", "micropython"]) {
      const p = `${EXT_ROOT}/benpaddlejones.pico-bridge-${version}/emulator/mock/${leaf}`;
      assert.ok(isExtensionMockPath(p), p);
    }
  }
});

test("matches Windows separators and unprefixed folders", () => {
  assert.ok(
    isExtensionMockPath(
      "C:\\Users\\me\\.vscode\\extensions\\benpaddlejones.pico-bridge-2.3.0\\emulator\\mock\\typings",
    ),
  );
  assert.ok(isExtensionMockPath("/x/.pico-bridge-1.0.0/emulator/mock/typings"));
});

test("does not match unrelated or workspace-relative paths", () => {
  for (const p of [
    "${workspaceFolder}/.extension/emulator/mock/typings",
    "/workspaces/repo/.extension/emulator/mock/micropython",
    `${EXT_ROOT}/ms-python.python-2024.1.0/pythonFiles`,
    `${EXT_ROOT}/benpaddlejones.pico-bridge-2.3.0/emulator/mock/typings/extra`,
    "/home/me/lib",
  ]) {
    assert.equal(isExtensionMockPath(p), false, p);
  }
});

test("removes every stale version but keeps user entries and order", () => {
  const userA = "${workspaceFolder}/.extension/emulator/mock/typings";
  const userB = "/home/me/lib";
  const stale = [
    `${EXT_ROOT}/benpaddlejones.pico-bridge-2.1.19/emulator/mock/typings`,
    `${EXT_ROOT}/benpaddlejones.pico-bridge-2.1.19/emulator/mock/micropython`,
    `${EXT_ROOT}/benpaddlejones.pico-bridge-2.3.45/emulator/mock/typings`,
  ];
  const result = mergeExtraPaths(
    [userA, stale[0], CURRENT_PATHS[0], stale[1], userB, stale[2]],
    CURRENT_PATHS,
  );
  assert.deepEqual(result.removed, stale);
  assert.deepEqual(result.added, [CURRENT_PATHS[1]]);
  assert.deepEqual(result.paths, [userA, CURRENT_PATHS[0], userB, CURRENT_PATHS[1]]);
  assert.equal(result.changed, true);
});

test("is a no-op when already configured", () => {
  const input = ["/home/me/lib", ...CURRENT_PATHS];
  const result = mergeExtraPaths(input, CURRENT_PATHS);
  assert.deepEqual(result.paths, input);
  assert.equal(result.changed, false);
});

test("adds current paths to an empty setting", () => {
  const result = mergeExtraPaths([], CURRENT_PATHS);
  assert.deepEqual(result.paths, CURRENT_PATHS);
  assert.equal(result.changed, true);
});
