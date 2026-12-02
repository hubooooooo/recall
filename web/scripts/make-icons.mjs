// Draw the home-screen icons (static/brain/icon-180.png, icon-512.png) from the pixel cat in
// src/components/Logo.tsx: a dark rounded tile with the cat in white, every pixel of the cat a
// whole number of image pixels. Run with `npm run icons` after changing the mark.
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { crc32, deflateSync } from "node:zlib";

const source = readFileSync(fileURLToPath(new URL("../src/components/Logo.tsx", import.meta.url)), "utf8");
const rows = [...source.match(/LOGO_ROWS = \[([\s\S]*?)\];/)[1].matchAll(/"([.#]+)"/g)].map((m) => m[1]);
if (!rows.length || rows.some((r) => r.length !== rows[0].length)) throw new Error("make-icons: could not read LOGO_ROWS");

const TILE = [0x1d, 0x1c, 0x1a];  // --color-ink, the tile behind the mark in the page
const MARK = [0xff, 0xff, 0xff];
const CORNER = 0.22;              // corner radius as a share of the side (the old icon's shape)
const FILL = 0.62;                // how much of the width the cat may take

function chunk(type, data) {
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc32(body), body.length + 4);
  return out;
}

function icon(size) {
  const pixel = Math.floor((size * FILL) / rows[0].length);
  const left = Math.round((size - rows[0].length * pixel) / 2), top = Math.round((size - rows.length * pixel) / 2);
  const radius = size * CORNER;
  // Share of a pixel inside the rounded square: 4x4 samples, which only matters at the corners.
  const inside = (x, y) => {
    const dx = Math.max(radius - x, x - (size - radius), 0), dy = Math.max(radius - y, y - (size - radius), 0);
    return dx * dx + dy * dy <= radius * radius;
  };
  const raw = Buffer.alloc(size * (size * 4 + 1));
  for (let y = 0; y < size; y++) {
    const line = y * (size * 4 + 1);  // each line starts with its filter byte: 0, none
    for (let x = 0; x < size; x++) {
      let covered = 0;
      for (let sy = 0; sy < 4; sy++) for (let sx = 0; sx < 4; sx++) covered += inside(x + (sx + 0.5) / 4, y + (sy + 0.5) / 4);
      const row = rows[Math.floor((y - top) / pixel)], on = row && row[Math.floor((x - left) / pixel)] === "#" && x >= left;
      const at = line + 1 + x * 4;
      (on ? MARK : TILE).forEach((value, n) => { raw[at + n] = value; });
      raw[at + 3] = Math.round((covered / 16) * 255);
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header.set([8, 6, 0, 0, 0], 8);  // 8 bits per channel, RGBA
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", header),
    chunk("IDAT", deflateSync(raw, { level: 9 })), chunk("IEND", Buffer.alloc(0))]);
}

for (const size of [180, 512]) {
  const path = fileURLToPath(new URL(`../../static/brain/icon-${size}.png`, import.meta.url));
  writeFileSync(path, icon(size));
  console.log(`make-icons: ${path}`);
}
