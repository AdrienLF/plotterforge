import { debugStatus } from "./debugTrace";

const cases = [
  ["Idle", "Idle"],
  ["Ready", "Ready"],
  ["Loading private-photo-name.jpg…", "Loading"],
  ["Generating · sampling", "Generating"],
  ["Image load error: private-photo-name.jpg", "Error"],
  ["Cavalry armed — waiting for a private layer", "Cavalry"],
  ["Renamed layer to private customer name", "Active"],
] as const;

for (const [input, expected] of cases) {
  const actual = debugStatus(input);
  if (actual !== expected) {
    throw new Error(
      `debugStatus(${JSON.stringify(input)}): expected ${expected}, got ${actual}`,
    );
  }
}
