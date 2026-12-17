/*
 * SDIO SuperBroker controller.
 *
 * Rewrite of the original controllerSB.js for the Stack4Things overlay:
 *   - every address / port / credential comes from the environment
 *   - all SQL is parameterised (the original concatenated request fields)
 *   - the tables the original code used but never created (destination_load,
 *     pending_deliveries, rewire_requests.active) are created on start
 *   - forwarding_history records the real source broker
 *   - new: GET /health, GET /state, POST /brokerLoad, POST /setRouteActive
 * The REST contract used by the federator functions and by the broker agent
 * (/requestDataForwarding, /registerBroker, /checkBroker, /checkTopic,
 * /registerBrokerTopic, /receiveRewireData, /receiveRewireDataFromSB,
 * /processPendingDeliveries, /reshapeFlow) is unchanged.
 */
"use strict";

const express = require("express");
const mariadb = require("mariadb");

const env = (k, d) => (process.env[k] === undefined || process.env[k] === "" ? d : process.env[k]);

const CFG = {
  name: env("SB_NAME", "SB1"),
  domain: env("SB_DOMAIN", "domain1"),
  advertiseIp: env("SB_ADVERTISE_IP", "127.0.0.1"),
  host: env("SB_HOST", "0.0.0.0"),
  port: parseInt(env("SB_PORT", "9101"), 10),
  brokerPort: parseInt(env("BROKER_PORT", "9102"), 10),
  federatorUrl: env("FEDERATOR_URL", "http://127.0.0.1:7070").replace(/\/+$/, ""),
  token: env("SDIO_TOKEN", ""),
  timeoutMs: parseInt(env("HTTP_TIMEOUT_MS", "5000"), 10),
  db: {
    host: env("SBDB_HOST", "127.0.0.1"),
    port: parseInt(env("SBDB_PORT", "3306"), 10),
    user: env("SBDB_USER", "superbroker"),
    password: env("SBDB_PASSWORD", "password"),
    database: env("SBDB_NAME", "sbdb"),
  },
};

const log = (...a) => console.log(new Date().toISOString(), ...a);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const pool = mariadb.createPool({ ...CFG.db, allowPublicKeyRetrieval: true, connectionLimit: 5 });

const api = express();
api.use(express.json());
// COUNT(*) comes back from the driver as BigInt, which JSON cannot carry.
api.set("json replacer", (_k, v) => (typeof v === "bigint" ? Number(v) : v));

const timeWindow = () => Math.floor(Date.now() / 60000);

async function postJson(url, body) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), CFG.timeoutMs);
  try {
    const r = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal: ctl.signal,
    });
    return r;
  } finally {
    clearTimeout(t);
  }
}

function requireToken(req, res, next) {
  if (!CFG.token) return next();
  if (req.get("X-SDIO-Token") === CFG.token) return next();
  return res.status(401).json({ res: "unauthorized" });
}

