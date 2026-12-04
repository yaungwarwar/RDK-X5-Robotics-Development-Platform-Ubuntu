// BlueOS-style "Video Streams": hardware H.264 from the stereo camera to ground
// stations over RTP/UDP (QGroundControl / Mission Planner listen on UDP 5600).
import { useEffect, useState } from "react";
import { Play, Plus, Save, Square, Trash2, Video } from "lucide-react";
import { AuthBar } from "./AuthBar";
import { Section } from "./VehiclePage";
import { post, usePoll } from "./api";

type Stream = {
  id: "left" | "right";
  width: number;
  height: number;
  fps: number;
  bitrate_kbps: number;
  destinations: string[];
  enabled: boolean;
};
type StreamStatus = {
  state: string;
  error: string | null;
  fps: number;
  kbps: number;
  frames: number;
};
type VideoStatus = {
  enabled: boolean;
  config: { streams: Stream[] };
  unit: { state: string | null; reason: string | null };
  worker: {
    streams: Record<string, StreamStatus>;
    error: string | null;
  } | null;
  camera_busy: boolean;
  sizes: [number, number][];
  cameras: string[];
  client_address: string | null;
};

const HEADER = "video-control" as const;
const DEST = /^\d{1,3}(\.\d{1,3}){3}:\d{2,5}$/;

function newStream(id: "left" | "right", client: string | null): Stream {
  return {
    id,
    width: 640,
    height: 480,
    fps: 30,
    bitrate_kbps: 1500,
    destinations: client ? [`${client}:5600`] : [],
    enabled: true,
  };
}

