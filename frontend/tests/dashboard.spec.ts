import { test, expect, type Page } from "@playwright/test";

test("incomplete telemetry remains usable and reports missing data", async ({
  page,
}) => {
  await page.routeWebSocket("**/ws/v1/telemetry", (socket) => {
    socket.send(
      JSON.stringify({
        version: "test",
        mode: "mock",
        sequence: 1,
        timestamp: new Date().toISOString(),
        interval_seconds: 1,
        stale_after_seconds: 5,
        data: {},
      }),
    );
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
  await expect(
    page.getByText(/unavailable|waiting for telemetry/i).first(),
  ).toBeVisible();
  if (test.info().project.name === "mobile") {
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  }
  await page.getByRole("button", { name: "Video Streams" }).click();
  await expect(
    page.getByRole("heading", { name: "Video Streams" }).first(),
  ).toBeVisible();
});

test("render failure is contained by dashboard error boundary", async ({
  page,
  request,
}) => {
  const snapshot = await (await request.get("/api/v1/snapshot")).json();
  snapshot.data.thermal.cooling_devices.value = "invalid fixture";
  await page.routeWebSocket("**/ws/v1/telemetry", (socket) =>
    socket.send(JSON.stringify(snapshot)),
  );
  await page.goto("/");
  await expect(page.getByText("MOCK DATA")).toBeVisible();
  if (test.info().project.name === "mobile") {
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  }
  await page.getByRole("button", { name: "System Information" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Dashboard unavailable" }),
  ).toBeVisible();
});

test("all pages, responsive layout and mock identification", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("/");
  await expect(page.getByText("MOCK DATA", { exact: true })).toBeVisible();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Home", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "CPU utilization history" }),
  ).toBeVisible();
  await expect
    .poll(
      async () =>
        await page
          .getByRole("img", { name: "CPU utilization history" })
          .locator("path")
          .getAttribute("d"),
    )
    .toMatch(/L.*L.*L.*L/);
  await page.screenshot({
    path: `../docs/screenshots/mock-overview-${info.project.name}.png`,
    fullPage: true,
  });
  for (const name of [
    "Autopilot Firmware",
    "MAVLink Inspector",
    "Autopilot Parameters",
    "Vehicle Setup",
    "System Information",
    "Video Streams",
    "BPU",
    "ROS2",
    "Network",
    "Available Services",
    "Diagnostics",
    "Version",
    "Home",
  ]) {
    if (info.project.name === "mobile")
      await page.getByRole("button", { name: "Toggle navigation" }).click();
    await page.getByRole("button", { name, exact: true }).click();
    await expect(
      page.getByRole("heading", { name, exact: true, level: 1 }),
    ).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
  }
  if (info.project.name === "desktop") {
    await page.getByRole("button", { name: "Collapse sidebar" }).click();
    await expect(
      page.getByRole("button", { name: "Expand sidebar" }),
    ).toBeVisible();
  }
  expect(errors).toEqual([]);
});

test("disconnect, stale data and automatic reconnection", async ({ page }) => {
  let drop = false;
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    if (drop) {
      ws.close();
      return;
    }
    const server = ws.connectToServer();
    server.onMessage((message) => {
      if (!drop) ws.send(message);
      else {
        server.close();
        ws.close();
      }
    });
  });
  await page.goto("/");
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  drop = true;
  await expect(page.getByRole("alert")).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole("alert")).toContainText("STALE DATA", {
    timeout: 12000,
  });
  drop = false;
  await expect(page.getByText("Connected", { exact: true })).toBeVisible({
    timeout: 20000,
  });
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("unavailable measurements and failed services remain explicit", async ({
  page,
}) => {
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    const server = ws.connectToServer();
    server.onMessage((message) => {
      const data = JSON.parse(String(message));
      data.data.thermal.cpu.value = null;
      data.data.thermal.cpu.status = "unavailable";
      data.data.thermal.cpu.reason = "Thermal zone permission denied";
      data.data.services.docker.value.active = "failed";
      ws.send(JSON.stringify(data));
    });
  });
  await page.goto("/");
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  await expect(
    page.getByText("Unavailable", { exact: true }).first(),
  ).toBeVisible();
  await expect(page.getByText("failed", { exact: true })).toHaveClass(/bad/);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});