// ---------------------------------------------------------------- schema --
const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS brokers (
     broker_id INT NOT NULL AUTO_INCREMENT, ip VARCHAR(64), name VARCHAR(100),
     UNIQUE (ip, name), CONSTRAINT brokers_pk PRIMARY KEY (broker_id))`,
  `CREATE TABLE IF NOT EXISTS topics (
     topic_id INT NOT NULL AUTO_INCREMENT, broker_id INT, topic VARCHAR(100),
     UNIQUE (broker_id, topic), CONSTRAINT topics_pk PRIMARY KEY (topic_id))`,
  `CREATE TABLE IF NOT EXISTS rewire_requests (
     id INT NOT NULL AUTO_INCREMENT, destSBIP VARCHAR(64), destBrokerName VARCHAR(100),
     Topic VARCHAR(100), destTopic VARCHAR(100), active TINYINT(1) NOT NULL DEFAULT 1,
     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
     UNIQUE (Topic, destSBIP, destBrokerName), CONSTRAINT rewire_requests_pk PRIMARY KEY (id))`,
  `ALTER TABLE rewire_requests ADD COLUMN IF NOT EXISTS active TINYINT(1) NOT NULL DEFAULT 1`,
  `CREATE TABLE IF NOT EXISTS forwarding_history (
     id INT AUTO_INCREMENT PRIMARY KEY, time_window INT, source_brokers VARCHAR(255),
     destination_brokers VARCHAR(255), source_topics TEXT, destination_topics TEXT,
     mapping TEXT, data_payload TEXT, event_type VARCHAR(50),
     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)`,
  `CREATE TABLE IF NOT EXISTS destination_load (
     broker_name VARCHAR(100) NOT NULL PRIMARY KEY, broker_ip VARCHAR(64),
     current_load INT NOT NULL DEFAULT 0, max_load INT NOT NULL DEFAULT 100,
     status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
     updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)`,
  `CREATE TABLE IF NOT EXISTS pending_deliveries (
     id INT AUTO_INCREMENT PRIMARY KEY, source_topic VARCHAR(100), dest_broker_name VARCHAR(100),
     dest_broker_ip VARCHAR(64), dest_topic VARCHAR(100), data_payload TEXT,
     status VARCHAR(20) NOT NULL DEFAULT 'PENDING', retry_count INT NOT NULL DEFAULT 0,
     created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, delivered_at TIMESTAMP NULL DEFAULT NULL)`,
];

async function initSchema() {
  for (let attempt = 1; ; attempt++) {
    try {
      for (const sql of SCHEMA) await pool.query(sql);
      log("schema ready");
      return;
    } catch (e) {
      log(`schema init attempt ${attempt} failed: ${e.message}`);
      await sleep(Math.min(5000, 500 * attempt));
    }
  }
}

// ------------------------------------------------------ federation helpers --
async function registerWithFederator() {
  const body = {
    function_id: "60a16cf5-2ccd-4cb0-9e18-64dca9550331",
    input: JSON.stringify({
      ipSuperBroker: CFG.advertiseIp,
      superBrokerName: CFG.name,
      superBrokerDomain: CFG.domain,
    }),
  };
  const r = await postJson(`${CFG.federatorUrl}/v1/executions/`, body);
  return r.status;
}

async function keepRegistered() {
  // Retry until the federator is up, then refresh periodically so that a
  // federator restart with an empty DB learns about us again.
  for (;;) {
    try {
      const s = await registerWithFederator();
      log(`registered with federator (HTTP ${s})`);
      await sleep(60000);
    } catch (e) {
      log(`federator not reachable yet: ${e.message}`);
      await sleep(5000);
    }
  }
}

async function brokerIpOf(name) {
  const rows = await pool.query("SELECT ip FROM brokers WHERE name = ?", [name]);
  return rows.length ? rows[0].ip : null;
}

async function sourceBrokerOf(topic) {
  const rows = await pool.query(
    "SELECT b.name FROM brokers b JOIN topics t ON t.broker_id = b.broker_id WHERE t.topic = ? LIMIT 1",
    [topic]
  );
  return rows.length ? rows[0].name : "UNKNOWN_SOURCE_BROKER";
}

async function logHistory(sourceTopic, destBroker, destTopic, data, eventType) {
  try {
    const src = await sourceBrokerOf(sourceTopic);
    await pool.query(
      `INSERT INTO forwarding_history
       (time_window, source_brokers, destination_brokers, source_topics, destination_topics, mapping, data_payload, event_type)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      [timeWindow(), src, destBroker, sourceTopic, destTopic,
       `${sourceTopic} -> ${destBroker}.${destTopic}`, data === undefined ? null : data, eventType]
    );
  } catch (e) {
    log("could not write forwarding history:", e.message);
  }
}

