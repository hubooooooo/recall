import { cn } from "@/lib/utils";

/** Recall's mark: a pixel cat, one character per pixel. scripts/make-icons.mjs reads these rows
 *  to draw the home-screen icons, so the page and the icons cannot drift apart. */
export const LOGO_ROWS = [
  "...............#.......#..",
  "..............###.....###.",
  ".............##.#....##.#.",
  "............##..##..##..#.",
  "...........##..########.#.",
  ".........################.",
  "........#################.",
  ".......##################.",
  ".......##################.",
  ".......###################",
  ".#####.###################",
  "##############...####...##",
  "##########################",
  "###...####################",
  ".........################.",
  "...........#############..",
];
const WIDTH = LOGO_ROWS[0].length, HEIGHT = LOGO_ROWS.length;
// One rectangle per run of pixels in a row.
const PATH = LOGO_ROWS.map((row, y) => [...row.matchAll(/#+/g)]
  .map((run) => `M${run.index} ${y}h${run[0].length}v1h-${run[0].length}z`).join("")).join("");

/** The mark on its dark tile. ``pixel`` is the size of one of the cat's pixels in CSS pixels:
 *  whole or half numbers keep its edges sharp. The tile's size and corners come from className. */
export function Logo({ pixel = 1, className }: { pixel?: number; className?: string }) {
  return (
    <span className={cn("grid shrink-0 place-items-center bg-ink text-white", className)}>
      <svg width={WIDTH * pixel} height={HEIGHT * pixel} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} shapeRendering="crispEdges"
        fill="currentColor" aria-hidden="true">
        <path d={PATH} />
      </svg>
    </span>
  );
}
