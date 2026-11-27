import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowDownAZ, ArrowUp, FileUp, FolderOpen, GripVertical, X } from "lucide-react";
import { post } from "../lib/api";
import { useStatus } from "../lib/hooks";
import { JobOutput, ProgressBar, type JobBase } from "./JobOutput";
import { Button, Callout, cx, Field, Modal, Select, useToast } from "./ui";
import { PathBrowser } from "./PathPicker";

interface ImportJob extends JobBase {
  database: string;
  file?: string;
  files?: string[];
  backup: boolean;
  force: boolean;
  detail?: string | null;
  errors?: number;
  first_errors?: string[];
  backup_file?: string | null;
  files_imported?: number;
}

const STEPS: Record<string, string> = { backup: "Backup", import: "Import" };
const FILE_NAME = (path: string) => path.split(/[\\/]/).pop() ?? path;
const PARENT_DIR = (path: string) => path.replace(/[\\/][^\\/]*$/, "");
const CLEAN_PATH = (path: string) => path.trim().replace(/^"+|"+$/g, "");
const JOB_FILES = (j: ImportJob) => (j.files?.length ? j.files : j.file ? [j.file] : []);

function mergeUniquePaths(current: string[], incoming: string[]): string[] {
  const seen = new Set(current.map((p) => p.toLowerCase()));
  const next = [...current];
  for (const raw of incoming) {
    const clean = CLEAN_PATH(raw);
    if (!clean) continue;
    const key = clean.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      next.push(clean);
    }
  }
  return next;
}

/** Database page: the Import SQL button (with its dialog) and the running or just finished import with its log,
 * returned separately so the page can place them (button in the header, output below it). */
