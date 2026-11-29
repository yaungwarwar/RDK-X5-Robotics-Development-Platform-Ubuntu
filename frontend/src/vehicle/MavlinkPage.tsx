// BlueOS-style MAVLink Inspector: every message the dashboard endpoint receives.
import { useState } from "react";
import { Radio } from "lucide-react";
import { usePoll } from "./api";
import { Section } from "./VehiclePage";

type Row = {
  name: string;
  system_id: number;
  component_id: number;
  count: number;
  rate_hz: number | null;
  age_seconds: number;
  fields: Record<string, unknown>;
};
type Inspector = {
  enabled: boolean;
  error: string | null;
  received: number;
  messages: Row[];
};

export function MavlinkPage() {
  const { data, error } = usePoll<Inspector>("/api/v1/mavlink/messages", 1000);
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<string | null>("HEARTBEAT");
  const rows = (data?.messages ?? []).filter((r) =>
    r.name.toLowerCase().includes(filter.toLowerCase()),
  );
  return (
    <Section
      title="MAVLink Inspector"
      icon={<Radio size={18} />}
      aside={
        <span className="secondary">
          {data ? `${data.received.toLocaleString()} messages received` : ""}
        </span>
      }
    >
      {(error || data?.error) && (
        <p className="unavailable">{error || data?.error}</p>
      )}
      {data && !data.enabled && (
        <p className="unavailable">
          Vehicle support is disabled in configuration.
        </p>
      )}
      <label className="field">
        Filter
        <input
          value={filter}
          placeholder="e.g. GPS"
          onChange={(e) => setFilter(e.target.value)}
        />
      </label>
      {rows.length === 0 ? (
        <p className="secondary">
          No MAVLink messages yet. Start the autopilot on the Vehicle page.
        </p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Message</th>
                <th>System / component</th>
                <th>Rate</th>
                <th>Count</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const key = `${r.system_id}:${r.component_id}:${r.name}`;
                const expanded = open === r.name || open === key;
                return (
                  <tr
                    key={key}
                    onClick={() => setOpen(expanded ? null : key)}
                    className="clickable"
                  >
                    <td className="mono">
                      {r.name}
                      {expanded && (
                        <pre className="fields">
                          {JSON.stringify(r.fields, null, 1)}
                        </pre>
                      )}
                    </td>
                    <td>
                      {r.system_id} / {r.component_id}
                    </td>
                    <td>{r.rate_hz === null ? "—" : `${r.rate_hz} Hz`}</td>
                    <td>{r.count}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}
