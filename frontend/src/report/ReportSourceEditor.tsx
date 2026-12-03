import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { compileSource, openSource, saveSource, artifactUrl, type ReportAddress, type SourceDocument, type SourceFormat } from "../manual/manualApi";
import { renderMarkdown } from "./markdown";
import "./report.css";

type Fact = SourceDocument["facts"][number];
const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);
const display = (value: unknown) => typeof value === "string" ? value : JSON.stringify(value);
const TOKEN = /(\[\[([vc]):([\w.-]+)\]\]|\\wbcite\{([\w.-]+)\})/g;
const htmlPolicy = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'; font-src data:; form-action \'none\'; base-uri \'none\'">';

function PdfPreview({address, source, fingerprint}: {address: ReportAddress; source: string; fingerprint: string}) {
    const [pdf, setPdf] = useState<{url: string; source: string} | null>(null);
    const [failure, setFailure] = useState<{source: string; text: string} | null>(null);
    const [finished, setFinished] = useState(0);
    const busy = useRef(false);
    const lifetime = useRef<AbortController | null>(null);
    useEffect(() => {
        const controller = new AbortController();
        lifetime.current = controller;
        return () => controller.abort();
    }, []);
    useEffect(() => () => { if (pdf) URL.revokeObjectURL(pdf.url); }, [pdf]);
    useEffect(() => {
        if (busy.current || pdf?.source === source || failure?.source === source || !source.trim()) return;
        const timer = window.setTimeout(async () => {
            const signal = lifetime.current!.signal;
            if (busy.current || signal.aborted) return;
            busy.current = true;
            try {
                const blob = await compileSource(address, source, fingerprint, signal);
                if (!signal.aborted) {
                    setPdf({url: URL.createObjectURL(blob), source});
                    setFailure(null);
                }
            } catch (err) {
                if (!signal.aborted) setFailure({source, text: errorText(err)});
            } finally {
                busy.current = false;
                if (!signal.aborted) setFinished(n => n + 1);
            }
        }, 550);
        return () => window.clearTimeout(timer);
    }, [address, source, fingerprint, pdf, failure, finished]);
    return <section aria-label="Compiled PDF">
        {failure?.source === source ? <p role="alert">{failure.text} <button onClick={() => setFailure(null)}>Compile again</button></p>
            : pdf?.source !== source && <p role="status">Compiling PDF…</p>}
        {pdf && <>
            {pdf.source !== source && <p>Showing the last successful compilation.</p>}
            <iframe title="PDF preview" aria-label="PDF preview" src={pdf.url} />
            <a href={pdf.url} download="report.pdf">Download displayed PDF</a>
        </>}
    </section>;
}

