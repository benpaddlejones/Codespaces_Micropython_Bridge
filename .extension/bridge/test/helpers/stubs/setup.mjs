import { record } from "./record.mjs";
export function getTerminal() {
  return record.terminal;
}
export function isAtBottom() {
  return true;
}
export function scrollToBottom() {}
