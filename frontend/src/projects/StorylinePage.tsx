import { useEffect, useState } from "react";
import { Link } from "react-router";
import { ApiError, describeApiError, getStoryline, putStorylineResolutionPlan, type StorylineEntry, type StorylineLocation } from "../api/client";

function Evidence({ location, projectId, showChapter }: {
  location: StorylineLocation;
  projectId: string;
  showChapter?: boolean;
}) {
  return (
    <details className="storyline-evidence">
      <summary>{showChapter && `${location.chapter_position}화 · `}{location.scene_position}장면 · {location.scene_title}</summary>
      <blockquote>{location.quote}</blockquote>
      <Link to={`/projects/${encodeURIComponent(projectId)}/drafts/${encodeURIComponent(location.draft_id)}`}>
        {location.scene_title} 원고 열기
      </Link>
    </details>
  );
}

function groupStoryline(entries: StorylineEntry[], byPlan: boolean) {
  const chapters = new Map<string | number | null, { title: string; entries: StorylineEntry[] }>();
  const ordered = byPlan ? [...entries].sort((a, b) =>
    (a.planned_resolution_chapter ?? Number.POSITIVE_INFINITY) -
    (b.planned_resolution_chapter ?? Number.POSITIVE_INFINITY)) : entries;
  for (const entry of ordered) {
    const origin = entry.origin;
    const planned = entry.planned_resolution_chapter ?? null;
    const key = byPlan ? planned : origin?.chapter_id ?? null;
    let chapter = chapters.get(key);
    if (chapter === undefined) {
      chapter = {
        title: byPlan ? (planned === null ? "회수 예정이 없는 항목" : `${planned}화`)
          : (origin === null ? "회차를 확인할 수 없는 항목" : `${origin.chapter_position}화 · ${origin.chapter_title}`),
        entries: [],
      };
      chapters.set(key, chapter);
    }
    chapter.entries.push(entry);
  }
  return chapters;
}

function ResolutionPlan({ projectId, entry, editable, onSave }: {
  projectId: string;
  entry: StorylineEntry;
  editable: boolean;
  onSave: (memoryId: string, chapter: number | null) => void;
}) {
  const planned = entry.planned_resolution_chapter ?? null;
  const [input, setInput] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(chapter: number | null) {
    setSaving(true);
    setError(null);
    try {
      const saved = await putStorylineResolutionPlan(projectId, entry.memory_id, chapter);
      setInput(null);
      onSave(entry.memory_id, saved.planned_resolution_chapter);
    } catch (cause: unknown) {
      setError(cause instanceof ApiError && cause.status === 409
        ? "작품 또는 떡밥 상태가 바뀌었습니다. 화면을 새로고침한 뒤 다시 시도해 주세요."
        : describeApiError(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      {planned !== null && <p>{planned}화 회수 예정</p>}
      {editable && (input === null ? (
        <button type="button" onClick={() => setInput(planned?.toString() ?? "")}>
          {planned === null ? "회수 예정 입력" : "회수 예정 변경"}
        </button>
      ) : (
        <form className="storyline-plan-form" onSubmit={(event) => {
          event.preventDefault();
          const chapter = Number(input);
          if (!saving && Number.isSafeInteger(chapter) && chapter > 0) void save(chapter);
        }}>
          <label>
            회수 예정 회차
            <input type="number" min={1} max={Number.MAX_SAFE_INTEGER} step={1} required
              value={input} onChange={(event) => setInput(event.target.value)} disabled={saving} />
          </label>
          <button type="submit" disabled={saving}>{saving ? "저장 중…" : "저장"}</button>
          {planned !== null && <button type="button" disabled={saving} onClick={() => void save(null)}>예정 지우기</button>}
          <button type="button" disabled={saving} onClick={() => { setInput(null); setError(null); }}>취소</button>
        </form>
      ))}
      {error !== null && <p role="alert" className="alert">{error}</p>}
    </>
  );
}

export function StorylinePage({ projectId }: { projectId: string }) {
  const [entries, setEntries] = useState<StorylineEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [canEdit, setCanEdit] = useState(false);
  const [sort, setSort] = useState("manuscript");
  const [feedback, setFeedback] = useState("");

  useEffect(() => {
    let active = true;
    getStoryline(projectId)
      .then((response) => {
        if (active) {
          setEntries(response.entries);
          setCanEdit(response.can_edit_resolution_plans);
        }
      })
      .catch((cause: unknown) => { if (active) setError(describeApiError(cause)); });
    return () => { active = false; };
  }, [projectId]);

  function updatePlan(memoryId: string, chapter: number | null) {
    setEntries((previous) => previous?.map((entry) => entry.memory_id === memoryId
      ? { ...entry, planned_resolution_chapter: chapter } : entry) ?? null);
    setFeedback(chapter === null ? "회수 예정을 지웠습니다." : `${chapter}화로 회수 예정을 저장했습니다.`);
  }

  return (
    <section className="overview-section" aria-labelledby="storyline-heading">
      <h2 id="storyline-heading">스토리라인</h2>
      {error !== null && <p className="alert" role="alert">{error}</p>}
      {entries === null && error === null && <p role="status">스토리라인을 불러오는 중…</p>}
      {entries?.length === 0 && <p className="status-copy">승인된 사건이나 떡밥이 아직 없습니다.</p>}
      {entries !== null && entries.length > 0 && (
        <>
          <label className="storyline-sort">
            스토리라인 정렬
            <select value={sort} onChange={(event) => setSort(event.target.value)}>
              <option value="manuscript">원고 회차순</option>
              <option value="planned">회수 예정순</option>
            </select>
          </label>
          {feedback && <p className="status-copy" role="status">{feedback}</p>}
          <div className="storyline">
            {Array.from(groupStoryline(entries, sort === "planned"), ([key, chapter]) => (
              <section className="storyline-chapter" key={key ?? "unplaced"}>
                <h3>{chapter.title}</h3>
                <ul className="memory-list">
                  {chapter.entries.map((entry) => (
                    <li className="memory-item" key={entry.memory_id}>
                      <div className="memory-item-head">
                        <span>{entry.kind === "event" ? "사건" : "떡밥"}</span>
                        <strong>{entry.text}</strong>
                      </div>
                      {entry.origin && <Evidence location={entry.origin} projectId={projectId} showChapter={sort === "planned"} />}
                      {entry.kind === "open_question" && (
                        <>
                          <ResolutionPlan projectId={projectId} entry={entry} editable={canEdit} onSave={updatePlan} />
                          <div className="storyline-resolution">
                            {entry.resolution && entry.chapter_gap != null ? (
                              <strong>{entry.chapter_gap === 0 ? "같은 회차에서 회수"
                                : `${entry.resolution.chapter_position}화에서 회수 · ${Math.abs(entry.chapter_gap)}화 ${entry.chapter_gap < 0 ? "앞" : "뒤"}`}</strong>
                            ) : (
                              <strong>{entry.answer ? "회수 회차 확인 불가" : "미회수"}</strong>
                            )}
                            {entry.answer && <p>{entry.answer}</p>}
                            {entry.resolution && <Evidence location={entry.resolution} projectId={projectId} />}
                          </div>
                        </>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        </>
      )}
    </section>
  );
}
