// BlueOS-style "Vehicle Setup": frame, sensor calibration, reboot and the
// autopilot's status messages. Every command is refused by the backend while armed.
import { useEffect, useState } from "react";
import { Compass, MessageSquare, Power, Shapes } from "lucide-react";
import { AuthBar } from "./AuthBar";
import { Section } from "./VehiclePage";
import { post, usePoll } from "./api";

type Param = { name: string; value: number | null; type: number };
type ParamList = { received: number; parameters: Param[] };
type Line = {
  seq: number;
  time: number;
  severity: string;
  text: string;
  source: string;
};

const HEADER = "vehicle-control" as const;

// ArduCopter FRAME_CLASS / FRAME_TYPE (common values).
const FRAME_CLASS: [number, string][] = [
  [1, "Quad"],
  [2, "Hexa"],
  [3, "Octa"],
  [4, "OctaQuad"],
  [5, "Y6"],
  [7, "Tri"],
  [10, "Single copter"],
  [11, "Coax copter"],
  [12, "BiCopter"],
  [14, "Dodeca-Hexa"],
];
const FRAME_TYPE: [number, string][] = [
  [0, "Plus"],
  [1, "X"],
  [2, "V"],
  [3, "H"],
  [4, "V-Tail"],
  [5, "A-Tail"],
  [10, "Y6B"],
  [11, "Y6F"],
  [12, "BetaFlight X"],
  [13, "DJI X"],
  [14, "Clockwise X"],
  [18, "BetaFlight X reversed"],
];

const CALIBRATIONS: [string, string, string][] = [
  [
    "calibrate-gyro",
    "Gyroscope",
    "Keep the vehicle completely still for a few seconds.",
  ],
  [
    "calibrate-accel-simple",
    "Accelerometer (simple)",
    "Place the vehicle level and still. One-position calibration.",
  ],
  [
    "calibrate-level",
    "Board level",
    "Place the vehicle on a level surface to trim its attitude.",
  ],
  [
    "calibrate-baro",
    "Barometer",
    "Resets the ground pressure reference; keep the vehicle still.",
  ],
];