test("BPU zero, dedicated sensor absence and retained ROS2 failure are explicit", async ({
  page,
}, info) => {
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    const server = ws.connectToServer();
    server.onMessage((message) => {
      const data = JSON.parse(String(message));
      data.data.bpu.utilization.value = 0;
      data.data.bpu.cpu_temperature_proxy.value = 58.728;
      data.data.ros2.available.value = null;
      data.data.ros2.available.reason = "ROS2 probe timed out after 8 seconds";
      data.data.ros2.detail.value = "ROS2 probe timed out after 8 seconds";
      data.data.ros2.diagnostic.value = "timeout";
      data.data.ros2.probe_duration.value = 8.002;
      data.data.ros2.consecutive_failures.value = 2;
      data.data.ros2.nodes.stale = true;
      data.data.ros2.topics.stale = true;
      ws.send(JSON.stringify(data));
    });
  });
  await page.goto("/");
  await expect(
    page.getByRole("meter", { name: "BPU utilization" }),
  ).toHaveAttribute("aria-valuenow", "0");
  const navigate = async (name: string) => {
    if (info.project.name === "mobile")
      await page.getByRole("button", { name: "Toggle navigation" }).click();
    await page.getByRole("button", { name, exact: true }).click();
  };
  await navigate("BPU");
  await expect(
    page.getByText(
      "CPU proxy is not an independently measured BPU temperature.",
    ),
  ).toBeVisible();
  await expect(page.getByText("58.7", { exact: true }).first()).toBeVisible();
  await page.screenshot({
    path: `../docs/screenshots/mock-bpu-${info.project.name}.png`,
    fullPage: true,
  });
  await navigate("ROS2");
  await expect(
    page
      .getByText("ROS2 probe timed out after 8 seconds", { exact: true })
      .first(),
  ).toBeVisible();
  await expect(page.getByText("Consecutive discovery failures")).toBeVisible();
  await expect(page.getByText("/mipi_cam", { exact: true })).toBeVisible();
  await page.screenshot({
    path: `../docs/screenshots/mock-ros2-${info.project.name}.png`,
    fullPage: true,
  });
});

test("CPU chart preserves unavailable gaps and isolated valid samples", async ({
  page,
}) => {
  let index = 0;
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    const server = ws.connectToServer();
    server.onMessage((message) => {
      const data = JSON.parse(String(message));
      data.sequence = ++index;
      data.data.cpu.overall.value = index === 2 ? null : 30 + index;
      data.data.cpu.overall.reason =
        index === 2 ? "No positive CPU-time delta" : null;
      ws.send(JSON.stringify(data));
    });
  });
  await page.goto("/");
  const chart = page.getByRole("img", { name: "CPU utilization history" });
  await expect
    .poll(async () => await chart.locator("path").getAttribute("d"))
    .toMatch(/M.*M/);
  await expect(chart.locator("circle").first()).toBeVisible();
  await expect(
    page.getByText(/1 unavailable\/stale samples in this window/),
  ).toBeVisible();
});

test("existing browser tab tolerates the older API after rollback", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    const server = ws.connectToServer();
    server.onMessage((message) => {
      const data = JSON.parse(String(message));
      data.version = "0.1.0";
      for (const field of [
        "probe_duration",
        "last_success",
        "consecutive_failures",
        "diagnostic",
        "detail",
        "stderr_excerpt",
      ])
        delete data.data.ros2[field];
      delete data.data.bpu.cpu_temperature_proxy;
      delete data.data.bpu.temperature_fallback;
      ws.send(JSON.stringify(data));
    });
  });
  await page.goto("/");
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  for (const name of ["BPU", "ROS2", "Video Streams", "Home"]) {
    if (info.project.name === "mobile")
      await page.getByRole("button", { name: "Toggle navigation" }).click();
    await page.getByRole("button", { name, exact: true }).click();
    await expect(
      page.getByRole("heading", { name, exact: true, level: 1 }),
    ).toBeVisible();
  }
  expect(errors).toEqual([]);
});