export function VideoStreams() {
  const { data, refresh, setData } = usePoll<VideoStatus>(
    "/api/v1/video",
    2000,
  );
  const [draft, setDraft] = useState<Stream[] | null>(null);
  const [newDest, setNewDest] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(
    null,
  );

  useEffect(() => {
    if (data && draft === null) setDraft(data.config.streams);
  }, [data, draft]);

  if (!data || draft === null)
    return (
      <Section title="Video streams" icon={<Video size={18} />}>
        <p className="secondary">Loading video status…</p>
      </Section>
    );

  const running = ["active", "activating"].includes(data.unit.state ?? "");
  const dirty = JSON.stringify(draft) !== JSON.stringify(data.config.streams);
  const free = data.cameras.filter((c) => !draft.some((s) => s.id === c)) as (
    | "left"
    | "right"
  )[];
  const update = (id: string, patch: Partial<Stream>) =>
    setDraft((d) => d!.map((s) => (s.id === id ? { ...s, ...patch } : s)));

  const call = async (path: string, body?: unknown, done?: string) => {
    setBusy(true);
    setMessage(null);
    const result = await post<VideoStatus>(path, HEADER, body);
    setBusy(false);
    if (result.ok) {
      setData((old) => (old ? { ...old, ...result.body } : old));
      if (body) setDraft(result.body.config.streams);
      if (done) setMessage({ text: done, ok: true });
    } else setMessage({ text: result.error, ok: false });
    void refresh();
  };

  return (
    <>
      <AuthBar onChange={() => void refresh()} />
      {!data.enabled && (
        <div className="notice">
          <Video size={19} />
          <div>
            <b>Video streaming is disabled</b>
            <p>
              Set{" "}
              <code>
                "video": {"{"}"enabled": true{"}"}
              </code>{" "}
              in the RDK config and install <code>rdk-video.service</code>.
            </p>
          </div>
        </div>
      )}
      {message && (
        <p
          className={message.ok ? "green" : "unavailable"}
          role={message.ok ? "status" : "alert"}
        >
          {message.text}
        </p>
      )}
      <Section
        title="Video streams"
        icon={<Video size={18} />}
        aside={
          <span className={`pill ${running ? "green" : "amber"}`}>
            {running ? "streaming" : (data.unit.state ?? "unknown")}
          </span>
        }
      >
        <p className="secondary">
          Hardware H.264 over RTP/UDP. In QGroundControl choose{" "}
          <b>UDP h.264 Video Stream</b> on port <b>5600</b>; Mission Planner
          receives UDP 5600 by default. The ground station's firewall must allow
          incoming UDP on that port.
        </p>
        {data.camera_busy && (
          <p className="unavailable">
            The camera is in use by the ROS2 camera service. Turn the camera off
            below before streaming.
          </p>
        )}
        {draft.length === 0 && (
          <p className="secondary">No streams yet. Add one below.</p>
        )}
        <div className="stream-list">
          {draft.map((s) => {
            const live = data.worker?.streams[s.id];
            return (
              <div className="stream-card" key={s.id}>
                <div className="stream-head">
                  <b>{s.id === "left" ? "Left camera" : "Right camera"}</b>
                  {running && live && (
                    <span
                      className={
                        live.state === "streaming" ? "green" : "unavailable"
                      }
                    >
                      {live.state === "streaming"
                        ? `${live.fps} fps · ${live.kbps} kbit/s`
                        : (live.error ?? live.state)}
                    </span>
                  )}
                  <button
                    type="button"
                    className="action-button small"
                    aria-label={`Remove ${s.id} stream`}
                    disabled={busy}
                    onClick={() =>
                      setDraft((d) => d!.filter((x) => x.id !== s.id))
                    }
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
                <div className="field-row">
                  <label className="field">
                    Resolution
                    <select
                      value={`${s.width}x${s.height}`}
                      onChange={(e) => {
                        const [w, h] = e.target.value.split("x").map(Number);
                        update(s.id, { width: w, height: h });
                      }}
                    >
                      {data.sizes.map(([w, h]) => (
                        <option key={`${w}x${h}`} value={`${w}x${h}`}>
                          {w} × {h}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    Frame rate
                    <select
                      value={s.fps}
                      onChange={(e) =>
                        update(s.id, { fps: Number(e.target.value) })
                      }
                    >
                      {[10, 15, 20, 25, 30].map((f) => (
                        <option key={f} value={f}>
                          {f} fps
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    Bitrate (kbit/s)
                    <input
                      type="number"
                      min={300}
                      max={8000}
                      step={100}
                      value={s.bitrate_kbps}
                      onChange={(e) =>
                        update(s.id, { bitrate_kbps: Number(e.target.value) })
                      }
                    />
                  </label>
                </div>
                <div className="field">
                  Destinations (ground station IP:port)
                  <ul className="dest-list">
                    {s.destinations.map((d) => (
                      <li key={d}>
                        <span className="mono">{d}</span>
                        <button
                          type="button"
                          className="action-button small"
                          aria-label={`Remove destination ${d}`}
                          onClick={() =>
                            update(s.id, {
                              destinations: s.destinations.filter(
                                (x) => x !== d,
                              ),
                            })
                          }
                        >
                          <Trash2 size={12} />
                        </button>
                      </li>
                    ))}
                  </ul>
                  <div className="dest-add">
                    <input
                      placeholder="192.168.1.10:5600"
                      aria-label={`New destination for ${s.id}`}
                      value={newDest[s.id] ?? ""}
                      onChange={(e) =>
                        setNewDest({ ...newDest, [s.id]: e.target.value })
                      }
                    />
                    <button
                      type="button"
                      className="action-button small"
                      disabled={
                        !DEST.test(newDest[s.id] ?? "") ||
                        s.destinations.length >= 4
                      }
                      onClick={() => {
                        update(s.id, {
                          destinations: [
                            ...s.destinations,
                            newDest[s.id]!.trim(),
                          ],
                        });
                        setNewDest({ ...newDest, [s.id]: "" });
                      }}
                    >
                      <Plus size={12} /> Add
                    </button>
                    {data.client_address &&
                      !s.destinations.includes(
                        `${data.client_address}:5600`,
                      ) && (
                        <button
                          type="button"
                          className="action-button small"
                          disabled={s.destinations.length >= 4}
                          onClick={() =>
                            update(s.id, {
                              destinations: [
                                ...s.destinations,
                                `${data.client_address}:5600`,
                              ],
                            })
                          }
                        >
                          Use this computer ({data.client_address})
                        </button>
                      )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
        <div className="camera-power-actions">
          {free.map((id) => (
            <button
              key={id}
              type="button"
              className="action-button small"
              disabled={busy}
              onClick={() =>
                setDraft((d) => [...d!, newStream(id, data.client_address)])
              }
            >
              <Plus size={14} /> Add {id} camera stream
            </button>
          ))}
          <button
            type="button"
            className="action-button"
            disabled={busy || !dirty || !data.enabled}
            onClick={() =>
              void call(
                "/api/v1/video/config",
                { streams: draft },
                running ? "Saved; streams restarted" : "Saved",
              )
            }
          >
            <Save size={14} /> Save
          </button>
          <button
            type="button"
            className="action-button"
            disabled={busy || running || dirty || !data.enabled}
            onClick={() =>
              void call("/api/v1/video/start", undefined, "Streaming started")
            }
          >
            <Play size={14} /> Start streaming
          </button>
          <button
            type="button"
            className="action-button"
            disabled={busy || !running}
            onClick={() =>
              void call("/api/v1/video/stop", undefined, "Streaming stopped")
            }
          >
            <Square size={14} /> Stop streaming
          </button>
        </div>
        {dirty && (
          <p className="secondary">Unsaved changes. Save before starting.</p>
        )}
        {data.unit.reason && !running && (
          <p className="unavailable">{data.unit.reason}</p>
        )}
      </Section>
    </>
  );
}