function useStatusText() {
  const [lines, setLines] = useState<Line[]>([]);
  useEffect(() => {
    let after = 0;
    let stopped = false;
    const poll = async () => {
      try {
        const r = await fetch(`/api/v1/vehicle/statustext?after=${after}`, {
          cache: "no-store",
          credentials: "same-origin",
        });
        if (!r.ok) return;
        const body = (await r.json()) as { lines: Line[] };
        if (stopped || body.lines.length === 0) return;
        after = body.lines[body.lines.length - 1].seq;
        setLines((old) => [...old, ...body.lines].slice(-100));
      } catch {
        /* retried on the next tick */
      }
    };
    void poll();
    const timer = setInterval(() => void poll(), 1000);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, []);
  return lines;
}

export function SetupPage() {
  const { data, setData } = usePoll<ParamList>("/api/v1/parameters", 3000);
  const lines = useStatusText();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(
    null,
  );
  const [frame, setFrame] = useState<{ cls: string; type: string } | null>(
    null,
  );
  const param = (name: string) =>
    data?.parameters.find((p) => p.name === name)?.value ?? null;
  const loaded = (data?.received ?? 0) > 0;
  const currentClass = param("FRAME_CLASS");
  const currentType = param("FRAME_TYPE");

  useEffect(() => {
    if (frame === null && currentClass !== null && currentType !== null)
      setFrame({ cls: String(currentClass), type: String(currentType) });
  }, [frame, currentClass, currentType]);

  const command = async (kind: string, label: string) => {
    setBusy(true);
    setMessage(null);
    const result = await post(`/api/v1/vehicle/command/${kind}`, HEADER);
    setBusy(false);
    setMessage(
      result.ok
        ? { text: `${label}: sent. Watch the messages below.`, ok: true }
        : { text: result.error, ok: false },
    );
  };

  const loadParams = async () => {
    setBusy(true);
    const result = await post<ParamList>("/api/v1/parameters/refresh", HEADER);
    setBusy(false);
    if (result.ok) setData(result.body);
    else setMessage({ text: result.error, ok: false });
  };

  const saveFrame = async () => {
    if (!frame) return;
    setBusy(true);
    setMessage(null);
    for (const [name, value] of [
      ["FRAME_CLASS", Number(frame.cls)],
      ["FRAME_TYPE", Number(frame.type)],
    ] as const) {
      const result = await post<{ accepted: boolean }>(
        "/api/v1/parameters/set",
        HEADER,
        { name, value },
      );
      if (!result.ok || !result.body.accepted) {
        setBusy(false);
        setMessage({
          text: result.ok ? `${name} was not accepted` : result.error,
          ok: false,
        });
        return;
      }
    }
    setBusy(false);
    setMessage({
      text: "Frame saved. Reboot the autopilot to apply it.",
      ok: true,
    });
    void loadParams();
  };

  const frameChanged =
    frame !== null &&
    (Number(frame.cls) !== currentClass || Number(frame.type) !== currentType);

  return (
    <>
      <AuthBar />
      {message && (
        <p
          className={message.ok ? "green" : "unavailable"}
          role={message.ok ? "status" : "alert"}
        >
          {message.text}
        </p>
      )}
      <div className="vehicle-grid">
        <Section title="Frame" icon={<Shapes size={18} />}>
          {!loaded ? (
            <>
              <p className="secondary">
                Load the parameters to see the current frame.
              </p>
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() => void loadParams()}
              >
                Load parameters
              </button>
            </>
          ) : (
            <>
              <div className="field-row">
                <label className="field">
                  Frame class
                  <select
                    value={frame?.cls ?? ""}
                    onChange={(e) =>
                      setFrame((f) => ({
                        type: f?.type ?? "1",
                        cls: e.target.value,
                      }))
                    }
                  >
                    {FRAME_CLASS.map(([v, name]) => (
                      <option key={v} value={v}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Frame type
                  <select
                    value={frame?.type ?? ""}
                    onChange={(e) =>
                      setFrame((f) => ({
                        cls: f?.cls ?? "1",
                        type: e.target.value,
                      }))
                    }
                  >
                    {FRAME_TYPE.map(([v, name]) => (
                      <option key={v} value={v}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <button
                type="button"
                className="action-button"
                disabled={busy || !frameChanged}
                onClick={() => void saveFrame()}
              >
                Save frame
              </button>
            </>
          )}
        </Section>

        <Section title="Sensor calibration" icon={<Compass size={18} />}>
          {CALIBRATIONS.map(([kind, label, hint]) => (
            <div className="setup-row" key={kind}>
              <div>
                <b>{label}</b>
                <small>{hint}</small>
              </div>
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() => void command(kind, label)}
              >
                Calibrate {label.toLowerCase().replace(/ \(.*\)/, "")}
              </button>
            </div>
          ))}
          <div className="setup-row">
            <div>
              <b>Compass</b>
              <small>
                Start, then rotate the vehicle on every axis until it reports
                complete. Accept to save, or cancel.
              </small>
            </div>
            <div className="camera-power-actions">
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() =>
                  void command("calibrate-compass", "Compass calibration")
                }
              >
                Start
              </button>
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() => void command("accept-compass", "Accept compass")}
              >
                Accept
              </button>
              <button
                type="button"
                className="action-button small"
                disabled={busy}
                onClick={() => void command("cancel-compass", "Cancel compass")}
              >
                Cancel
              </button>
            </div>
          </div>
        </Section>

        <Section title="Autopilot" icon={<Power size={18} />}>
          <p className="secondary">
            Reboots the flight controller (or SITL). Needed after changing the
            frame and some other parameters. Refused while armed.
          </p>
          <button
            type="button"
            className="action-button"
            disabled={busy}
            onClick={() => {
              if (window.confirm("Reboot the autopilot now?"))
                void command("reboot", "Reboot");
            }}
          >
            <Power size={14} /> Reboot autopilot
          </button>
        </Section>

        <Section title="Autopilot messages" icon={<MessageSquare size={18} />}>
          {lines.length === 0 ? (
            <p className="secondary">No messages yet.</p>
          ) : (
            <ol className="status-lines" aria-label="Autopilot messages">
              {[...lines].reverse().map((line) => (
                <li key={line.seq} className={`sev-${line.severity}`}>
                  <time>{new Date(line.time * 1000).toLocaleTimeString()}</time>
                  <span>{line.text}</span>
                </li>
              ))}
            </ol>
          )}
        </Section>
      </div>
    </>
  );
}
