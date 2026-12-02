// After `vite build` (which keeps the previous build's files, see vite.config.ts): remove the hashed
// files in static/app/assets that the current build stopped using more than a week ago. A page
// opened before a deploy keeps loading its pages for that week; the folder does not grow forever.
// When each file was first found unused is kept in web/.retired-assets.json (a file missing from it
// counts as retired now, so losing that record only delays the clean-up).
import { existsSync, readdirSync, readFileSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const OUT = fileURLToPath(new URL("../../static/app/", import.meta.url));
const ASSETS = join(OUT, "assets");
const RECORD = fileURLToPath(new URL("../.retired-assets.json", import.meta.url));
const KEEP_MS = 7 * 24 * 3600 * 1000;

const files = readdirSync(ASSETS).filter((name) => !name.startsWith(".") && statSync(join(ASSETS, name)).isFile());
const index = readFileSync(join(OUT, "index.html"), "utf8");

// In use: named by index.html, or by a file in use (lazy pages, shared chunks, fonts in the CSS…).
const used = new Set();
const queue = [index];
while (queue.length) {
  const text = queue.pop();
  for (const name of files) {
    if (used.has(name) || !text.includes(name)) continue;
    used.add(name);
    if (/\.(js|mjs|css)$/.test(name)) queue.push(readFileSync(join(ASSETS, name), "utf8"));
  }
}
if (!used.size) {
  console.error("prune-assets: index.html names no file in assets/, leaving everything in place");
  process.exit(0);
}

let retired = {};
try {
  if (existsSync(RECORD)) retired = JSON.parse(readFileSync(RECORD, "utf8"));
} catch {
  retired = {};
}

const now = Date.now();
const still = {};
let removed = 0;
for (const name of files) {
  if (used.has(name)) continue;
  const since = Number(retired[name]) || now;
  if (now - since >= KEEP_MS) {
    unlinkSync(join(ASSETS, name));
    removed += 1;
  } else {
    still[name] = since;
  }
}
writeFileSync(RECORD, JSON.stringify(still, Object.keys(still).sort(), 2) + "\n");
console.log(`prune-assets: ${used.size} in use, ${Object.keys(still).length} from earlier builds kept, ${removed} removed`);
