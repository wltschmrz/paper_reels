import { useEffect, useState } from "react";
import { api, type JobDiagnostics, type RemoteJob } from "../lib/backend";
export default function BackendJobs({
  onPublished,
}: {
  onPublished: () => void;
}) {
  const [jobs, setJobs] = useState<RemoteJob[]>([]);
  const [error, setError] = useState("");
  const [diag, setDiag] = useState<Record<string, JobDiagnostics>>({});
  async function toggleDiagnostics(id: string) {
    if (diag[id]) {
      const { [id]: _, ...rest } = diag;
      setDiag(rest);
      return;
    }
    try {
      const d = await api<JobDiagnostics>(`/jobs/${id}/diagnostics`);
      setDiag((old) => ({ ...old, [id]: d }));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function refresh() {
    try {
      setJobs(await api<RemoteJob[]>("/jobs"));
      setError("");
    } catch {
      setError(
        "백엔드 연결 전입니다. 서버 실행 및 키 설정은 docs/BACKEND.md를 참고하세요.",
      );
    }
  }
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, []);
  async function action(id: string, name: string) {
    try {
      await api(`/jobs/${id}/${name}`, {});
      await refresh();
      if (name === "publish") onPublished();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <section className="backend-jobs">
      <h3>Server generation jobs</h3>
      {error && <p className="notice">{error}</p>}
      {!error && !jobs.length && (
        <p className="muted">아직 서버 생성 요청이 없습니다.</p>
      )}
      {jobs.map((j) => (
        <article className="job" key={j.id}>
          <span className="eyebrow">
            {j.status} · {j.stage || "waiting"}
          </span>
          <h3>
            {j.preset.name} ·{" "}
            {j.paper_id.startsWith("pdf-") ? `PDF ${j.paper_id}` : `arXiv:${j.paper_id}`}
          </h3>
          <progress max={1} value={j.progress} />
          <p>
            {Math.round(j.progress * 100)}% · 실제 사용 토큰{" "}
            {j.usage
              .reduce((n, u) => n + u.input_tokens + u.output_tokens, 0)
              .toLocaleString()}
          </p>
          {j.error && <p className="notice">{j.error}</p>}
          {["failed", "needs_review", "cancelled"].includes(j.status) && (
            <button className="text-button" onClick={() => toggleDiagnostics(j.id)}>
              {diag[j.id] ? "진단 닫기" : "실패 원인 / 진단 보기"}
            </button>
          )}
          {diag[j.id] && (
            <div className="job-diagnostics">
              {diag[j.id].error ? (
                <p>
                  <strong>
                    [{diag[j.id].error!.category}] {diag[j.id].error!.stage}
                  </strong>{" "}
                  — {diag[j.id].error!.hint}
                </p>
              ) : (
                <p className="muted">구조화된 오류 기록이 없습니다.</p>
              )}
              <p className="muted">
                완료 단계:{" "}
                {Object.entries(diag[j.id].artifacts)
                  .filter(([, ok]) => ok)
                  .map(([k]) => k)
                  .join(" → ") || "없음"}
              </p>
              {diag[j.id].error && <pre>{diag[j.id].error!.message}</pre>}
              {Object.entries(diag[j.id].render_errors).map(([k, v]) => (
                <details key={k}>
                  <summary>render stderr · {k}</summary>
                  <pre>{v}</pre>
                </details>
              ))}
              {diag[j.id].log_tail && (
                <details>
                  <summary>worker.log (마지막 줄)</summary>
                  <pre>{diag[j.id].log_tail}</pre>
                </details>
              )}
            </div>
          )}
          {j.status === "published" && (
            <video
              className="job-preview"
              controls
              playsInline
              preload="metadata"
              src={`/api/media/${j.id}/short.mp4`}
            />
          )}
          {["queued", "running"].includes(j.status) && (
            <button
              className="secondary"
              onClick={() => action(j.id, "cancel")}
            >
              Cancel server job
            </button>
          )}
          {["failed", "cancelled"].includes(j.status) && (
            <button className="secondary" onClick={() => action(j.id, "retry")}>
              Retry server job
            </button>
          )}
          {j.status === "needs_review" && (
            <>
              <video
                className="job-preview"
                controls
                playsInline
                preload="metadata"
                src={`/api/jobs/${j.id}/preview/short.mp4`}
              />
              <a
                className="text-button"
                href={`/api/jobs/${j.id}/preview/short.mp4`}
                target="_blank"
                rel="noreferrer"
              >
                생성 영상 검토 ↗
              </a>
              <a
                className="text-button"
                href={`/api/jobs/${j.id}/validation`}
                target="_blank"
                rel="noreferrer"
              >
                검증 보고서 ↗
              </a>
              <button
                className="secondary"
                onClick={() => action(j.id, "publish")}
              >
                Review complete · Publish
              </button>
              <p className="muted">
                필수 검증이 모두 통과한 영상만 게시됩니다.
              </p>
            </>
          )}
        </article>
      ))}
    </section>
  );
}
