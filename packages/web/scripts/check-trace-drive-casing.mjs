#!/usr/bin/env node
// Fails when a build's `.next/trace` lists one module path under two Windows
// drive-letter casings (`c:\...` and `C:\...`). Webpack keys modules by path
// string, so the two spellings become two modules and the bundle ships the
// file twice (for swr: two caches). See next.config.ts. Run after `npm run build`.
//
//   node scripts/check-trace-drive-casing.mjs [path/to/trace]
//
// Exits 0 when there is no trace path with a drive letter (macOS, Linux).

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const DRIVE_PATH = /(?:^|[!=])([A-Za-z]):([\\/][^!?|]+)/g;

/**
 * Module paths (from the trace's `build-module*` events) that appear under more
 * than one drive casing, spelled with an uppercase drive.
 * @param {string} traceText contents of `.next/trace` (one JSON array per line)
 * @returns {string[]}
 */
export function findDriveCasingDuplicates(traceText) {
  const spellings = new Map();
  for (const line of traceText.split("\n")) {
    if (!line.trim()) continue;
    for (const event of JSON.parse(line)) {
      const name = event.tags?.name;
      if (!event.name?.startsWith("build-module") || typeof name !== "string") continue;
      for (const [, drive, rest] of name.matchAll(DRIVE_PATH)) {
        const key = drive.toUpperCase() + ":" + rest;
        if (!spellings.has(key)) spellings.set(key, new Set());
        spellings.get(key).add(drive);
      }
    }
  }
  return [...spellings].filter(([, drives]) => drives.size > 1).map(([key]) => key);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const tracePath =
    process.argv[2] ?? path.join(path.dirname(fileURLToPath(import.meta.url)), "..", ".next", "trace");
  const duplicates = findDriveCasingDuplicates(readFileSync(tracePath, "utf8"));
  if (duplicates.length > 0) {
    console.error(
      `${duplicates.length} module path(s) appear under two drive casings in ${tracePath}:`,
    );
    for (const p of duplicates.slice(0, 20)) console.error(`  ${p}`);
    process.exit(1);
  }
  console.log(`OK: no module path appears under two drive casings in ${tracePath}.`);
}
