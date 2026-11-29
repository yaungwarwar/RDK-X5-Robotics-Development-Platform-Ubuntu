// BlueOS-style "Autopilot Firmware" page: board, firmware, SITL and start/stop.
import { useEffect, useState, type ReactNode } from "react";
import {
  Cpu,
  Download,
  Map as MapIcon,
  Play,
  Plane,
  Plug,
  RotateCw,
  Square,
} from "lucide-react";
import type { Metric } from "../types";
import { AuthBar } from "./AuthBar";
import { post, usePoll } from "./api";

type Unit = { state: string | null; managed: boolean; reason: string | null };
type BoardOption = {
  kind: "none" | "sitl" | "serial";
  path: string | null;
  name: string;
  interface?: string;
};
type Firmware = {
  vehicle: string;
  channel: string;
  version: string | null;
  platform: string;
  sha256?: string;
};
export type VehicleStatus = {
  enabled: boolean;
  board: { kind: string; device: string | null; baud: number };
  boards: BoardOption[];
  bauds: number[];
  sitl: {
    vehicle: string;
    channel: string;
    frame: string;
    home: number[];
    enabled: boolean;
    vehicles: string[];
    channels: string[];
    frames: Record<string, string[]>;
    firmware: Firmware | null;
    install: { state: string; message: string | null };
  };
  router: Unit;
  sitl_service: Unit;
  endpoints: {
    gcs_udp: string;
    app_udp: string[];
    tcp: string;
    dashboard_udp: string;
  };
  telemetry: Record<string, Metric>;
};

const KAWACHI = [35.879129, 140.339683, 7, 0];
const HEADER = "vehicle-control" as const;

