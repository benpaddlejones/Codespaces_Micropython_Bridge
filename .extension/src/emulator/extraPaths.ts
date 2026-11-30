/**
 * Pure helpers for maintaining `python.analysis.extraPaths`.
 *
 * Kept free of any `vscode` import so they can be unit-tested under plain
 * Node (see src/test/unit/extraPaths.test.ts).
 */

/**
 * Matches the mock typings/micropython folders inside an installed copy of
 * this extension. VS Code names install folders `<publisher>.<name>-<version>`
 * (e.g. `benpaddlejones.pico-bridge-2.3.46`), so the segment may have any
 * prefix before `pico-bridge-`.
 */
const STALE_PATH_PATTERN =
  /[/\\][^/\\]*pico-bridge-[^/\\]+[/\\]emulator[/\\]mock[/\\](typings|micropython)$/;

/**
 * Whether `p` points into a (possibly old) installed copy of this extension.
 *
 * @param p - An entry from `python.analysis.extraPaths`
 */
export function isExtensionMockPath(p: string): boolean {
  return STALE_PATH_PATTERN.test(p);
}

/** Result of {@link mergeExtraPaths}. */
export interface MergedExtraPaths {
  /** The new extraPaths value to store. */
  paths: string[];
  /** Stale entries that were dropped. */
  removed: string[];
  /** Entries that were appended. */
  added: string[];
  /** Whether `paths` differs from the input. */
  changed: boolean;
}

/**
 * Drop extraPaths entries left by previous extension versions and append the
 * current version's paths, preserving every unrelated user entry.
 *
 * @param current - The existing `python.analysis.extraPaths` value
 * @param pathsToAdd - This install's typings and micropython mock paths
 */
export function mergeExtraPaths(
  current: string[],
  pathsToAdd: string[],
): MergedExtraPaths {
  const removed = current.filter(
    (p) => !pathsToAdd.includes(p) && isExtensionMockPath(p),
  );
  const paths = current.filter((p) => !removed.includes(p));
  const added: string[] = [];
  for (const p of pathsToAdd) {
    if (!paths.includes(p)) {
      paths.push(p);
      added.push(p);
    }
  }
  return {
    paths,
    removed,
    added,
    changed: removed.length > 0 || added.length > 0,
  };
}