export function useSqlImport(databases: { key: string; database: string }[]) {
  const qc = useQueryClient();
  const toast = useToast();
  const { data: status } = useStatus();
  const [open, setOpen] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [lastDir, setLastDir] = useState("");
  const [form, setForm] = useState({ database: "world", files: [] as string[], backup: false, force: false });
  const [dragIdx, setDragIdx] = useState<number | null>(null);
  const [overIdx, setOverIdx] = useState<number | null>(null);
  const [starting, setStarting] = useState(false);
  const [job, setJob] = useState<number | null>(null);

  // Follow an import that is still running from before a reload (kept after it ends, to show the result).
  const runningId = status?.sqlimport?.id;
  useEffect(() => {
    if (runningId != null) setJob(runningId);
  }, [runningId]);

  const busy = !!status?.sqlimport;
  const worldUp = status?.services.world.state === "running" || status?.services.world.state === "external";
  const cached = worldUp && (form.database === "world" || form.database === "characters");

  // If two queued files share a filename, show parent\filename so they stay distinguishable.
  const duplicateNames = useMemo(() => {
    const counts = new Map<string, number>();
    for (const p of form.files) {
      const name = FILE_NAME(p).toLowerCase();
      counts.set(name, (counts.get(name) ?? 0) + 1);
    }
    return new Set([...counts.entries()].filter(([, n]) => n > 1).map(([name]) => name));
  }, [form.files]);

  const displayName = (path: string) => {
    const name = FILE_NAME(path);
    if (!duplicateNames.has(name.toLowerCase())) return name;
    const parent = FILE_NAME(PARENT_DIR(path));
    return parent ? `${parent}\\${name}` : path;
  };

  const removeFile = (index: number) => {
    setForm((f) => ({ ...f, files: f.files.filter((_, i) => i !== index) }));
  };

  const moveFile = (from: number, to: number) => {
    if (from === to || to < 0 || to >= form.files.length) return;
    setForm((f) => {
      const next = [...f.files];
      const [item] = next.splice(from, 1);
      next.splice(to, 0, item);
      return { ...f, files: next };
    });
  };

  const sortFiles = () => {
    setForm((f) => ({
      ...f,
      files: [...f.files].sort((a, b) => FILE_NAME(a).localeCompare(FILE_NAME(b), undefined, { numeric: true, sensitivity: "base" })),
    }));
  };

  const browseStart = form.files.length ? PARENT_DIR(form.files[form.files.length - 1]) : lastDir;

  const start = async () => {
    if (form.files.length === 0) return;
    setStarting(true);
    try {
      const r = await post<{ job_id: number }>("/api/sql-import/run", form);
      setJob(r.job_id);
      setOpen(false);
      qc.invalidateQueries({ queryKey: ["status"] });
    } catch (e) {
      toast({ tone: "bad", title: "Import didn't start", body: (e as Error).message });
    } finally {
      setStarting(false);
    }
  };

  const button = (
    <>
      <Button size="sm" icon={<FileUp className="size-3.5" />} disabled={busy} onClick={() => setOpen(true)}
        title={busy ? "An import is running" : "Run one or more .sql files against one database"}>
        Import SQL
      </Button>

      <Modal
        open={open}
        title="Import SQL"
        onClose={() => !browsing && setOpen(false)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            <Button variant="primary" icon={<FileUp className="size-4" />} loading={starting} disabled={form.files.length === 0} onClick={start}>
              {form.files.length > 1 ? `Import ${form.files.length} files` : "Import"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="Database">
            <Select value={form.database} onChange={(e) => setForm({ ...form, database: e.target.value })}>
              {databases.map((d) => <option key={d.key} value={d.key}>{d.key[0].toUpperCase() + d.key.slice(1)} ({d.database})</option>)}
            </Select>
          </Field>

          <div className="block">
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-muted">SQL files</span>
              <Button size="sm" icon={<FolderOpen className="size-3.5" />} onClick={() => setBrowsing(true)}>
                {form.files.length > 0 ? "Add files" : "Browse"}
              </Button>
            </div>

            {form.files.length === 0 ? (
              <button
                type="button"
                onClick={() => setBrowsing(true)}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-line-strong bg-card-2/30 px-3 py-5 text-xs text-muted transition-colors hover:border-faint hover:bg-card-2/60 hover:text-text"
              >
                <FolderOpen className="size-4" />
                Choose one or more .sql files
              </button>
            ) : (
              <div className="overflow-hidden rounded-lg border border-line bg-card-2/40">
                <div className="flex items-center gap-1 border-b border-line px-2.5 py-1.5 text-[11px] text-muted">
                  <span className="mr-auto">
                    {form.files.length} file{form.files.length === 1 ? "" : "s"} · runs top to bottom
                  </span>
                  {form.files.length > 1 && (
                    <button
                      type="button"
                      onClick={sortFiles}
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted hover:bg-card-2 hover:text-text"
                      title="Sort files alphabetically"
                    >
                      <ArrowDownAZ className="size-3.5" />
                      Sort
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setForm((f) => ({ ...f, files: [] }))}
                    className="rounded px-1.5 py-0.5 text-muted hover:bg-card-2 hover:text-text"
                  >
                    Clear
                  </button>
                </div>
                <div className="max-h-52 overflow-y-auto divide-y divide-line">
                  {form.files.map((path, i) => (
                    <div
                      key={path}
                      draggable={form.files.length > 1}
                      onDragStart={(e) => {
                        setDragIdx(i);
                        e.dataTransfer.effectAllowed = "move";
                      }}
                      onDragOver={(e) => {
                        if (dragIdx === null) return;
                        e.preventDefault();
                        e.dataTransfer.dropEffect = "move";
                        if (overIdx !== i) setOverIdx(i);
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        if (dragIdx !== null) moveFile(dragIdx, i);
                        setDragIdx(null);
                        setOverIdx(null);
                      }}
                      onDragEnd={() => {
                        setDragIdx(null);
                        setOverIdx(null);
                      }}
                      className={cx(
                        "flex items-center gap-1.5 px-2 py-1.5 text-xs transition-colors",
                        dragIdx === i && "opacity-45",
                        overIdx === i && dragIdx !== null && dragIdx !== i && "bg-accent-soft/60",
                      )}
                    >
                      {form.files.length > 1 && (
                        <GripVertical className="size-3.5 shrink-0 cursor-grab text-faint" aria-hidden />
                      )}
                      <span className="w-5 shrink-0 text-right font-mono text-[11px] text-faint tabular-nums">{i + 1}.</span>
                      <span className="min-w-0 flex-1 truncate font-mono" title={path}>{displayName(path)}</span>
                      {form.files.length > 1 && (
                        <>
                          <button
                            type="button"
                            disabled={i === 0}
                            onClick={() => moveFile(i, i - 1)}
                            className="rounded p-0.5 text-muted hover:bg-card-2 hover:text-text disabled:cursor-not-allowed disabled:opacity-30"
                            title="Move up"
                            aria-label={`Move ${FILE_NAME(path)} up`}
                          >
                            <ArrowUp className="size-3.5" />
                          </button>
                          <button
                            type="button"
                            disabled={i === form.files.length - 1}
                            onClick={() => moveFile(i, i + 1)}
                            className="rounded p-0.5 text-muted hover:bg-card-2 hover:text-text disabled:cursor-not-allowed disabled:opacity-30"
                            title="Move down"
                            aria-label={`Move ${FILE_NAME(path)} down`}
                          >
                            <ArrowDown className="size-3.5" />
                          </button>
                        </>
                      )}
                      <button
                        type="button"
                        onClick={() => removeFile(i)}
                        className="rounded p-0.5 text-muted hover:bg-card-2 hover:text-bad"
                        title="Remove"
                        aria-label={`Remove ${FILE_NAME(path)}`}
                      >
                        <X className="size-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}
            <span className="mt-1 block text-xs text-faint">Run sequentially with MySQL's own client, like on the command line</span>
          </div>

          <label className="flex cursor-pointer items-start gap-2.5">
            <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={form.backup} onChange={(e) => setForm({ ...form, backup: e.target.checked })} />
            <span>
              <span className="block text-[13px]">Back up this database first</span>
              <span className="block text-xs text-faint">Saved in the panel's backups folder; import that file to undo.</span>
            </span>
          </label>
          <label className="flex cursor-pointer items-start gap-2.5">
            <input type="checkbox" className="mt-0.5 size-4 accent-[var(--accent)]" checked={form.force} onChange={(e) => setForm({ ...form, force: e.target.checked })} />
            <span>
              <span className="block text-[13px]">Continue after errors</span>
              <span className="block text-xs text-faint">Otherwise the import stops at the first error (what ran before it stays).</span>
            </span>
          </label>
          {cached && (
            <Callout tone="warn">Worldserver is running. It keeps much of this data in memory, so changes may not show, or be overwritten, until you restart it.</Callout>
          )}
        </div>
      </Modal>

      {browsing && createPortal(
        <PathBrowser
          start={browseStart}
          mode="files"
          ext=".sql"
          title="Choose .sql files"
          existing={form.files}
          onPickMany={(picked) => {
            if (picked.length) setLastDir(PARENT_DIR(picked[picked.length - 1]));
            setForm((f) => ({ ...f, files: mergeUniquePaths(f.files, picked) }));
            setBrowsing(false);
          }}
          onClose={() => setBrowsing(false)}
        />,
        document.body,
      )}
    </>
  );

  const output = job != null && (
    <div className="mb-4">
      <JobOutput<ImportJob>
        key={job}
        base="/api/sql-import"
        jobId={job}
        steps={(j) => (j.backup ? ["backup", "import"] : ["import"])}
        stepLabels={STEPS}
        subtitle={(j) => {
          const list = JOB_FILES(j);
          return list.length > 1 ? `Import ${list.length} files into ${j.database}` : `Import ${FILE_NAME(list[0] ?? "")} into ${j.database}`;
        }}
        progress={(j) => (j.status === "running" ? <ProgressBar value={j.progress}>{j.detail ? <span>{j.detail}</span> : null}</ProgressBar> : null)}
        summary={(j) => {
          const count = j.files_imported ?? JOB_FILES(j).length;
          const what = count > 1 ? `${count} files ` : "";
          return j.errors
            ? {
                tone: "warn",
                text: (
                  <>
                    Imported {what}into {j.database} with {j.errors} error(s) skipped
                    {j.errors > (j.first_errors?.length ?? 0) ? " (all of them are in the log)" : ""}:
                    {j.first_errors?.map((e, i) => <span key={i} className="mt-1 block font-mono text-xs break-all">{e}</span>)}
                  </>
                ),
              }
            : { tone: "ok", text: `Imported ${what}into ${j.database}.${j.backup_file ? ` Backup: ${j.backup_file}` : ""}` };
        }}
        invalidate={[["tables"]]}
        console={false}
      />
    </div>
  );
  return { button, output };
}