export function Section({
  title,
  icon,
  aside,
  children,
}: {
  title: string;
  icon?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>
          {icon}
          {title}
        </h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

function Pill({ state }: { state: string | null | undefined }) {
  const cls =
    state === "active" ? "green" : state === "failed" ? "red" : "amber";
  return <span className={`pill ${cls}`}>{state ?? "unknown"}</span>;
}

function value(m: Metric | undefined, digits = 2): string {
  if (!m || m.value === null || m.value === undefined) return "—";
  if (typeof m.value === "number")
    return m.value.toLocaleString(undefined, { maximumFractionDigits: digits });
  if (typeof m.value === "boolean") return m.value ? "yes" : "no";
  return String(m.value).replace(
    /^(MAV_TYPE_|MAV_AUTOPILOT_|MAV_STATE_|GPS_FIX_TYPE_)/,
    "",
  );
}

function Row({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="kv-row">
      <span>{name}</span>
      <b>{children}</b>
    </div>
  );
}

export function VehiclePage() {
  const {
    data: s,
    error,
    refresh,
    setData,
  } = usePoll<VehicleStatus>("/api/v1/vehicle", 1500);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const [board, setBoard] = useState<string>("none");
  const [baud, setBaud] = useState(115200);
  const [fw, setFw] = useState({ vehicle: "copter", channel: "stable" });
  const [frame, setFrame] = useState("quad-x");
  const [home, setHome] = useState<string[]>(KAWACHI.map(String));
  const [synced, setSynced] = useState(false);

  useEffect(() => {
    if (!s || synced) return;
    setBoard(
      s.board.kind === "serial" ? `serial:${s.board.device}` : s.board.kind,
    );
    setBaud(s.board.baud);
    setFw({ vehicle: s.sitl.vehicle, channel: s.sitl.channel });
    setFrame(s.sitl.frame);
    setHome(s.sitl.home.map(String));
    setSynced(true);
  }, [s, synced]);

  const run = async (path: string, body?: unknown, done?: string) => {
    setBusy(true);
    setMessage(null);
    const result = await post<VehicleStatus>(path, HEADER, body);
    setBusy(false);
    if (result.ok) {
      setData((old) => (old ? { ...old, ...result.body } : old));
      if (done) setMessage({ text: done, ok: true });
    } else setMessage({ text: result.error, ok: false });
    void refresh();
  };

  if (!s)
    return (
      <Section title="Autopilot" icon={<Plane size={18} />}>
        <p className="unavailable">{error ?? "Loading vehicle status…"}</p>
      </Section>
    );

  const t = s.telemetry;
  const running =
    s.router.state === "active" || s.router.state === "activating";
  const isSitl = s.board.kind === "sitl";
  const installing = s.sitl.install.state === "installing";
  const boardLabel =
    s.board.kind === "serial"
      ? `${s.board.device} @ ${s.board.baud}`
      : s.board.kind === "sitl"
        ? "SITL"
        : "None";
  const homeNumbers = home.map(Number);
  const homeValid =
    homeNumbers.length === 4 && homeNumbers.every((n) => Number.isFinite(n));

  return (
    <>
      <AuthBar onChange={() => void refresh()} />
      {!s.enabled && (
        <div className="notice">
          <Plane size={19} />
          <div>
            <b>Vehicle support is disabled</b>
            <p>
              Set{" "}
              <code>
                "vehicle": {"{"}"enabled": true{"}"}
              </code>{" "}
              in the RDK config and install the units with{" "}
              <code>scripts/install_vehicle_units.sh</code>.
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
      <div className="vehicle-grid">
        <Section
          title="Autopilot"
          icon={<Cpu size={18} />}
          aside={<Pill state={s.router.state} />}
        >
          <Row name="Board">{boardLabel}</Row>
          <Row name="Firmware">
            {isSitl
              ? (s.sitl.firmware?.version ?? "not installed")
              : s.board.kind === "serial"
                ? "on the flight controller"
                : "—"}
          </Row>
          <Row name="MAVLink router">
            <Pill state={s.router.state} />
          </Row>
          {isSitl && (
            <Row name="SITL">
              <Pill state={s.sitl_service.state} />
            </Row>
          )}
          {(s.router.reason || s.sitl_service.reason) && (
            <p className="unavailable">
              {s.router.reason || s.sitl_service.reason}
            </p>
          )}
          <div className="camera-power-actions">
            <button
              type="button"
              className="action-button"
              disabled={busy || running || !s.enabled}
              onClick={() => void run("/api/v1/vehicle/autopilot/start")}
            >
              <Play size={14} /> Start autopilot
            </button>
            <button
              type="button"
              className="action-button"
              disabled={busy || !running}
              onClick={() =>
                void run(
                  "/api/v1/vehicle/autopilot/restart",
                  undefined,
                  "Autopilot restarted",
                )
              }
            >
              <RotateCw size={14} /> Restart autopilot
            </button>
            <button
              type="button"
              className="action-button"
              disabled={busy || !running}
              onClick={() => void run("/api/v1/vehicle/autopilot/stop")}
            >
              <Square size={14} /> Stop autopilot
            </button>
          </div>
        </Section>

        <Section
          title="Vehicle"
          icon={<Plane size={18} />}
          aside={
            <span className={t.connected?.value ? "pill green" : "pill amber"}>
              {t.connected?.value ? "Heartbeat" : "No heartbeat"}
            </span>
          }
        >
          <Row name="Type">{value(t.vehicle_type)}</Row>
          <Row name="Mode">{value(t.mode)}</Row>
          <Row name="Armed">{value(t.armed)}</Row>
          <Row name="GPS">
            {value(t.gps_fix)} · {value(t.satellites)} sats
          </Row>
          <Row name="Position">
            {value(t.latitude, 7)}, {value(t.longitude, 7)}
          </Row>
          <Row name="Altitude (rel.)">{value(t.relative_altitude)} m</Row>
          <Row name="Battery">
            {value(t.battery_voltage)} V · {value(t.battery_remaining)} %
          </Row>
          <Row name="System id / heartbeat age">
            {value(t.system_id)} · {value(t.heartbeat_age, 1)} s
          </Row>
        </Section>

        <Section title="Change board" icon={<Plug size={18} />}>
          <p className="secondary">
            Choose where the vehicle comes from. Changing the board stops a
            running autopilot.
          </p>
          <div className="board-list" role="radiogroup" aria-label="Board">
            {s.boards.map((b) => {
              const id = b.kind === "serial" ? `serial:${b.path}` : b.kind;
              return (
                <label key={id} className="board-option">
                  <input
                    type="radio"
                    name="board"
                    value={id}
                    checked={board === id}
                    onChange={() => setBoard(id)}
                  />
                  <span>
                    {b.name}
                    {b.kind === "serial" && (
                      <small className="block mono">{b.path}</small>
                    )}
                  </span>
                </label>
              );
            })}
          </div>
          {board.startsWith("serial:") && (
            <label className="field">
              Baud rate
              <select
                value={baud}
                onChange={(e) => setBaud(Number(e.target.value))}
              >
                {s.bauds.map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className="action-button"
            disabled={busy || !s.enabled}
            onClick={() => {
              const [kind, ...rest] = board.split(":");
              void run(
                "/api/v1/vehicle/board",
                kind === "serial"
                  ? { kind, device: rest.join(":"), baud }
                  : { kind },
                "Board set",
              );
            }}
          >
            Set board
          </button>
        </Section>

        {isSitl && (
          <Section
            title="Firmware update"
            icon={<Download size={18} />}
            aside={
              installing ? (
                <span className="pill amber">installing…</span>
              ) : undefined
            }
          >
            <p className="secondary">
              Downloads ArduPilot SITL from firmware.ardupilot.org (needs
              internet). Stop the autopilot first.
            </p>
            <div className="field-row">
              <label className="field">
                Vehicle type
                <select
                  value={fw.vehicle}
                  onChange={(e) => setFw({ ...fw, vehicle: e.target.value })}
                >
                  {s.sitl.vehicles.map((v) => (
                    <option key={v}>{v}</option>
                  ))}
                </select>
              </label>
              <label className="field">
                Firmware
                <select
                  value={fw.channel}
                  onChange={(e) => setFw({ ...fw, channel: e.target.value })}
                >
                  {s.sitl.channels.map((c) => (
                    <option key={c} value={c}>
                      {c.toUpperCase()}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <button
              type="button"
              className="action-button"
              disabled={busy || installing || running}
              onClick={() => void run("/api/v1/vehicle/firmware", fw)}
            >
              Install firmware
            </button>
            {s.sitl.install.message && (
              <p
                className={
                  s.sitl.install.state === "failed"
                    ? "unavailable"
                    : "secondary"
                }
              >
                {s.sitl.install.message}
              </p>
            )}
            {s.sitl.firmware && (
              <p className="source-note">
                Installed: {s.sitl.firmware.vehicle} {s.sitl.firmware.channel} ·{" "}
                {s.sitl.firmware.version} · {s.sitl.firmware.platform}
              </p>
            )}
          </Section>
        )}

        {isSitl && (
          <Section title="SITL configuration" icon={<MapIcon size={18} />}>
            <label className="field">
              SITL frame
              <select value={frame} onChange={(e) => setFrame(e.target.value)}>
                {(s.sitl.frames[s.sitl.vehicle] ?? []).map((f) => (
                  <option key={f}>{f}</option>
                ))}
              </select>
            </label>
            <div className="field-row">
              {["Latitude", "Longitude", "Altitude (m)", "Heading (°)"].map(
                (name, i) => (
                  <label className="field" key={name}>
                    {name}
                    <input
                      inputMode="decimal"
                      value={home[i] ?? ""}
                      onChange={(e) =>
                        setHome(
                          home.map((h, j) => (j === i ? e.target.value : h)),
                        )
                      }
                    />
                  </label>
                ),
              )}
            </div>
            <div className="camera-power-actions">
              <button
                type="button"
                className="action-button"
                onClick={() => setHome(KAWACHI.map(String))}
              >
                Drone Field Kawachi
              </button>
              <button
                type="button"
                className="action-button"
                disabled={busy || !homeValid}
                onClick={() =>
                  void run(
                    "/api/v1/vehicle/sitl",
                    {
                      vehicle: s.sitl.vehicle,
                      channel: s.sitl.channel,
                      frame,
                      home: homeNumbers,
                    },
                    running ? "Saved; SITL restarted" : "Saved",
                  )
                }
              >
                Apply
              </button>
            </div>
            <p className="source-note">
              Changing the frame resets SITL parameters so the new frame
              defaults apply.
            </p>
          </Section>
        )}

        <Section title="Connect a ground station" icon={<Plug size={18} />}>
          <Row name="Mission Planner (UDPCl)">
            <span className="mono">
              {s.endpoints.gcs_udp.replace("0.0.0.0", "<RDK IP>")}
            </span>
          </Row>
          <Row name="pymavlink apps (udpout:)">
            <span className="mono">
              {s.endpoints.app_udp
                .map((a) => a.replace("0.0.0.0", "<RDK IP>"))
                .join(" · ")}
            </span>
          </Row>
          <Row name="QGC / MAVProxy (TCP)">
            <span className="mono">
              {s.endpoints.tcp.replace("0.0.0.0", "<RDK IP>")}
            </span>
          </Row>
          <p className="source-note">
            Same data flow as BlueOS: vehicle → MAVLink router → every client.
          </p>
        </Section>
      </div>
    </>
  );
}