// Data for a route goes to the destination SuperBroker, which hands it to the
// destination broker. `ip` is that SuperBroker's address.
async function deliverViaDestSB(destSBIP, destBrokerName, destTopic, data) {
  const r = await postJson(`http://${destSBIP}:${CFG.port}/receiveRewireDataFromSB`, {
    BrokerName: destBrokerName, Topic: destTopic, data,
  });
  if (!r.ok) throw new Error(`dest SB answered ${r.status}`);
}

async function loadInfo(brokerName) {
  const rows = await pool.query(
    "SELECT broker_ip, current_load, max_load, status FROM destination_load WHERE broker_name = ?",
    [brokerName]
  );
  return rows.length ? rows[0] : null;
}

const overloaded = (l) => l && (l.status !== "ACTIVE" || l.current_load >= l.max_load);

async function queueDelivery(topic, destBroker, destSBIP, destTopic, data, eventType) {
  await pool.query(
    `INSERT INTO pending_deliveries (source_topic, dest_broker_name, dest_broker_ip, dest_topic, data_payload, status)
     VALUES (?, ?, ?, ?, ?, 'PENDING')`,
    [topic, destBroker, destSBIP, destTopic, data]
  );
  await logHistory(topic, destBroker, destTopic, data, eventType);
}

// ------------------------------------------------------------- endpoints --
api.get("/health", (_req, res) => res.json({ res: 0, name: CFG.name, domain: CFG.domain }));

api.post("/requestDataForwarding", async (req, res) => {
  const { Topic, DestSBIP, DestBrokerName, DestTopic } = req.body || {};
  if (!Topic || !DestSBIP || !DestBrokerName || !DestTopic) {
    return res.json({ res: "Missing Topic, DestSBIP, DestBrokerName or DestTopic" });
  }
  log(`forward ${Topic} -> ${DestBrokerName}.${DestTopic} @ ${DestSBIP}`);
  try {
    const src = await pool.query(
      "SELECT b.ip FROM brokers b JOIN topics t ON b.broker_id = t.broker_id WHERE t.topic = ? LIMIT 1",
      [Topic]
    );
    if (!src.length) return res.json({ res: "No Available Broker with topic: " + Topic });
    const brokerIP = src[0].ip;

    try {
      await pool.query(
        "INSERT INTO rewire_requests (Topic, destSBIP, destBrokerName, destTopic, active) VALUES (?, ?, ?, ?, 1)",
        [Topic, DestSBIP, DestBrokerName, DestTopic]
      );
    } catch (e) {
      if (e.errno === 1062) {
        // Same route asked twice: treat as a reactivation of the existing one.
        await pool.query(
          "UPDATE rewire_requests SET active = 1, destTopic = ? WHERE Topic = ? AND destSBIP = ? AND destBrokerName = ?",
          [DestTopic, Topic, DestSBIP, DestBrokerName]
        );
        return res.json({ res: "Request completed Freq" });
      }
      throw e;
    }
    await logHistory(Topic, DestBrokerName, DestTopic, undefined, "FORWARDING_REQUEST");

    const n = await pool.query("SELECT COUNT(*) AS freq FROM rewire_requests WHERE Topic = ? AND active = 1", [Topic]);
    if (Number(n[0].freq) > 1) return res.json({ res: "Request completed Freq" });

    try {
      const r = await postJson(`http://${brokerIP}:${CFG.brokerPort}/requestDataForwardingN`, { Topic });
      return res.json({
        res: r.status === 200 ? "Request completed" : "Rewire request made to broker but broker could not handle it",
      });
    } catch (e) {
      log("broker unreachable:", e.message);
      return res.json({ res: "Could not request for data" });
    }
  } catch (e) {
    log("requestDataForwarding failed:", e.message);
    return res.json({ res: "Please try later", error: String(e.message) });
  }
});