// REM-001: the watchdog follows the advertised sampling interval. The page
// clock is virtual, so long quiet periods are exercised deterministically.
for (const interval of [1, 10, 30, 60]) {
  test(`quiet ${interval}s interval stays connected, then loss and backend restart are detected`, async ({
    page,
  }) => {
    const template = await (await page.request.get("/api/v1/snapshot")).json();
    const base = Date.UTC(2026, 0, 1, 12, 0, 0);
    const watchdog = Math.max(10000, interval * 2000 + 5000);
    const sample = (sequence: number, at: number, label: string) => {
      const data = structuredClone(template);
      data.sequence = sequence;
      data.timestamp = new Date(at).toISOString();
      data.interval_seconds = interval;
      data.stale_after_seconds = Math.max(5, interval * 2.5);
      data.stale = false;
      data.data.system.hostname.value = label;
      return JSON.stringify(data);
    };
    await page.clock.install({ time: base });
    const sockets: { send: (message: string) => void }[] = [];
    await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
      sockets.push(ws);
      if (sockets.length === 1) ws.send(sample(1, base, "quiet-1"));
    });
    await page.goto("/");
    await expect(page.locator("main").getByText("quiet-1")).toBeVisible();
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();
    let now = base;
    for (let sequence = 2; sequence <= 4; sequence++) {
      await page.clock.runFor(interval * 1000);
      now += interval * 1000;
      sockets[0].send(sample(sequence, now, `quiet-${sequence}`));
      await expect(
        page.locator("main").getByText(`quiet-${sequence}`),
      ).toBeVisible();
    }
    expect(sockets).toHaveLength(1);
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();
    // Genuine silence: still connected just before the deadline, closed after.
    await page.clock.runFor(watchdog - 1000);
    expect(sockets).toHaveLength(1);
    await page.clock.runFor(2000);
    await expect(page.getByText("Reconnecting", { exact: true })).toBeVisible();
    // Backoff was reset by the accepted samples: first retry after 1 s.
    await page.clock.runFor(1500);
    await expect.poll(() => sockets.length).toBe(2);
    // Restarted backend: sequence starts again at 1.
    now += watchdog + 2500;
    sockets[1].send(sample(1, now, "restarted-1"));
    await expect(page.locator("main").getByText("restarted-1")).toBeVisible();
    await expect(page.getByText("Connected", { exact: true })).toBeVisible();
    expect(sockets).toHaveLength(2);
  });
}

// REM-016: owner-enabled camera power control through the real Nginx proxy.
// The mock graph always lists /mipi_cam, so node presence is set explicitly.
async function cameraPage(page: Page, nodePresent: boolean, mobile: boolean) {
  await page.routeWebSocket("**/ws/v1/telemetry", (ws) => {
    const server = ws.connectToServer();
    server.onMessage((message) => {
      const data = JSON.parse(String(message));
      data.data.cameras.node_present.value = nodePresent;
      ws.send(JSON.stringify(data));
    });
  });
  await page.goto("/");
  if (mobile)
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("button", { name: "Video Streams", exact: true })
    .click();
  return page.locator("section", { hasText: "Camera power" });
}

test("camera power can be turned on and off from the Cameras tab", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const panel = await cameraPage(page, false, info.project.name === "mobile");
  const on = panel.getByRole("button", { name: "Turn camera on" });
  const off = panel.getByRole("button", { name: "Turn camera off" });
  await expect(panel.getByText("Off", { exact: true })).toBeVisible();
  await expect(off).toBeDisabled();
  await on.click();
  await expect(panel.getByText("On", { exact: true })).toBeVisible();
  await expect(on).toBeDisabled();
  await off.click();
  await expect(panel.getByText("Off", { exact: true })).toBeVisible();
  // Nginx still rejects every other write and requests lacking the header.
  expect((await page.request.post("/api/v1/system")).status()).toBe(405);
  const forged = await page.request.post("/api/v1/camera/control/start", {
    headers: { Origin: "http://127.0.0.1:18088" },
  });
  expect(forged.status()).toBe(403);
  const foreign = await page.request.post("/api/v1/camera/control/start", {
    headers: {
      Origin: "http://evil.example",
      "X-RDK-Request": "camera-control",
    },
  });
  expect(foreign.status()).toBe(403);
  expect(errors).toEqual([]);
});

