import { Bot } from "lucide-react";
import { useEffect, useState } from "react";
import { useLocalState } from "../hooks/useLocalState";
import { api } from "../lib/backend";
import insights from "../data/paperInsights.json";
export type PaperAnswer = { text: string; model: string; family?: string };
export type PaperQuestion = { id: string; text: string; answer?: PaperAnswer };
type AnswerResponse = { answer: string; model: string; model_family?: string };
export default function PaperQuestions({ paperId }: { paperId: string }) {
  // Start the revised conversation with the curated example, clearing old test questions.
  const [questions, setQuestions] = useLocalState<
    Record<string, PaperQuestion[]>
  >("ss-paper-questions-v2", {});
  const [draft, setDraft] = useState("");
  // Requests in flight in this tab; a question without an answer otherwise stays "saved".
  const [asking, setAsking] = useState<string[]>([]);
  useEffect(() => {
    try {
      localStorage.removeItem("ss-paper-questions");
    } catch {
      /* Storage may be unavailable. */
    }
  }, []);
  const insight = insights[paperId as keyof typeof insights];
  const ask = async (q: PaperQuestion) => {
    setAsking((a) => [...a, q.id]);
    try {
      const r = await api<AnswerResponse>(`/papers/${paperId}/questions`, {
        question: q.text,
      });
      const answer = { text: r.answer, model: r.model, family: r.model_family };
      setQuestions((old) => ({
        ...old,
        [paperId]: (old[paperId] || []).map((x) =>
          x.id === q.id ? { ...x, answer } : x,
        ),
      }));
    } catch {
      /* No Q&A backend (e.g. GitHub Pages): keep the question saved. */
    } finally {
      setAsking((a) => a.filter((id) => id !== q.id));
    }
  };
  return (
    <>
      <h3>
        Discussion <Bot size={16} />
      </h3>
      <p className="qa-intro">Ask a question. Explore the paper with AI.</p>
      {insight && (
        <article className="qa-example">
          <div className="qa-question">
            <strong>{insight.sampleUser}</strong>
            <p>
              <b>Q.</b> {insight.sampleQuestion}
            </p>
          </div>
          <div className="qa-answer">
            <strong>
              <Bot size={14} /> ScholarShorts AI
            </strong>
            <p>{insight.sampleAnswer}</p>
          </div>
        </article>
      )}
      <div className="qa-thread" aria-live="polite">
        {(questions[paperId] || []).map((q) => (
          <article className="qa-question" key={q.id}>
            <strong>You</strong>
            <p>
              <b>Q.</b> {q.text}
            </p>
            {q.answer ? (
              <div className="qa-answer qa-live-answer">
                <strong>
                  <Bot size={14} /> ScholarShorts AI
                </strong>
                <p>{q.answer.text}</p>
                <small>
                  {q.answer.model}
                  {q.answer.family ? ` · ${q.answer.family} model` : ""} ·
                  numbers and sections checked against the paper
                </small>
              </div>
            ) : asking.includes(q.id) ? (
              <div className="qa-pending">
                <Bot size={14} /> Reading the paper…
              </div>
            ) : (
              <div className="qa-pending">
                <Bot size={14} /> Saved · AI replies coming soon
              </div>
            )}
          </article>
        ))}
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!draft.trim()) return;
          const q = { id: crypto.randomUUID(), text: draft.trim() };
          setQuestions((old) => ({
            ...old,
            [paperId]: [...(old[paperId] || []), q],
          }));
          setDraft("");
          void ask(q);
        }}
      >
        <label>
          Question
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="What would you like to understand?"
            maxLength={2000}
          />
        </label>
        <button className="primary" disabled={!draft.trim()}>
          Save question
        </button>
      </form>
    </>
  );
}
