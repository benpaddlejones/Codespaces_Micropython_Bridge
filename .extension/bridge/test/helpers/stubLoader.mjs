/**
 * Module hooks for tests: browser-only modules (xterm, DOM, socket.io)
 * are swapped for stubs in ./stubs when imported by the code under test.
 * A test file importing one of them directly gets the real module.
 *
 * Use: register(new URL("./helpers/stubLoader.mjs", import.meta.url))
 * before dynamically importing the module under test.
 */

const STUBS = {
  "/public/js/terminal/output.js": "output.mjs",
  "/public/js/socket/index.js": "socket.mjs",
  "/public/js/tools/deviceDetect.js": "deviceDetect.mjs",
  "/public/js/ui/status.js": "status.mjs",
  "/public/js/tools/syncStatus.js": "syncStatus.mjs",
  "/public/js/terminal/setup.js": "setup.mjs",
  "/public/js/tools/fileManager.js": "fileManager.mjs",
};

export async function resolve(specifier, context, nextResolve) {
  const result = await nextResolve(specifier, context);
  const fromTest = context.parentURL?.endsWith(".test.mjs");
  if (!fromTest) {
    for (const [suffix, stub] of Object.entries(STUBS)) {
      if (result.url.endsWith(suffix)) {
        return {
          url: new URL(`./stubs/${stub}`, import.meta.url).href,
          shortCircuit: true,
        };
      }
    }
  }
  return result;
}