api.post("/registerBroker", async (req, res) => {
  const brokerName = req.query.BrokerName;
  const ipBroker = req.query.IPBroker;
  if (!brokerName || !ipBroker) return res.status(400).json({ res: "BrokerName and IPBroker required" });
  log(`broker '${brokerName}' (${ipBroker}) registers`);
  try {
    const found = await pool.query("SELECT broker_id FROM brokers WHERE name = ?", [brokerName]);
    let id;
    if (found.length) {
      id = found[0].broker_id;
      await pool.query("UPDATE brokers SET ip = ? WHERE name = ?", [ipBroker, brokerName]);
    } else {
      await pool.query("INSERT IGNORE INTO brokers (ip, name) VALUES (?, ?)", [ipBroker, brokerName]);
      id = (await pool.query("SELECT broker_id FROM brokers WHERE name = ?", [brokerName]))[0].broker_id;
    }
    // A broker that re-registers starts from a clean slate: it will announce
    // its topics again, and routes of topics it no longer owns are dropped.
    await pool.query(
      "DELETE FROM rewire_requests WHERE Topic IN (SELECT topic FROM topics WHERE broker_id = ?)", [id]);
    await pool.query("DELETE FROM topics WHERE broker_id = ?", [id]);
    return res.json({ domain: CFG.domain });
  } catch (e) {
    log("registerBroker failed:", e.message);
    return res.status(500).json({ res: "error", error: String(e.message) });
  }
});

api.post("/checkBroker", async (req, res) => {
  try {
    const rows = await pool.query("SELECT name FROM brokers WHERE name = ?", [(req.body || {}).BrokerName]);
    return res.json({ res: rows.length ? 0 : -1 });
  } catch (e) {
    return res.json({ res: -2 });
  }
});

api.post("/checkTopic", async (req, res) => {
  try {
    const rows = await pool.query("SELECT topic FROM topics WHERE topic = ?", [(req.body || {}).topic]);
    return res.json({ res: rows.length ? 0 : -1 });
  } catch (e) {
    return res.json({ res: -2 });
  }
});

api.post("/registerBrokerTopic", async (req, res) => {
  const brokerName = req.query.BrokerName;
  const topic = req.query.Topic;
  try {
    const b = await pool.query("SELECT broker_id FROM brokers WHERE name = ?", [brokerName]);
    if (!b.length) return res.status(404).json({ res: "unknown broker" });
    await pool.query("INSERT IGNORE INTO topics (broker_id, topic) VALUES (?, ?)", [b[0].broker_id, topic]);
    return res.json({ res: 0 });
  } catch (e) {
    log("registerBrokerTopic failed:", e.message);
    return res.status(500).json({ res: "error" });
  }
});

// Data arriving from a local broker for a topic that has routes.
api.post("/receiveRewireData", async (req, res) => {
  const data = req.query.data !== undefined ? req.query.data : (req.body || {}).data;
  const Topic = req.query.Topic !== undefined ? req.query.Topic : (req.body || {}).Topic;
  try {
    const routes = await pool.query(
      "SELECT destSBIP, destBrokerName, destTopic FROM rewire_requests WHERE Topic = ? AND active = 1", [Topic]);
    if (!routes.length) return res.json({ res: "No forwarding routes found" });
    res.json({ res: "Data processing started" });
    for (const r of routes) {
      try {
        const load = await loadInfo(r.destBrokerName);
        if (overloaded(load)) {
          await queueDelivery(Topic, r.destBrokerName, r.destSBIP, r.destTopic, data, "DATA_QUEUED_OVERLOAD");
          continue;
        }
        await deliverViaDestSB(r.destSBIP, r.destBrokerName, r.destTopic, data);
        await logHistory(Topic, r.destBrokerName, r.destTopic, data, "DATA_DELIVERED");
      } catch (e) {
        log(`delivery to ${r.destBrokerName} failed, queueing:`, e.message);
        await queueDelivery(Topic, r.destBrokerName, r.destSBIP, r.destTopic, data, "DATA_QUEUED_ERROR").catch(() => {});
      }
    }
  } catch (e) {
    log("receiveRewireData failed:", e.message);
    if (!res.headersSent) res.json({ res: "Error receiving rewire data", error: String(e.message) });
  }
});

