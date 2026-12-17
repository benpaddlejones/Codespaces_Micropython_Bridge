import { record } from "./record.mjs";
export function clearSyncStatus() {
  record.syncCleared++;
}
export function hasLibFolder() {
  return false;
}
