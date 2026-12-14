import { useEffect, useState } from "react";
import BackendJobs from "../components/BackendJobs";
import {
  api,
  importArxiv,
  uploadPdf,
  type BackendConfig,
  type ImportedPaper,
} from "../lib/backend";

type ServerPreset = { preset_id: string; name: string };

// Owner-only console for the generation module. Not linked from the consumer app
// (PROJECT_BRIEF §212 removed generation UI there); reachable at /generate.html in dev.
export default function GenerationConsole() {
  const [config, setConfig] = useState<BackendConfig | null>(null);
  const [presets, setPresets] = useState<ServerPreset[]>([]);
  const [preset, setPreset] = useState("reference_quality_ko");
  const [papers, setPapers] = useState<ImportedPaper[]>([]);
  const [catalogueRefs, setCatalogueRefs] = useState<ImportedPaper[]>([]);
  const [arxiv, setArxiv] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [sourceUrl, setSourceUrl] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function load() {
    try {
      const [c, p, list] = await Promise.all([
        api<BackendConfig>("/config"),
        api<ServerPreset[]>("/presets"),
        api<ImportedPaper[]>("/papers"),
      ]);
      setConfig(c);
      setPresets(p);
      setPapers(list);
      setError("");
    } catch (e) {
      setError(
        `백엔드 연결 실패: ${(e as Error).message}. docs/BACKEND.md 순서로 API를 실행하세요.`,
      );
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function run(label: string, task: () => Promise<unknown>) {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      await task();
      setMessage(label);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function generate(paperId: string) {
    const full = (await api<Record<string, unknown>[]>("/presets")).find(
      (p) => p.preset_id === preset,
    );
    if (!full) throw new Error("Preset not found");
    await api(`/papers/${paperId}/shorts`, { preset: full });
  }

  return (
    <div className="ops">
      <header>
        <h1>ScholarShorts · Generation console</h1>
        <p className="muted">
          Owner tool. 실제 API 비용이 발생합니다. 키는 backend/.env에만 둡니다.
        </p>
      </header>

      <section>
        <h2>Readiness</h2>
        {config ? (
          <>
            <p>
              Providers:{" "}
              {Object.entries(config.providers)
                .map(([k, v]) => `${k} ${v ? "✓" : "✗"}`)
                .join(" · ")}
            </p>
            {config.blockers.length ? (
              <ul className="ops-blockers">
                {config.blockers.map((b) => (
                  <li key={b}>{b}</li>
                ))}
              </ul>
            ) : (
              <p>모든 의존성이 준비되었습니다.</p>
            )}
          </>
        ) : (
          <p className="muted">확인 중…</p>
        )}
      </section>

      <section>
        <h2>1 · 논문 가져오기</h2>
        <form
          className="ops-row"
          onSubmit={(e) => {
            e.preventDefault();
            run("arXiv 논문을 가져왔습니다.", async () => {
              const r = await importArxiv(arxiv.trim());
              if (r.catalogue)
                setCatalogueRefs((old) => [
                  ...old.filter((p) => p.id !== r.id),
                  { ...r, title: `카탈로그 논문 ${r.id}`, source: "catalogue" },
                ]);
            });
          }}
        >
          <input
            aria-label="arXiv ID or URL"
            placeholder="arXiv ID 또는 URL (예: 2401.12345)"
            value={arxiv}
            onChange={(e) => setArxiv(e.target.value)}
          />
          <button disabled={busy || !arxiv.trim()}>Import arXiv</button>
        </form>
        <form
          className="ops-row"
          onSubmit={(e) => {
            e.preventDefault();
            if (file)
              run("PDF를 가져왔습니다.", () => uploadPdf(file, sourceUrl.trim(), title.trim()));
          }}
        >
          <input
            aria-label="PDF file"
            type="file"
            accept="application/pdf"
            onChange={(e) => setFile(e.target.files?.[0] || null)}
          />
          <input
            aria-label="Source URL"
            placeholder="원문 출처 URL (필수)"
            value={sourceUrl}
            onChange={(e) => setSourceUrl(e.target.value)}
          />
          <input
            aria-label="Title override"
            placeholder="제목 (선택)"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
          <button disabled={busy || !file || !sourceUrl.trim()}>Upload PDF</button>
        </form>
        {message && <p className="ops-ok">{message}</p>}
        {error && <p className="notice">{error}</p>}
      </section>

      <section>
        <h2>2 · Shorts 생성</h2>
        <label className="ops-row">
          Preset
          <select value={preset} onChange={(e) => setPreset(e.target.value)}>
            {presets.map((p) => (
              <option key={p.preset_id} value={p.preset_id}>
                {p.name} ({p.preset_id})
              </option>
            ))}
          </select>
        </label>
        {!papers.length && (
          <p className="muted">가져온 논문이 없습니다. 카탈로그 논문은 기존 ID로도 생성할 수 있습니다.</p>
        )}
        {[...catalogueRefs, ...papers].map((p) => (
          <article key={p.id} className="ops-paper">
            <div>
              <strong>{p.title}</strong>
              <p className="muted">
                {p.id} · {p.source} · {p.pages ?? "?"} pages
                {p.url && (
                  <>
                    {" · "}
                    <a href={p.url} target="_blank" rel="noreferrer">
                      source ↗
                    </a>
                  </>
                )}
              </p>
            </div>
            <button
              disabled={busy || !!config?.blockers.length}
              title={config?.blockers.join("\n")}
              onClick={() => run("생성 작업을 큐에 넣었습니다.", () => generate(p.id))}
            >
              Generate
            </button>
          </article>
        ))}
      </section>

      <section>
        <h2>3 · 작업 / 미리보기</h2>
        <BackendJobs onPublished={load} />
      </section>
    </div>
  );
}
