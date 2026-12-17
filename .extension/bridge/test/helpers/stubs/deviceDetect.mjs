import { record } from "./record.mjs";
export function feedDetectionData(text) {
  record.detectionFed.push(text);
}
export function setDetectionUsbInfo(info) {
  record.usbInfo.push(info);
}
export function startDetection() {
  record.detectionStarts++;
}