test("camera started outside the dashboard cannot be double-started", async ({
  page,
}, info) => {
  // Fixed control status: independent of earlier actions on the shared mock.
  await page.route("**/api/v1/camera/control", (route) =>
    route.fulfill({
      json: {
        enabled: true,
        unit: "rdk-camera.service",
        managed: true,
        state: "inactive",
        sub_state: "dead",
        pid: null,
        reason: null,
        last_action: null,
      },
    }),
  );
  const panel = await cameraPage(page, true, info.project.name === "mobile");
  await expect(
    panel.getByText("Running outside dashboard", { exact: true }),
  ).toBeVisible();
  await expect(
    panel.getByRole("button", { name: "Turn camera on" }),
  ).toBeDisabled();
  await expect(
    panel.getByRole("button", { name: "Turn camera off" }),
  ).toBeDisabled();
});

// v0.3.0: BlueOS-style vehicle flow against the mock backend through real Nginx.
const VEHICLE = {
  Origin: "http://127.0.0.1:8088",
  "X-RDK-Request": "vehicle-control",
};

test("vehicle page: choose SITL, install firmware, start and see telemetry", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  // The mock backend is shared between projects: start from a stopped autopilot.
  await page.request.post("/api/v1/vehicle/autopilot/stop", {
    headers: VEHICLE,
  });
  await page.goto("/");
  if (info.project.name === "mobile")
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("button", { name: "Autopilot Firmware", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Autopilot Firmware", level: 1 }),
  ).toBeVisible();
  await page.getByRole("radio", { name: "SITL" }).check();
  await page.getByRole("button", { name: "Set board", exact: true }).click();
  await expect(page.getByText("Board set")).toBeVisible();
  await page
    .getByRole("button", { name: "Install firmware", exact: true })
    .click();
  await expect(page.getByText(/Installed: copter stable/)).toBeVisible();
  await page
    .getByRole("button", { name: "Start autopilot", exact: true })
    .click();
  await expect(page.getByText("Heartbeat", { exact: true })).toBeVisible();
  await expect(page.getByText(/35\.87912\d*, 140\.33968\d*/)).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Stop autopilot", exact: true }),
  ).toBeEnabled();
  if (info.project.name === "mobile")
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("button", { name: "MAVLink Inspector", exact: true })
    .click();
  await expect(page.getByText("GLOBAL_POSITION_INT")).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `../docs/screenshots/mock-mavlink-${info.project.name}.png`,
    fullPage: true,
  });
  if (info.project.name === "mobile")
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("button", { name: "Autopilot Firmware", exact: true })
    .click();
  await expect(page.getByText("GPS_FIX_TYPE_RTK_FIXED")).toHaveCount(0);
  await expect(page.getByText(/RTK_FIXED · 10 sats/)).toBeVisible();
  await page.screenshot({
    path: `../docs/screenshots/mock-vehicle-${info.project.name}.png`,
    fullPage: true,
  });
  await page
    .getByRole("button", { name: "Stop autopilot", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "Start autopilot", exact: true }),
  ).toBeEnabled();
  // The last heartbeat stays fresh for heartbeat_stale_seconds (5 s) after a stop.
  await expect(page.getByText("No heartbeat", { exact: true })).toBeVisible({
    timeout: 10000,
  });
  expect(errors).toEqual([]);
});

test("vehicle writes are refused without origin and control header", async ({
  page,
}) => {
  const noHeader = await page.request.post("/api/v1/vehicle/autopilot/start", {
    headers: { Origin: "http://127.0.0.1:8088" },
  });
  expect(noHeader.status()).toBe(403);
  const foreign = await page.request.post("/api/v1/vehicle/board", {
    headers: { ...VEHICLE, Origin: "http://evil.example" },
    data: { kind: "sitl" },
  });
  expect(foreign.status()).toBe(403);
  expect(
    (
      await page.request.post("/api/v1/vehicle/autopilot/reboot", {
        headers: VEHICLE,
      })
    ).status(),
  ).toBe(405);
});

