import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, uploadFile } from "../api";
import type { UploadedFile } from "../types";

const ACCEPT = ".pdf,.txt,.md,.csv";
const MAX_MB = 10;

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const STATUS_LABEL: Record<UploadedFile["status"], string> = {
  queued: "Waiting…",
  processing: "Processing…",
  ready: "Ready",
  error: "Failed",
};

interface Props {
  onClose: () => void;
}

export default function FilesDialog({ onClose }: Props) {
  const [files, setFiles] = useState<UploadedFile[]>([]);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const input = useRef<HTMLInputElement | null>(null);

  function refresh() {
    api
      .files()
      .then(setFiles)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load your files."));
  }
  useEffect(refresh, []);

  // While anything is queued or processing, poll for progress.
  const active = files.some((f) => f.status === "queued" || f.status === "processing");
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(refresh, 1500);
    return () => window.clearInterval(timer);
  }, [active]);

  async function send(file: File) {
    setError("");
    const ext = file.name.includes(".") ? file.name.slice(file.name.lastIndexOf(".")).toLowerCase() : "";
    if (!ACCEPT.split(",").includes(ext)) {
      setError("Please choose a PDF, TXT, MD or CSV file.");
      return;
    }
    if (file.size > MAX_MB * 1024 * 1024) {
      setError(`That file is larger than ${MAX_MB} MB.`);
      return;
    }
    setUploading(true);
    try {
      await uploadFile(file);
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The upload failed.");
    } finally {
      setUploading(false);
      if (input.current) input.current.value = "";
    }
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer.files?.[0];
    if (file) void send(file);
  }

  async function remove(f: UploadedFile) {
    if (!window.confirm(`Delete "${f.filename}"? It will no longer be searchable.`)) return;
    try {
      await api.deleteFile(f.id);
      setError("");
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete the file.");
    }
  }

  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-labelledby="files-title">
      <div className="card dialog wide">
        <h2 id="files-title">Your files</h2>
        <p className="muted small">
          Upload PDF, TXT, Markdown or CSV files (up to {MAX_MB} MB). Once a file shows <strong>Ready</strong>, the assistant
          can search it when you ask questions. Only you can search your files. Files are processed on the server, and the
          passages that match a question are sent to the AI model (Google Gemini) to write the answer.
        </p>

        <div
          className={`dropzone${dragOver ? " over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
        >
          <input
            ref={input}
            type="file"
            accept={ACCEPT}
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void send(f);
            }}
          />
          <button type="button" className="primary" disabled={uploading} onClick={() => input.current?.click()}>
            {uploading ? "Uploading…" : "Choose a file"}
          </button>
          <span className="muted small"> or drop it here</span>
        </div>

        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}

        {files.length === 0 ? (
          <p className="muted">You have not uploaded any files yet.</p>
        ) : (
          <ul className="filelist">
            {files.map((f) => (
              <li key={f.id}>
                <div className="filemain">
                  <strong className="filename">{f.filename}</strong>
                  <span className={`badge ${f.status}`}>{STATUS_LABEL[f.status]}</span>
                  <div className="muted small">
                    {formatSize(f.size_bytes)}
                    {f.status === "ready" ? ` · ${f.chunks} passages` : ""}
                  </div>
                  {(f.status === "queued" || f.status === "processing") && (
                    <progress max={100} value={f.progress} aria-label={`Processing ${f.filename}`} />
                  )}
                  {f.status === "error" && f.error && <div className="error-text small">{f.error}</div>}
                </div>
                <button type="button" onClick={() => void remove(f)}>
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className="row">
          <span className="spacer" />
          <button type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
