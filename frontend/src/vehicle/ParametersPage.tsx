// BlueOS-style "Autopilot Parameters": load, search, edit (with read-back),
// export and import Mission Planner .params files.
import { useMemo, useRef, useState, type ChangeEvent } from "react";
import { Download, RefreshCw, Search, Upload } from "lucide-react";
import { AuthBar } from "./AuthBar";
import { Section } from "./VehiclePage";
import { post, usePoll } from "./api";

type Param = { name: string; value: number | null; type: number };
type ParamList = {
  count: number | null;
  received: number;
  complete: boolean;
  loading: boolean;
  parameters: Param[];
};
type SetResult = { name: string; value: number; accepted: boolean };

const HEADER = "vehicle-control" as const;
const MAX_ROWS = 300;
const NAME = /^[A-Z0-9_]{1,16}$/;

// "NAME,VALUE" (Mission Planner/BlueOS), also tab or space separated; # comments.
export function parseParams(text: string): Map<string, number> {
  const out = new Map<string, number>();
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.replace(/#.*$/, "").trim();
    if (!line) continue;
    const [name, value] = line.split(/[,\t ]+/);
    const n = Number(value);
    if (NAME.test(name ?? "") && value !== undefined && Number.isFinite(n))
      out.set(name, n);
  }
  return out;
}

function show(v: number | null) {
  return v === null ? "—" : String(v);
}

