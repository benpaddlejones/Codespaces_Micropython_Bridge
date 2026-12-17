import { record } from "./record.mjs";
export function termWrite(text) {
  record.term.push(String(text));
}
export function setStatus(text, cls) {
  record.status.push([text, cls]);
}
export function clearOutput() {}
export function downloadLog() {}
