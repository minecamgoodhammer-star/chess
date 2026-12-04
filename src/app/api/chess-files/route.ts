import { promises as fs } from "node:fs";
import path from "node:path";
import { listProjectFiles, PROJECT_DIR } from "@/lib/chess-files";

export const dynamic = "force-dynamic";

// GET /api/chess-files?file=server.py  -> download one file of the Python project
// GET /api/chess-files                 -> JSON list of files
export async function GET(request: Request) {
  const file = new URL(request.url).searchParams.get("file");
  const files = await listProjectFiles();
  if (!file) return Response.json({ files });
  if (!files.includes(file)) return new Response("Not found", { status: 404 });
  const data = await fs.readFile(path.join(PROJECT_DIR, file));
  const type = file.endsWith(".json") ? "application/json" : "text/plain; charset=utf-8";
  return new Response(new Uint8Array(data), {
    headers: {
      "Content-Type": type,
      "Content-Disposition": `attachment; filename="${path.basename(file)}"`,
    },
  });
}