export function ParametersPage() {
  const { data, error, refresh, setData } = usePoll<ParamList>(
    "/api/v1/parameters",
    2000,
  );
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(
    null,
  );
  const [pending, setPending] = useState<
    { name: string; from: number | null; to: number }[] | null
  >(null);
  const file = useRef<HTMLInputElement>(null);

  const rows = useMemo(() => {
    const q = query.trim().toUpperCase();
    return (data?.parameters ?? []).filter((p) => !q || p.name.includes(q));
  }, [data, query]);

  const load = async () => {
    setBusy(true);
    setMessage(null);
    const result = await post<ParamList>("/api/v1/parameters/refresh", HEADER);
    setBusy(false);
    if (result.ok) setData(result.body);
    else setMessage({ text: result.error, ok: false });
  };

  const save = async (name: string, value: number) => {
    const result = await post<SetResult>("/api/v1/parameters/set", HEADER, {
      name,
      value,
    });
    if (result.ok)
      setData((old) =>
        old
          ? {
              ...old,
              parameters: old.parameters.map((p) =>
                p.name === name ? { ...p, value: result.body.value } : p,
              ),
            }
          : old,
      );
    return result;
  };

  const saveEdit = async (name: string) => {
    const value = Number(draft);
    if (!draft.trim() || !Number.isFinite(value)) {
      setMessage({ text: "Enter a number", ok: false });
      return;
    }
    setBusy(true);
    const result = await save(name, value);
    setBusy(false);
    if (!result.ok) setMessage({ text: result.error, ok: false });
    else if (!result.body.accepted)
      setMessage({
        text: `${name}: the autopilot kept ${result.body.value} (value out of range?)`,
        ok: false,
      });
    else {
      setMessage({ text: `${name} = ${result.body.value}`, ok: true });
      setEditing(null);
    }
  };

  const exportParams = () => {
    const text = (data?.parameters ?? [])
      .filter((p) => p.value !== null)
      .map((p) => `${p.name},${p.value}`)
      .join("\n");
    const url = URL.createObjectURL(
      new Blob([text + "\n"], { type: "text/plain" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = `autopilot-${new Date().toISOString().slice(0, 10)}.params`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const importParams = async (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = e.target.files?.[0];
    e.target.value = "";
    if (!chosen) return;
    const parsed = parseParams(await chosen.text());
    const current = new Map(
      (data?.parameters ?? []).map((p) => [p.name, p.value]),
    );
    const changes = [...parsed]
      .filter(([name, v]) => current.has(name) && current.get(name) !== v)
      .map(([name, to]) => ({ name, from: current.get(name) ?? null, to }));
    const unknown = [...parsed.keys()].filter((n) => !current.has(n)).length;
    setPending(changes);
    setMessage({
      text: `${changes.length} changed parameter(s) in ${chosen.name}${unknown ? `; ${unknown} not on this autopilot (skipped)` : ""}`,
      ok: true,
    });
  };

  const applyImport = async () => {
    if (!pending) return;
    setBusy(true);
    let failed = 0;
    for (const [i, change] of pending.entries()) {
      setMessage({ text: `Writing ${i + 1} of ${pending.length}…`, ok: true });
      const result = await save(change.name, change.to);
      if (!result.ok || !result.body.accepted) failed++;
    }
    setBusy(false);
    setPending(null);
    setMessage({
      text: failed
        ? `${pending.length - failed} written, ${failed} failed or rejected`
        : `${pending.length} parameter(s) written`,
      ok: failed === 0,
    });
    void refresh();
  };

  const progress = data
    ? data.count
      ? `${data.received} of ${data.count} loaded${data.loading ? "…" : ""}`
      : data.loading
        ? "Loading…"
        : "Not loaded"
    : (error ?? "Loading…");

  return (
    <>
      <AuthBar onChange={() => void refresh()} />
      {message && (
        <p
          className={message.ok ? "green" : "unavailable"}
          role={message.ok ? "status" : "alert"}
        >
          {message.text}
        </p>
      )}
      <Section
        title="Parameters"
        icon={<Search size={18} />}
        aside={<span className="secondary">{progress}</span>}
      >
        <div className="param-toolbar">
          <input
            type="search"
            placeholder="Search parameters"
            aria-label="Search parameters"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button
            type="button"
            className="action-button small"
            disabled={busy}
            onClick={() => void load()}
          >
            <RefreshCw size={14} />
            {data?.received ? "Reload" : "Load parameters"}
          </button>
          <button
            type="button"
            className="action-button small"
            disabled={!data?.received}
            onClick={exportParams}
          >
            <Download size={14} /> Export
          </button>
          <button
            type="button"
            className="action-button small"
            disabled={busy || !data?.received}
            onClick={() => file.current?.click()}
          >
            <Upload size={14} /> Import
          </button>
          <input
            ref={file}
            type="file"
            accept=".params,.param,.parm,.txt"
            hidden
            aria-label="Parameter file"
            onChange={(e) => void importParams(e)}
          />
        </div>
        {pending && (
          <div className="param-import">
            {pending.length > 0 && (
              <table>
                <thead>
                  <tr>
                    <th>Parameter</th>
                    <th>Current</th>
                    <th>From file</th>
                  </tr>
                </thead>
                <tbody>
                  {pending.slice(0, 50).map((c) => (
                    <tr key={c.name}>
                      <td className="mono">{c.name}</td>
                      <td>{show(c.from)}</td>
                      <td>{c.to}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <div className="camera-power-actions">
              <button
                type="button"
                className="action-button small"
                disabled={busy || pending.length === 0}
                onClick={() => void applyImport()}
              >
                Write {pending.length} change(s)
              </button>
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() => setPending(null)}
              >
                Cancel
              </button>
            </div>
          </div>
        )}
        {data && data.received === 0 ? (
          <p className="secondary">
            Start the autopilot, then press <b>Load parameters</b>.
          </p>
        ) : (
          <table className="param-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Value</th>
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, MAX_ROWS).map((p) => (
                <tr
                  key={p.name}
                  className="clickable"
                  onClick={() => {
                    if (editing === p.name) return;
                    setEditing(p.name);
                    setDraft(show(p.value));
                  }}
                >
                  <td className="mono">{p.name}</td>
                  <td>
                    {editing === p.name ? (
                      <form
                        className="param-edit"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void saveEdit(p.name);
                        }}
                      >
                        <input
                          autoFocus
                          inputMode="decimal"
                          aria-label={`New value for ${p.name}`}
                          value={draft}
                          onChange={(e) => setDraft(e.target.value)}
                        />
                        <button
                          type="submit"
                          className="action-button small"
                          disabled={busy}
                        >
                          Save
                        </button>
                        <button
                          type="button"
                          className="action-button small"
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditing(null);
                          }}
                        >
                          Cancel
                        </button>
                      </form>
                    ) : (
                      show(p.value)
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows.length > MAX_ROWS && (
          <p className="secondary">
            Showing {MAX_ROWS} of {rows.length}; refine the search.
          </p>
        )}
      </Section>
    </>
  );
}
