import { apiUrl, drawRunFigures, readResponse } from "../api";
import type { RequestOf, Schema } from "../apiTypes";
import type { JsonSchema } from "./schemaModel";
export type Operation = Schema<"OperationCatalogEntry">;
export type Target = NonNullable<Schema<"ManualOperationRequest">["target"]>;
export type ResearchDesign = Schema<"ResearchDesign"> & { schema: JsonSchema };
export type ResearchSummary = Schema<"ResearchSummary">;
export type Outcome = Schema<"ManualOperationResponse">;
export type Draft = Schema<"ManualReportDraft">;
export type Report = Schema<"ManualReportRecord">;
export function manualUrl(root: string, path: string, query: Record<string, string> = {}) {
    return apiUrl(`${path}?${new URLSearchParams({ project_root: root, ...query })}`);
}
async function request<T>(root: string, path: string, body?: unknown, query?: Record<string, string>): Promise<T> {
    return readResponse<T>(await fetch(manualUrl(root, path, query), body === undefined ? undefined : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    }));
}
export const catalog = (root: string, target?: Target) => request<Schema<"OperationCatalog">>(root, "/operations", undefined, target ? { target: JSON.stringify(target) } : undefined);
export const execute = (root: string, body: RequestOf<"/operations/run", "post">) => request<Outcome>(root, "/operations/run", body);
export const researchIntents = (root: string) => request<Schema<"ResearchCatalog">>(root, "/research/intents");
export type ResearchMethod = {
    id: string;
    title: string;
    route: "workflow" | "model" | "dedicated" | "proposal" | "container";
    reason?: string;
    summary?: string;
    schema?: JsonSchema;
};
export const researchCapabilities = (root: string, params: { query: string; offset: number } | { capability: string }) =>
    request<{ items: ResearchMethod[]; total: number }>(root, "/research/capabilities", undefined,
        "capability" in params ? params : { query: params.query, offset: String(params.offset) });
export const previewResearch = (root: string, body: RequestOf<"/research/preview", "post">) =>
    request<Outcome>(root, "/research/preview", body);
export const loadResearchPreview = (root: string, request_id: string) =>
    request<Outcome>(root, "/research/preview", undefined, { request_id });
const reportPath = (run: string) => `/runs/${encodeURIComponent(run)}/manual-reports`;
export const reportDraft = async (root: string, run: string) => {
    await drawRunFigures(root, run);
    return request<Draft>(root, `${reportPath(run)}/draft`);
};
export const reportHistory = (root: string, run: string) => request<Schema<"ManualReportHistory">>(root, reportPath(run));
export const saveReport = (root: string, run: string, body: Schema<"ManualReportRequest">) => request<Schema<"ManualReportSaved">>(root, reportPath(run), body);
export const reportExportUrl = (root: string, run: string, id: string, format: string) => manualUrl(root, `${reportPath(run)}/${encodeURIComponent(id)}/export`, { format });

/** A saved result. Its content is whatever the step wrote (JSON, a table, a
 *  figure), so the caller reads the response by its content type. */
export async function readArtifact(root: string, run: string, id: string): Promise<Response> {
    const response = await fetch(manualUrl(root, artifactPath(run, id), {view: "local"}));
    if (!response.ok) await readResponse(response);
    return response;
}
const artifactPath = (run: string, id: string) => `/runs/${encodeURIComponent(run)}/artifacts/${encodeURIComponent(id)}`;
export const artifactUrl = (root: string, run: string, id: string) => manualUrl(root, artifactPath(run, id));

export interface ReportAddress {
    root: string;
    run: string;
    kind: "manual" | "ai";
    id: string;
}
export type SourceFormat = "markdown" | "tex" | "html";
export type SourceDocument = Schema<"SourceDocument">;
const sourcePath = ({run, kind, id}: ReportAddress) =>
    `/runs/${encodeURIComponent(run)}/report-sources/${kind}/${encodeURIComponent(id)}`;

export const openSource = (address: ReportAddress, format: SourceFormat) =>
    request<SourceDocument>(address.root, sourcePath(address), undefined, {format});
export const saveSource = (address: ReportAddress, body: Schema<"SourceEditionRequest">) =>
    request<Schema<"SourceEditionInfo">>(address.root, sourcePath(address), body);

export async function compileSource(address: ReportAddress, source: string, fingerprint: string, signal: AbortSignal) {
    const response = await fetch(manualUrl(address.root, sourcePath(address) + "/pdf/export"), {
        method: "POST", headers: {"Content-Type": "application/json"}, signal,
        body: JSON.stringify({source, fingerprint}),
    });
    if (!response.ok) await readResponse(response);
    const pdf = await response.blob();
    return pdf.slice(0, pdf.size, "application/pdf");
}


export async function sourceBundle(address: ReportAddress, source: string, fingerprint: string) {
    const response = await fetch(manualUrl(address.root, sourcePath(address) + "/tex/export"), {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({source, fingerprint}),
    });
    if (!response.ok) await readResponse(response);
    return response.blob();
}
export const checkTexCitations = (address: ReportAddress, source: string, fingerprint: string) =>
    request<Schema<"SourceCitationReview">>(address.root, sourcePath(address) + "/citations", {source, fingerprint});
