import { artifactDownloadUrl, type ArtifactItem } from "../../api";
import { ResultSection } from "./ResultSection";
import { humanize } from "./tableViewData";

const RUN_RECORDS = "Run records";
const SECTIONS: readonly { label: string; types: readonly string[] }[] = [
  { label: "Data", types: ["raw_data", "processed_data", "derived_data"] },
  { label: "Models", types: ["model_result", "model_checks", "model_diagnostic", "post_estimation", "p7_analysis"] },
  { label: "Tests and summaries", types: ["statistical_test", "statistical_exploration"] },
  { label: "Reports and exports", types: ["report", "table_export", "transcript"] },
];
const LONG_HASH = /(?:sha256:)?[0-9a-f]{16,}/gi;

/** A name to read plus the start of any content hash, which tells apart two files of the same kind. */
export function rawFileName(item: ArtifactItem): { name: string; mark: string | null; format: string } {
  const file = item.path.split("/").pop() ?? item.artifact_id;
  const dot = file.lastIndexOf(".");
  const hash = item.artifact_id.match(LONG_HASH)?.[0].replace(/^sha256:/, "") ?? null;
  const extension = dot > 0 ? file.slice(dot) : "";
  const id = extension && item.artifact_id.endsWith(extension) ? item.artifact_id.slice(0, -extension.length) : item.artifact_id;
  const plain = id.replace(LONG_HASH, "").replace(/[_\-:]+$/g, "").replace(/[_-]{2,}/g, "_");
  return {
    name: humanize(plain || item.artifact_type),
    mark: hash ? hash.slice(0, 6) : null,
    format: extension ? extension.slice(1).toUpperCase() : "FILE",
  };
}

export function RawFiles({ items, projectRoot, runId, id }: { items: readonly ArtifactItem[]; projectRoot: string; runId: string; id?: string }) {
  if (items.length === 0) return null;
  const known = new Set(SECTIONS.flatMap((section) => section.types));
  const sections = [
    ...SECTIONS.map(({ label, types }) => ({ label, files: items.filter((item) => types.includes(item.artifact_type)) })),
    { label: RUN_RECORDS, files: items.filter((item) => !known.has(item.artifact_type)) },
  ].filter((section) => section.files.length > 0);
  return (
    <ResultSection id={id} testId="table-view-artifacts" title="Raw files" count={items.length} collapsed hint="The files this run saved, exactly as stored. Results on this page are read from them.">
      <div className="rs-files">
        {sections.map((section) => (
          <div key={section.label} className="rs-files__group">
            <h4>{section.label}</h4>
            <ul>
              {section.files.map((item) => {
                const { name, mark, format } = rawFileName(item);
                const url = artifactDownloadUrl(projectRoot, runId, item.artifact_id);
                return (
                  <li key={item.artifact_id} title={item.path}>
                    <a href={url} target="_blank" rel="noreferrer" aria-label={`Open ${item.artifact_id}`}>
                      <span className="rs-files__name">{name}{mark && <small>{mark}</small>}</span>
                      <span className="rs-files__format">{format}</span>
                    </a>
                    <a className="rs-files__save" href={url} download={item.path.split("/").pop()} aria-label={`Download ${item.artifact_id}`} title="Download">
                      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2.5v7M5 6.8 8 9.8l3-3M3 12.8h10" /></svg>
                    </a>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    </ResultSection>
  );
}
