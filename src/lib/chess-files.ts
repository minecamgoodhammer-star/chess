import { promises as fs } from "node:fs";
import path from "node:path";

export const PROJECT_DIR = path.join(/*turbopackIgnore: true*/ process.cwd(), "chess-analyzer");

const SKIP = new Set(["__pycache__", "data", ".venv", "node_modules"]);

/** Recursively list the Python project's files as POSIX-style relative paths. */
export async function listProjectFiles(dir = PROJECT_DIR, prefix = ""): Promise<string[]> {
  const out: string[] = [];
  let entries;
  try {
    entries = await fs.readdir(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const e of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    if (SKIP.has(e.name) || e.name.endsWith(".pyc")) continue;
    const rel = prefix ? `${prefix}/${e.name}` : e.name;
    if (e.isDirectory()) out.push(...(await listProjectFiles(path.join(dir, e.name), rel)));
    else out.push(rel);
  }
  return out;
}