test("autopilot parameters and vehicle setup against the mock autopilot", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  // Same-origin fetches from the page, so Origin matches whatever port QA serves on.
  const api = (path: string, data?: unknown) =>
    page.evaluate(
      async ([p, d]) =>
        (
          await fetch(p as string, {
            method: "POST",
            headers: {
              "X-RDK-Request": "vehicle-control",
              ...(d ? { "Content-Type": "application/json" } : {}),
            },
            body: d ? JSON.stringify(d) : undefined,
          })
        ).status,
      [path, data] as const,
    );
  await api("/api/v1/vehicle/autopilot/stop");
  expect(await api("/api/v1/vehicle/board", { kind: "sitl" })).toBe(200);
  expect(
    await api("/api/v1/vehicle/firmware", {
      vehicle: "copter",
      channel: "stable",
    }),
  ).toBe(200);
  expect(await api("/api/v1/vehicle/autopilot/start")).toBe(200);
  await page.reload();
  const navigate = async (name: string) => {
    if (info.project.name === "mobile")
      await page.getByRole("button", { name: "Toggle navigation" }).click();
    await page.getByRole("button", { name, exact: true }).click();
    await expect(
      page.getByRole("heading", { name, exact: true, level: 1 }),
    ).toBeVisible();
  };
  await navigate("Autopilot Parameters");
  await page.getByRole("button", { name: /Load parameters|Reload/ }).click();
  await expect(page.getByText(/\d+ of \d+ loaded/)).toBeVisible();
  await page.getByRole("searchbox", { name: "Search parameters" }).fill("rtl");
  await expect(page.getByRole("cell", { name: "FRAME_CLASS" })).toHaveCount(0);
  await page.getByRole("cell", { name: "RTL_ALT", exact: true }).click();
  await page
    .getByRole("textbox", { name: "New value for RTL_ALT" })
    .fill("2000");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "RTL_ALT = 2000" }),
  ).toBeVisible();
  await expect(
    page.getByRole("cell", { name: "2000", exact: true }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `../docs/screenshots/mock-parameters-${info.project.name}.png`,
    fullPage: true,
  });
  await navigate("Vehicle Setup");
  await expect(page.getByRole("combobox", { name: "Frame class" })).toHaveValue(
    "1",
  );
  await page.getByRole("button", { name: "Calibrate gyroscope" }).click();
  await expect(
    page
      .getByRole("list", { name: "Autopilot messages" })
      .getByText("Calibration successful (MOCK)"),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `../docs/screenshots/mock-setup-${info.project.name}.png`,
    fullPage: true,
  });
  await api("/api/v1/vehicle/autopilot/stop");
  expect(errors).toEqual([]);
});

test("video streams: add a stream, save, start and stop", async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  if (info.project.name === "mobile")
    await page.getByRole("button", { name: "Toggle navigation" }).click();
  await page
    .getByRole("button", { name: "Video Streams", exact: true })
    .click();
  const card = page.locator("section").filter({ hasText: "Hardware H.264" });
  // Shared mock backend: return to a stopped, empty configuration first.
  if (await card.getByRole("button", { name: "Stop streaming" }).isEnabled())
    await card.getByRole("button", { name: "Stop streaming" }).click();
  for (const remove of await card
    .getByRole("button", { name: /^Remove (left|right) stream$/ })
    .all())
    await remove.click();
  if (await card.getByRole("button", { name: "Save" }).isEnabled())
    await card.getByRole("button", { name: "Save" }).click();
  await card.getByRole("button", { name: "Add left camera stream" }).click();
  await card
    .getByRole("textbox", { name: "New destination for left" })
    .fill("192.168.1.50:5600");
  await card.getByRole("button", { name: "Add", exact: true }).click();
  await expect(card.getByText("192.168.1.50:5600")).toBeVisible();
  await expect(
    card.getByRole("button", { name: "Start streaming" }),
  ).toBeDisabled();
  await card.getByRole("button", { name: "Save" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Saved" }),
  ).toBeVisible();
  await card.getByRole("button", { name: "Start streaming" }).click();
  await expect(card.getByText(/30 fps · \d+ kbit\/s/)).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `../docs/screenshots/mock-video-${info.project.name}.png`,
    fullPage: false,
  });
  await card.getByRole("button", { name: "Stop streaming" }).click();
  await expect(
    card.getByRole("button", { name: "Start streaming" }),
  ).toBeEnabled();
  expect(errors).toEqual([]);
});
