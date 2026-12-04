import { listProjectFiles } from "@/lib/chess-files";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const files = await listProjectFiles();

  return (
    <main className="mx-auto max-w-3xl px-5 py-10">
      <p className="text-sm uppercase tracking-widest text-slate-500">Python + browser app</p>
      <h1 className="mt-2 text-4xl font-semibold text-slate-950">Chess Analyzer for any UCI engine</h1>
      <p className="mt-4 text-slate-700">
        The analysis app is a Python program (Flask + python-chess) that drives local UCI engines, so it
        runs on your own machine rather than in this preview. Download the files below (they live in the{" "}
        <code className="rounded bg-slate-200 px-1">chess-analyzer/</code> folder of this project) and run it on Windows.
      </p>

      <section className="mt-8 rounded-2xl bg-white p-6 shadow-sm">
        <h2 className="text-lg font-semibold">Run it</h2>
        <pre className="mt-3 overflow-x-auto rounded-lg bg-slate-900 p-4 text-sm text-slate-100">{`cd chess-analyzer
py -m pip install -r requirements.txt
py server.py --open`}</pre>
        <p className="mt-3 text-slate-700">
          Open <code className="rounded bg-slate-200 px-1">http://localhost:8000</code> on the PC. For a phone on the same
          Wi-Fi, open the <em>Phone / LAN</em> address the console prints (for example{" "}
          <code className="rounded bg-slate-200 px-1">http://192.168.1.23:8000</code>) and allow Python through the Windows
          Firewall for private networks if asked.
        </p>
      </section>

      <section className="mt-6 rounded-2xl bg-white p-6 shadow-sm">
        <h2 className="text-lg font-semibold">Add a new engine</h2>
        <p className="mt-2 text-slate-700">
          Drop the engine&apos;s <code className="rounded bg-slate-200 px-1">.exe</code> into{" "}
          <code className="rounded bg-slate-200 px-1">engines/</code> and press <strong>Reload engines</strong> in the UI — no
          restart, no code changes. Engines elsewhere on disk can be added with{" "}
          <code className="rounded bg-slate-200 px-1">CHESS_ENGINE_DIRS</code>,{" "}
          <code className="rounded bg-slate-200 px-1">CHESS_ENGINES</code> or <code className="rounded bg-slate-200 px-1">engines.json</code>.
          Patricia and Reckless are pre-configured in <code className="rounded bg-slate-200 px-1">engines.json</code> only.
        </p>
      </section>

      <section className="mt-6 rounded-2xl bg-white p-6 shadow-sm">
        <h2 className="text-lg font-semibold">Files</h2>
        <ul className="mt-3 divide-y divide-slate-100">
          {files.map((f) => (
            <li key={f} className="flex items-center justify-between py-2 text-sm">
              <code>{f}</code>
              <a className="text-blue-600 hover:underline" href={`/api/chess-files?file=${encodeURIComponent(f)}`}>
                download
              </a>
            </li>
          ))}
        </ul>
      </section>
    </main>
  );
}
