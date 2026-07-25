import { fmtDateTime, parseTime, shortEntity } from "./model.js";

const EMPLOYEE_ACTIVITY = [
  ["login", "Login recorded"],
  ["logon", "User session recorded"],
  ["email", "Email activity recorded"],
  ["attachment", "Email attachment recorded"],
  ["device", "Device activity recorded"],
  ["removable", "Removable-media activity recorded"],
  ["file", "File activity recorded"],
  ["web", "Web activity recorded"],
];

const TRANSACTION_FIELDS = {
  amount: "Transaction amount",
  oldbalanceOrg: "Origin balance before",
  newbalanceOrig: "Origin balance after",
  oldbalanceDest: "Destination balance before",
  newbalanceDest: "Destination balance after",
  type: "Transaction type",
};

function readableSource(source = "") {
  const normalized = source.toLowerCase();
  if (normalized.includes("cert")) return "CERT activity record";
  if (normalized.includes("fraudcom")) return "FraudCom transaction record";
  if (normalized.includes("paysim")) return "Transaction record";
  return source && source !== "unknown" ? source.replaceAll("_", " ") : "Activity record";
}

function formatValue(value) {
  const numeric = Number(value);
  if (value !== "" && Number.isFinite(numeric)) {
    return new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(numeric);
  }
  return String(value);
}

function parsedTransactionRows(reasons = []) {
  const seen = new Set();
  const rows = [];
  for (const reason of reasons) {
    const match = String(reason.raw_value || "").match(/\(([A-Za-z_]+)=([^)]+)\)/);
    if (!match || !TRANSACTION_FIELDS[match[1]] || seen.has(match[1])) continue;
    seen.add(match[1]);
    rows.push({
      label: TRANSACTION_FIELDS[match[1]],
      value: formatValue(match[2]),
    });
  }
  return rows;
}

function employeeActivityRows(reasons = [], time, windowStart, windowEnd) {
  const names = reasons.map((reason) => String(reason.signal_name || "").toLowerCase());
  const rows = [];
  for (const [token, label] of EMPLOYEE_ACTIVITY) {
    if (names.some((name) => name.includes(token)) && !rows.some((row) => row.label === label)) {
      rows.push({
        label,
        value: time || [windowStart, windowEnd].filter(Boolean).join(" – "),
      });
    }
  }
  return rows;
}

function contextRows(context = {}) {
  const logs = Array.isArray(context.logs) ? context.logs : [];
  if (logs.length) {
    return logs.slice(0, 20).map((log, index) => {
      const time = log.timestamp || log.event_time || log.time;
      const action = log.action || log.event || log.type || log.message || `Log entry ${index + 1}`;
      const details = Object.entries(log)
        .filter(([key, value]) =>
          !["timestamp", "event_time", "time", "action", "event", "type", "message"].includes(key)
          && value != null
          && value !== ""
        )
        .map(([key, value]) => `${key.replaceAll("_", " ")}: ${Array.isArray(value) ? value.join(", ") : value}`)
        .join(" · ");
      return {
        label: String(action).replaceAll("_", " "),
        value: [time ? fmtDateTime(parseTime(time)) : "", details].filter(Boolean).join(" · "),
      };
    });
  }

  const labels = {
    transaction_id: "Transaction ID",
    session_id: "Session ID",
    asset_id: "Asset",
    origin_account_id: "Origin account",
    destination_account_id: "Destination account",
    source_ip: "Source IP",
    device_id: "Device",
    geo: "Location",
    channel: "Channel",
  };
  return Object.entries(labels)
    .filter(([key]) => context[key] != null && context[key] !== "")
    .map(([key, label]) => ({ label, value: String(context[key]) }));
}

export function displayIdentity(item) {
  const id = shortEntity(item?.entity_id);
  return item?.domain === "ps2_transaction"
    ? `Customer account ${id}`
    : `Employee ${id}`;
}

export function activityRows(item) {
  const assessment = item?.assessment || {};
  const context = assessment.event_context || {};
  const time = fmtDateTime(parseTime(assessment.event_time));
  const windowStart = fmtDateTime(parseTime(assessment.window_start));
  const windowEnd = fmtDateTime(parseTime(assessment.window_end));
  const rows = contextRows(context);

  if (item?.domain === "ps2_transaction") {
    rows.push(...parsedTransactionRows(assessment.reasons));
  } else {
    rows.push(...employeeActivityRows(assessment.reasons, time, windowStart, windowEnd));
  }

  if (!rows.length) {
    rows.push({ label: readableSource(assessment.source), value: time });
  }

  return rows.filter((row, index, all) =>
    row.value && all.findIndex((candidate) => candidate.label === row.label && candidate.value === row.value) === index
  );
}

export function primaryActivity(item) {
  const first = activityRows(item)[0];
  return first ? `${first.label} · ${first.value}` : "Activity record available";
}