// Data arriving from a colleague SuperBroker for one of our brokers.
api.post("/receiveRewireDataFromSB", async (req, res) => {
  const { BrokerName, Topic, data } = req.body || {};
  try {
    const ip = await brokerIpOf(BrokerName);
    if (!ip) return res.status(404).json({ res: "unknown broker" });
    const r = await postJson(`http://${ip}:${CFG.brokerPort}/requestDataPublishing`, { Topic, data });
    return res.status(r.ok ? 200 : 502).json({ res: r.ok ? 0 : "broker refused" });
  } catch (e) {
    log("receiveRewireDataFromSB failed:", e.message);
    return res.status(502).json({ res: "broker unreachable" });
  }
});

api.post("/processPendingDeliveries", requireToken, async (_req, res) => {
  try {
    const rows = await pool.query("SELECT * FROM pending_deliveries WHERE status = 'PENDING' ORDER BY created_at ASC");
    let delivered = 0, stillPending = 0;
    for (const d of rows) {
      const load = await loadInfo(d.dest_broker_name);
      if (overloaded(load)) {
        stillPending++;
        await pool.query("UPDATE pending_deliveries SET retry_count = retry_count + 1 WHERE id = ?", [d.id]);
        continue;
      }
      try {
        await deliverViaDestSB(d.dest_broker_ip, d.dest_broker_name, d.dest_topic, d.data_payload);
        await pool.query("UPDATE pending_deliveries SET status = 'DELIVERED', delivered_at = CURRENT_TIMESTAMP WHERE id = ?", [d.id]);
        await logHistory(d.source_topic, d.dest_broker_name, d.dest_topic, d.data_payload, "PENDING_DELIVERED");
        delivered++;
      } catch (e) {
        stillPending++;
        await pool.query("UPDATE pending_deliveries SET retry_count = retry_count + 1 WHERE id = ?", [d.id]);
      }
    }
    return res.json({ res: rows.length ? "Pending processing completed" : "No pending deliveries", delivered, stillPending });
  } catch (e) {
    return res.json({ res: "Error processing pending deliveries", error: String(e.message) });
  }
});

api.post("/reshapeFlow", requireToken, async (req, res) => {
  const { Topic, DestSBIP, DestBrokerName, DestTopic } = req.body || {};
  if (!Topic || !DestSBIP || !DestBrokerName || !DestTopic) return res.json({ res: "Missing fields" });
  try {
    await pool.query("UPDATE rewire_requests SET active = 0 WHERE Topic = ?", [Topic]);
    await pool.query(
      `INSERT INTO rewire_requests (Topic, destSBIP, destBrokerName, destTopic, active) VALUES (?, ?, ?, ?, 1)
       ON DUPLICATE KEY UPDATE destTopic = VALUES(destTopic), active = 1`,
      [Topic, DestSBIP, DestBrokerName, DestTopic]
    );
    await logHistory(Topic, DestBrokerName, DestTopic, undefined, "FLOW_RESHAPED");
    return res.json({ res: "Flow reshaped successfully" });
  } catch (e) {
    return res.json({ res: "Error reshaping flow", error: String(e.message) });
  }
});

// ---- new in the S4T integration -------------------------------------------

// Pause / resume / delete one route without touching the others.
api.post("/setRouteActive", requireToken, async (req, res) => {
  const { Topic, DestSBIP, DestBrokerName, active, remove } = req.body || {};
  if (!Topic || !DestSBIP || !DestBrokerName) return res.json({ res: "Missing fields" });
  try {
    let r;
    if (remove) {
      r = await pool.query("DELETE FROM rewire_requests WHERE Topic = ? AND destSBIP = ? AND destBrokerName = ?",
        [Topic, DestSBIP, DestBrokerName]);
    } else {
      r = await pool.query("UPDATE rewire_requests SET active = ? WHERE Topic = ? AND destSBIP = ? AND destBrokerName = ?",
        [active ? 1 : 0, Topic, DestSBIP, DestBrokerName]);
    }
    if (!Number(r.affectedRows)) return res.status(404).json({ res: "route not found" });
    await logHistory(Topic, DestBrokerName, "", undefined, remove ? "ROUTE_REMOVED" : active ? "ROUTE_RESUMED" : "ROUTE_PAUSED");
    return res.json({ res: 0 });
  } catch (e) {
    return res.status(500).json({ res: "error", error: String(e.message) });
  }
});

