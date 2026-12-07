import { useEffect, useState } from "react";
import { Link } from "react-router";
import { describeApiError, getStoryline, type StorylineEntry, type StorylineLocation } from "../api/client";

function Evidence({ location, projectId }: { location: StorylineLocation; projectId: string }) {
  return (
    <details className="storyline-evidence">
      <summary>{location.scene_position}장면 · {location.scene_title}</summary>
      <blockquote>{location.quote}</blockquote>
      <Link to={`/projects/${encodeURIComponent(projectId)}/drafts/${encodeURIComponent(location.draft_id)}`}>
        {location.scene_title} 원고 열기
      </Link>
    </details>
  );
}

function groupByChapter(entries: StorylineEntry[]) {
  const chapters = new Map<string | null, { title: string; entries: StorylineEntry[] }>();
  for (const entry of entries) {
    const origin = entry.origin;
    const key = origin?.chapter_id ?? null;
    let chapter = chapters.get(key);
    if (chapter === undefined) {
      chapter = {
        title: origin === null ? "회차를 확인할 수 없는 항목"
          : `${origin.chapter_position}화 · ${origin.chapter_title}`,
        entries: [],
      };
      chapters.set(key, chapter);
    }
    chapter.entries.push(entry);
  }
  return chapters;
}

export function StorylinePage({ projectId }: { projectId: string }) {
  const [entries, setEntries] = useState<StorylineEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    getStoryline(projectId)
      .then((response) => { if (active) setEntries(response.entries); })
      .catch((cause: unknown) => { if (active) setError(describeApiError(cause)); });
    return () => { active = false; };
  }, [projectId]);

  return (
    <section className="overview-section" aria-labelledby="storyline-heading">
      <h2 id="storyline-heading">스토리라인</h2>
      {error !== null && <p className="alert" role="alert">{error}</p>}
      {entries === null && error === null && <p role="status">스토리라인을 불러오는 중…</p>}
      {entries?.length === 0 && <p className="status-copy">승인된 사건이나 떡밥이 아직 없습니다.</p>}
      {entries !== null && (
        <div className="storyline">
          {Array.from(groupByChapter(entries), ([key, chapter]) => (
            <section className="storyline-chapter" key={key ?? "unplaced"}>
              <h3>{chapter.title}</h3>
              <ul className="memory-list">
                {chapter.entries.map((entry) => (
                  <li className="memory-item" key={entry.memory_id}>
                    <div className="memory-item-head">
                      <span>{entry.kind === "event" ? "사건" : "떡밥"}</span>
                      <strong>{entry.text}</strong>
                    </div>
                    {entry.origin && <Evidence location={entry.origin} projectId={projectId} />}
                    {entry.kind === "open_question" && (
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
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </section>
  );
}