function SourceWorkspace({address, onDirty}: {address: ReportAddress; onDirty: (dirty: boolean) => void}) {
    const [format, setFormat] = useState<SourceFormat>("markdown");
    const [doc, setDoc] = useState<SourceDocument | null>(null);
    const [source, setSource] = useState("");
    const [selectedLine, setSelectedLine] = useState(0);
    const [selectedFact, setSelectedFact] = useState<Fact | null>(null);
    const [error, setError] = useState("");
    const [saving, setSaving] = useState(false);
    const [reload, setReload] = useState(0);
    const requestId = useRef("");
    useEffect(() => {
        let active = true;
        setDoc(null); setError(""); setSelectedFact(null); setSelectedLine(0);
        openSource(address, format).then(next => {
            if (active) {setDoc(next); setSource(next.source);}
        }).catch(err => { if (active) setError(errorText(err)); });
        return () => { active = false; };
    }, [address, format, reload]);
    const lookup = useMemo(() => new Map(doc?.facts.map(f => [f.id, f]) ?? []), [doc]);
    const resolve = (id: string, prefix: boolean) => {
        if (lookup.has(id)) return lookup.get(id);
        if (!prefix || id.length < 8) return undefined;
        const found = doc?.facts.filter(f => f.id.startsWith(id));
        return found?.length === 1 ? found[0] : undefined;
    };
    const sourceLine = source.split("\n")[selectedLine] ?? "";
    const markers = (text: string) => Array.from(text.matchAll(TOKEN));
    const lineMarkers = markers(sourceLine);
    const renderSpan = (text: string, key: string) => {
        let cursor = 0;
        const pieces: React.ReactNode[] = [];
        for (const match of markers(text)) {
            const offset = match.index!;
            pieces.push(text.slice(cursor, offset));
            const fact = resolve(match[3] ?? match[4], match[2] === "v");
            pieces.push(fact ? <button className="report-inline-source" key={offset} title={fact.label}
                onClick={() => setSelectedFact(fact)}>{match[2] === "v" ? display(fact.value) : "Source"}</button>
                : <span key={offset}>[Unresolved source]</span>);
            cursor = offset + match[0].length;
        }
        pieces.push(text.slice(cursor));
        return <span key={key}>{pieces}</span>;
    };
    const dirty = doc !== null && source !== doc.source;
    useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
    async function save() {
        if (!doc || saving) return;
        setSaving(true); setError("");
        if (!requestId.current) requestId.current = crypto.randomUUID();
        try {
            const revision = await saveSource(address, {format, source, fingerprint: doc.fingerprint,
                parent_revision_id: doc.revision?.revision_id ?? null, request_id: requestId.current});
            setDoc({...doc, revision, source});
        } catch (err) { setError(errorText(err)); }
        finally { setSaving(false); }
    }
    const factsSource = selectedFact?.metadata?.source;
    const metadata = (factsSource && typeof factsSource === "object") ? factsSource as Record<string, unknown> : selectedFact?.metadata;
    const model = selectedFact?.metadata.registered_model;
    const modelId = model && typeof model === "object" && "artifact_id" in model ? model.artifact_id : null;
    const attachments = new Set(Array.isArray(metadata?.artifact_ids)
        ? metadata.artifact_ids.filter((id): id is string => typeof id === "string") : []);
    if (typeof modelId === "string") attachments.add(modelId);
    return <section aria-label="Report source workspace">
        <div className="report-source-tools">
            <label>Source format <select value={format} disabled={saving} onChange={e => {
                if (!dirty || window.confirm("Discard unsaved source edits to switch format?")) setFormat(e.target.value as SourceFormat);
            }}><option value="markdown">Markdown</option><option value="tex">LaTeX</option><option value="html">HTML</option></select></label>
            <button disabled={!dirty || saving} onClick={() => void save()}>Save source revision</button>
            {doc?.revision && <span>Version {doc.revision.revision_number}</span>}
            {dirty && <span>Unsaved edits</span>}
        </div>
        {error && <p role="alert">{error} <button onClick={() => {
            if (!dirty || window.confirm("Discard unsaved source edits to reload?")) setReload(v => v + 1);
        }}>Reopen saved source</button></p>}
        {!doc && !error && <p role="status">Opening saved report…</p>}
        {doc && <>
            <div className="report-source-columns">
                <textarea aria-label="Document source" value={source} spellCheck={false} disabled={saving} onChange={e => {
                    setSource(e.target.value); setSelectedFact(null); requestId.current = "";
                }} onSelect={e => setSelectedLine(e.currentTarget.value.slice(0, e.currentTarget.selectionStart).split("\n").length - 1)} />
                {format === "tex" ? <PdfPreview address={address} source={source} fingerprint={doc.fingerprint} />
                    : format === "html" ? <iframe title="HTML preview" sandbox="" referrerPolicy="no-referrer" srcDoc={htmlPolicy + source} />
                    : <article aria-label="Markdown preview">{renderMarkdown(source, renderSpan)}</article>}
            </div>
            <details className="report-source-inspect" open={selectedFact ? true : undefined}>
                <summary>Sources for this passage · line {selectedLine + 1}</summary>
                <blockquote>{sourceLine}</blockquote>
                {!lineMarkers.length && <p>No explicit source marker on this line.</p>}
                {lineMarkers.map((m, i) => {
                    const fact = resolve(m[3] ?? m[4], m[2] === "v");
                    return fact ? <button key={i} onClick={() => setSelectedFact(fact)}>{fact.label}</button> : <span key={i}>Unresolved {m[0]}</span>;
                })}
                {selectedFact && <section aria-label="Original saved evidence">
                    <strong>{selectedFact.label}</strong> <output>{display(selectedFact.value)}</output>
                    <p>{selectedFact.field} · Run {address.run}</p>
                    <pre>{JSON.stringify(selectedFact.metadata, null, 2)}</pre>
                    {Array.from(attachments).map(id =>
                        <a key={id} href={artifactUrl(address.root, typeof metadata?.run_id === "string" ? metadata.run_id : address.run, id)}>Open original artifact · {id}</a>)}
                </section>}
            </details>
        </>}
    </section>;
}

export function ReportSourceEditor({root, run, kind, id}: ReportAddress) {
    const address = useMemo(() => ({root, run, kind, id}), [root, run, kind, id]);
    const [opened, setOpened] = useState(false);
    const [dirty, setDirty] = useState(false);
    const dialog = useRef<HTMLDialogElement>(null);
    useEffect(() => {
        if (opened && dialog.current && !dialog.current.open) {
            if (typeof dialog.current.showModal === "function") dialog.current.showModal();
            else dialog.current.setAttribute("open", "");
        }
    }, [opened]);
    const close = () => {
        if (dirty && !window.confirm("Close without saving your source edits?")) return;
        dialog.current?.close?.();
        setOpened(false); setDirty(false);
    };
    return <div className="report-source-editor">
        <button type="button" aria-haspopup="dialog" onClick={() => setOpened(true)}>Edit source and preview</button>
        {opened && createPortal(<dialog className="report-source-dialog" aria-label="Report source and preview" ref={dialog}
            onCancel={event => {event.preventDefault(); close();}}>
            <header><h2>Report source and preview</h2><button type="button" onClick={close}>Close editor</button></header>
            <SourceWorkspace key={JSON.stringify(address)} address={address} onDirty={setDirty} />
        </dialog>, document.body)}
    </div>;
}