// Destination brokers report (or an operator sets) how busy they are.
api.post("/brokerLoad", requireToken, async (req, res) => {
  const { BrokerName, BrokerIP, current_load, max_load, status } = req.body || {};
  if (!BrokerName) return res.json({ res: "BrokerName required" });
  try {
    await pool.query(
      `INSERT INTO destination_load (broker_name, broker_ip, current_load, max_load, status) VALUES (?, ?, ?, ?, ?)
       ON DUPLICATE KEY UPDATE broker_ip = COALESCE(VALUES(broker_ip), broker_ip),
         current_load = VALUES(current_load), max_load = VALUES(max_load), status = VALUES(status)`,
      [BrokerName, BrokerIP || null, current_load || 0, max_load || 100, status || "ACTIVE"]
    );
    return res.json({ res: 0 });
  } catch (e) {
    return res.status(500).json({ res: "error", error: String(e.message) });
  }
});

api.get("/state", async (_req, res) => {
  try {
    const [brokers, topics, routes, stats, load, pending, history] = await Promise.all([
      pool.query("SELECT broker_id, ip, name FROM brokers ORDER BY name"),
      pool.query("SELECT t.topic_id, b.name AS broker_name, t.topic FROM topics t LEFT JOIN brokers b ON b.broker_id = t.broker_id ORDER BY t.topic"),
      pool.query("SELECT id, Topic, destSBIP, destBrokerName, destTopic, active, created_at FROM rewire_requests ORDER BY id"),
      pool.query(`SELECT source_topics AS topic, destination_brokers AS dest_broker,
                    SUM(event_type IN ('DATA_DELIVERED','PENDING_DELIVERED')) AS delivered,
                    SUM(event_type LIKE 'DATA_QUEUED%') AS queued,
                    MAX(created_at) AS last_event
                  FROM forwarding_history GROUP BY source_topics, destination_brokers`),
      pool.query("SELECT broker_name, broker_ip, current_load, max_load, status, updated_at FROM destination_load"),
      pool.query("SELECT status, COUNT(*) AS n FROM pending_deliveries GROUP BY status"),
      pool.query("SELECT id, time_window, source_brokers, destination_brokers, source_topics, destination_topics, mapping, event_type, created_at FROM forwarding_history ORDER BY id DESC LIMIT 50"),
    ]);
    const key = (t, b) => t + "\u0000" + b;
    const st = new Map(stats.map((s) => [key(s.topic, s.dest_broker), s]));
    for (const r of routes) {
      const s = st.get(key(r.Topic, r.destBrokerName));
      r.delivered = s ? Number(s.delivered) : 0;
      r.queued = s ? Number(s.queued) : 0;
      r.last_event = s ? s.last_event : null;
    }
    return res.json({
      superbroker: { name: CFG.name, domain: CFG.domain, ip: CFG.advertiseIp },
      brokers, topics, routes, broker_load: load,
      pending: Object.fromEntries(pending.map((p) => [p.status, Number(p.n)])),
      history,
    });
  } catch (e) {
    return res.status(500).json({ error: String(e.message) });
  }
});

// ---------------------------------------------------------------- start ---
(async () => {
  await initSchema();
  api.listen(CFG.port, CFG.host, () => log(`SuperBroker ${CFG.name} (${CFG.domain}) on ${CFG.host}:${CFG.port}`));
  keepRegistered();
})();
