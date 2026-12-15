"use strict";
function ledgerTimeKey(row) {
  const value = String(row.transaction_time || "")
    .trim()
    .replace(" ", "T");
  if (
    !/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$/.test(value) ||
    row.validation_warnings?.includes("invalid_transaction_time")
  )
    return "\uffff";
  if (value.length === 10) return value + "T00:00:00";
  return value.length === 16 ? value + ":00" : value;
}
function compareLedgerRows(a, b) {
  const time = ledgerTimeKey(a).localeCompare(ledgerTimeKey(b));
  if (time) return time;
  return (
    String(a.file_id || "").localeCompare(String(b.file_id || "")) ||
    (a.page_number || 0) - (b.page_number || 0) ||
    (a.row_index || 0) - (b.row_index || 0) ||
    String(a.bank_name || "").localeCompare(String(b.bank_name || "")) ||
    String(a.account_key || "").localeCompare(String(b.account_key || "")) ||
    String(a.transaction_id).localeCompare(String(b.transaction_id))
  );
}
function moneyCents(value) {
  const text = String(value ?? "")
    .replaceAll(",", "")
    .trim();
  if (!/^[+-]?\d+(?:\.\d{1,2})?$/.test(text)) return null;
  const negative = text.startsWith("-");
  const [whole, fraction = ""] = text.replace(/^[+-]/, "").split(".");
  const cents = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
  return negative ? -cents : cents;
}
function formatMoney(value) {
  const cents = moneyCents(value);
  if (cents === null) return String(value ?? "");
  const abs = cents < 0n ? -cents : cents;
  return (
    (cents < 0n ? "-" : "") +
    String(abs / 100n).replace(/\B(?=(\d{3})+(?!\d))/g, ",") +
    "." +
    String(abs % 100n).padStart(2, "0")
  );
}
function wanText(value) {
  const cents = moneyCents(value);
  if (cents === null) return "";
  const abs = cents < 0n ? -cents : cents;
  if (abs < 1000000n) return "";
  const rounded = (abs + 5000n) / 10000n;
  const number = (
    String(rounded / 100n) +
    "." +
    String(rounded % 100n).padStart(2, "0")
  ).replace(/\.?0+$/, "");
  return (
    (rounded * 10000n === abs ? "" : "约") +
    (cents < 0n ? "-" : "") +
    number +
    "万"
  );
}
function moneyMeta(value, currency = "CNY") {
  const label = [wanText(value), currency && currency !== "CNY" ? currency : ""]
    .filter(Boolean)
    .join(" · ");
  return label ? `<small class="money-wan">${escape(label)}</small>` : "";
}
function moneyInline(value) {
  return (
    formatMoney(value) + (wanText(value) ? "（" + wanText(value) + "）" : "")
  );
}
function centsValue(cents) {
  const abs = cents < 0n ? -cents : cents;
  return `${cents < 0n ? "-" : ""}${abs / 100n}.${String(abs % 100n).padStart(2, "0")}`;
}
function transferEntries(rows, links) {
  const indexed = new Map(rows.map((r) => [r.transaction_id, r]));
  const groups = new Map(),
    membership = new Map();
  for (const link of links) {
    if (link.status !== "confirmed") continue;
    const out = indexed.get(link.outflow_id),
      inc = indexed.get(link.inflow_id);
    if (
      !out ||
      !inc ||
      out.review_status === "excluded" ||
      inc.review_status === "excluded" ||
      out.refund_id ||
      inc.refund_id
    )
      continue;
    const day = ledgerTimeKey(out).slice(0, 10),
      name = String(out.account_full_name || "").trim(),
      amount = moneyCents(out.amount);
    // Display grouping requires a confirmed, same-day self-transfer. Never
    // infer a new link or combine a transfer crossing midnight.
    if (!out.account_key || !inc.account_key ||
        !/^\d{4}-\d{2}-\d{2}$/.test(day) ||
        day !== ledgerTimeKey(inc).slice(0, 10) ||
        !name || name !== String(inc.account_full_name || "").trim() ||
        !out.currency || out.currency !== inc.currency ||
        out.direction !== "outflow" || inc.direction !== "inflow" ||
        amount === null || amount <= 0n || amount !== moneyCents(inc.amount))
      continue;
    const key = JSON.stringify([day, name, out.currency]);
    if (
      membership.has(out.transaction_id) ||
      membership.has(inc.transaction_id)
    )
      continue;
    const group = groups.get(key) || {
      kind: "transfer-group",
      key,
      day,
      currency: out.currency,
      pairs: [],
      rows: [],
      accounts: new Map(),
      routes: new Map(),
    };
    group.pairs.push(link);
    group.rows.push(out, inc);
    for (const [row, change] of [[out, -amount], [inc, amount]]) {
      const account = group.accounts.get(row.account_key) || {row, net: 0n};
      account.net += change;
      group.accounts.set(row.account_key, account);
    }
    const routeKey = JSON.stringify([out.account_key, inc.account_key]);
    const route = group.routes.get(routeKey) || {out, inc, cents: 0n};
    route.cents += amount;
    group.routes.set(routeKey, route);
    groups.set(key, group);
    membership.set(out.transaction_id, key);
    membership.set(inc.transaction_id, key);
  }
  for (const group of groups.values()) {
    group.rows.sort(compareLedgerRows);
    // Sum net destination receipts rather than every hop. A→B→C is counted
    // once; reverse transfers and closed loops are shown as net movement.
    group.amount = centsValue([...group.accounts.values()].reduce(
      (sum, a) => sum + (a.net > 0n ? a.net : 0n), 0n));
    const routes = [...group.routes.values()].sort((a, b) =>
      compareLedgerRows(a.out, b.out));
    group.paths = [];
    const visited = new Set();
    const follow = (start) => {
      const queue = [start];
      for (let i = 0; i < queue.length; i++) {
        const key = queue[i];
        if (visited.has(key)) continue;
        visited.add(key);
        for (const route of routes) {
          if (route.out.account_key !== key) continue;
          group.paths.push(route);
          queue.push(route.inc.account_key);
        }
      }
    };
    for (const [key, account] of group.accounts)
      if (account.net < 0n) follow(key);
    for (const route of routes) follow(route.out.account_key);
  }
  const emitted = new Set(),
    result = [];
  for (const row of rows) {
    const key = membership.get(row.transaction_id);
    if (!key) {
      result.push(row);
      continue;
    }
    if (!emitted.has(key)) {
      emitted.add(key);
      result.push(groups.get(key));
    }
  }
  return result;
}
