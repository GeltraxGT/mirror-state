"use strict";
/*
 * Mirror State demo — in-browser simulation of the protocol in CONTRACT.md.
 * Client A, the Server, and Client B all live in this page; a lag slider
 * stands in for the network. No live server, no external resources.
 *
 * Semantics mirror the core library:
 *  - edits apply optimistically to the client's visible overlay, instantly;
 *  - the server is authoritative and tracks a per-key last-changed version;
 *  - set/delete conflict iff the key changed on the server after the op's
 *    base_version; increments commute and never conflict;
 *  - acks/conflicts return after the lag; the other client then syncs,
 *    keeping its own pending ops replayed on top of the confirmed state.
 */

var KEYS = ["title", "count", "status"];
var INITIAL = { title: "Hello", count: 0, status: "draft" };

var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function copyState(state) {
  var out = {};
  KEYS.forEach(function (k) { out[k] = state[k]; });
  return out;
}

function applyOpTo(state, op) {
  if (op.kind === "set") {
    state[op.key] = op.value;
  } else if (op.kind === "delete") {
    delete state[op.key];
  } else if (op.kind === "increment") {
    var current = typeof state[op.key] === "number" ? state[op.key] : 0;
    state[op.key] = current + op.value;
  }
}

/* ---------------- Server ---------------- */

var server = {
  state: copyState(INITIAL),
  version: 0,
  keyVersion: { title: 0, count: 0, status: 0 },
  seenOpIds: {},
  opLog: [],

  apply: function (op) {
    if (this.seenOpIds[op.opId]) {
      return { status: "duplicate", opId: op.opId, serverVersion: this.version };
    }
    if (op.kind !== "increment" && this.keyVersion[op.key] > op.baseVersion) {
      return {
        status: "conflict",
        opId: op.opId,
        serverVersion: this.version,
        conflict: {
          opId: op.opId,
          key: op.key,
          localValue: op.value,
          serverValue: op.key in this.state ? this.state[op.key] : null,
          serverVersion: this.version
        }
      };
    }
    return this.commit(op);
  },

  forceApply: function (op) {
    // Client-wins resolution: applies unconditionally.
    if (this.seenOpIds[op.opId]) {
      return { status: "duplicate", opId: op.opId, serverVersion: this.version };
    }
    return this.commit(op);
  },

  commit: function (op) {
    this.seenOpIds[op.opId] = true;
    applyOpTo(this.state, op);
    this.version += 1;
    this.keyVersion[op.key] = this.version;
    this.opLog.push(op);
    return { status: "accepted", opId: op.opId, serverVersion: this.version };
  },

  snapshot: function () {
    return { state: copyState(this.state), version: this.version };
  }
};

/* ---------------- Clients ---------------- */

function makeClient(id, label) {
  return {
    id: id,
    label: label,
    confirmed: copyState(INITIAL),
    version: 0,
    pending: [],
    conflicts: [],
    seq: 0,

    visible: function () {
      var state = copyState(this.confirmed);
      this.pending.forEach(function (op) { applyOpTo(state, op); });
      return state;
    },

    pendingKeys: function () {
      var keys = {};
      this.pending.forEach(function (op) { keys[op.key] = true; });
      return keys;
    }
  };
}

var clients = { a: makeClient("a", "Client A"), b: makeClient("b", "Client B") };

/* ---------------- DOM helpers ---------------- */

function el(id) { return document.getElementById(id); }

var lagSlider = el("lag-slider");
var lagValue = el("lag-value");
var statusText = el("status-text");
var conflictArea = el("conflict-area");
var flightLane = el("flight-lane");
var flightText = el("flight-text");
var opLogEl = el("op-log");

function lagMs() { return Number(lagSlider.value); }

function setStatus(message) { statusText.textContent = message; }

function describeOp(op) {
  if (op.kind === "increment") return "increment " + op.key + " by " + op.value;
  if (op.kind === "delete") return "delete " + op.key;
  return "set " + op.key + " to " + JSON.stringify(op.value);
}

function stateRows(state, pendingKeys) {
  return KEYS.map(function (key) {
    var mark = pendingKeys && pendingKeys[key]
      ? ' <span class="pending-mark">(pending)</span>' : "";
    var value = key in state ? JSON.stringify(state[key]) : "(absent)";
    return '<span class="row"><span class="key">' + key + ":</span> <strong>" +
      escapeHtml(String(value)) + "</strong>" + mark + "</span>";
  }).join("");
}

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, function (ch) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
  });
}

function render() {
  ["a", "b"].forEach(function (id) {
    var client = clients[id];
    el("state-client-" + id).innerHTML =
      stateRows(client.visible(), client.pendingKeys());
    el("meta-client-" + id).textContent =
      "Confirmed at server version " + client.version + "; " +
      client.pending.length + " pending op" + (client.pending.length === 1 ? "" : "s") +
      (client.conflicts.length ? "; " + client.conflicts.length + " unresolved conflict(s)" : "") + ".";
  });

  el("state-server").innerHTML = stateRows(server.state, null);
  el("meta-server").textContent = "Authoritative state at version " + server.version + ".";

  opLogEl.innerHTML = server.opLog.map(function (op) {
    return "<li>" + escapeHtml(op.clientId.toUpperCase() + ": " + describeOp(op)) + "</li>";
  }).join("") || "<li>No ops accepted yet.</li>";

  renderConflicts();
}

function renderConflicts() {
  conflictArea.innerHTML = "";
  ["a", "b"].forEach(function (id) {
    var client = clients[id];
    client.conflicts.forEach(function (conflict) {
      var banner = document.createElement("div");
      banner.className = "conflict-banner";
      banner.id = "conflict-banner-" + conflict.opId;
      banner.setAttribute("role", "alert");

      var heading = document.createElement("h2");
      heading.textContent = "Conflict on " + client.label + ": key “" + conflict.key + "”";
      banner.appendChild(heading);

      var detail = document.createElement("p");
      detail.textContent =
        client.label + " tried to set " + conflict.key + " to " +
        JSON.stringify(conflict.localValue) + ", but the server already holds " +
        JSON.stringify(conflict.serverValue) + " (changed after " + client.label +
        "’s base version). The optimistic value has been reverted. Choose how to resolve:";
      banner.appendChild(detail);

      var actions = document.createElement("div");
      actions.className = "conflict-actions";

      var serverWins = document.createElement("button");
      serverWins.type = "button";
      serverWins.className = "secondary";
      serverWins.textContent = "Server wins — keep " + JSON.stringify(conflict.serverValue);
      serverWins.setAttribute("data-resolve", "server-wins");
      serverWins.addEventListener("click", function () {
        resolveConflict(client, conflict, "server-wins");
      });

      var clientWins = document.createElement("button");
      clientWins.type = "button";
      clientWins.textContent = "Client wins — force " + JSON.stringify(conflict.localValue);
      clientWins.setAttribute("data-resolve", "client-wins");
      clientWins.addEventListener("click", function () {
        resolveConflict(client, conflict, "client-wins");
      });

      actions.appendChild(serverWins);
      actions.appendChild(clientWins);
      banner.appendChild(actions);
      conflictArea.appendChild(banner);
    });
  });
}

/* ---------------- Packets in flight ---------------- */

var inFlight = 0;

function updateFlightText() {
  flightText.textContent = inFlight === 0
    ? "No packets in flight."
    : inFlight + " packet" + (inFlight === 1 ? "" : "s") + " in flight (one-way lag " +
      lagMs() + " ms).";
}

/*
 * Send a packet across the lane, then run `deliver` after the lag.
 * direction: "to-server" (left→middle / right→middle) or "return".
 * fromClient "a" starts at the left edge, "b" at the right edge.
 */
function sendPacket(label, fromClient, direction, kind, deliver) {
  var lag = lagMs();
  inFlight += 1;
  updateFlightText();

  var packet = document.createElement("span");
  packet.className = "packet" +
    (direction === "return" ? " return" : "") +
    (kind === "conflict" ? " conflict-packet" : "");
  packet.textContent = label;

  var startPct, endPct;
  if (direction === "to-server") {
    startPct = fromClient === "a" ? 2 : 88;
    endPct = 46;
  } else {
    startPct = 46;
    endPct = fromClient === "a" ? 2 : 88;
  }
  packet.style.left = startPct + "%";
  flightLane.appendChild(packet);

  if (!reducedMotion.matches && lag > 0) {
    packet.style.transitionDuration = lag + "ms";
    // Force layout so the transition runs from the start position.
    void packet.offsetWidth;
    packet.style.left = endPct + "%";
  } else {
    packet.style.left = endPct + "%";
  }

  window.setTimeout(function () {
    packet.remove();
    inFlight -= 1;
    updateFlightText();
    deliver();
  }, lag);
}

/* ---------------- Protocol flow ---------------- */

function dropPending(client, opId) {
  client.pending = client.pending.filter(function (op) { return op.opId !== opId; });
}

function otherClient(client) {
  return client.id === "a" ? clients.b : clients.a;
}

function submitOp(client, kind, key, value) {
  client.seq += 1;
  var op = {
    opId: client.id + "-" + client.seq,
    clientId: client.id,
    seq: client.seq,
    kind: kind,
    key: key,
    value: value,
    baseVersion: client.version
  };
  client.pending.push(op);
  render();
  setStatus(client.label + ": " + describeOp(op) +
    " applied optimistically (instant, local). Waiting for the server…");

  sendPacket(client.label + " op", client.id, "to-server", "op", function () {
    deliverToServer(client, op, false);
  });
}

function deliverToServer(client, op, force) {
  var result = force ? server.forceApply(op) : server.apply(op);
  var snap = server.snapshot();
  render();

  if (result.status === "accepted" || result.status === "duplicate") {
    setStatus("Server accepted " + client.label + "’s op (" + describeOp(op) +
      ") at version " + result.serverVersion + ". Acknowledgement in flight…");
    sendPacket("ack → " + client.label, client.id, "return", "ack", function () {
      dropPending(client, op.opId);
      client.confirmed = copyState(snap.state);
      client.version = Math.max(client.version, snap.version);
      render();
      setStatus(client.label + " confirmed at server version " + client.version +
        ". " + otherClient(client).label + " is syncing.");
    });
    var other = otherClient(client);
    sendPacket("sync → " + other.label, other.id, "return", "sync", function () {
      other.confirmed = copyState(snap.state);
      other.version = Math.max(other.version, snap.version);
      render();
      setStatus(other.label + " synced to server version " + other.version +
        (other.pending.length
          ? ", keeping " + other.pending.length + " pending op(s) replayed on top."
          : ". All panels agree."));
    });
  } else {
    // Conflict: no state change on the server; the client reverts that key.
    setStatus("Server rejected " + client.label + "’s op (" + describeOp(op) +
      "): the key changed since base version " + op.baseVersion +
      ". Conflict notice in flight…");
    sendPacket("conflict → " + client.label, client.id, "return", "conflict", function () {
      dropPending(client, op.opId);
      client.confirmed = copyState(snap.state);
      client.version = Math.max(client.version, snap.version);
      client.conflicts.push(result.conflict);
      render();
      setStatus("Conflict on " + client.label + " for key “" + result.conflict.key +
        "”. Optimistic value reverted — choose server wins or client wins in the banner.");
    });
  }
}

function resolveConflict(client, conflict, strategy) {
  client.conflicts = client.conflicts.filter(function (c) { return c.opId !== conflict.opId; });
  if (strategy === "server-wins") {
    render();
    setStatus("Resolved: server wins. " + client.label + " keeps " + conflict.key +
      " = " + JSON.stringify(conflict.serverValue) + ".");
    return;
  }
  // Client wins: fresh op, force-applied by the server after the lag.
  client.seq += 1;
  var op = {
    opId: client.id + "-" + client.seq,
    clientId: client.id,
    seq: client.seq,
    kind: "set",
    key: conflict.key,
    value: conflict.localValue,
    baseVersion: client.version
  };
  client.pending.push(op);
  render();
  setStatus("Resolved: client wins. " + client.label + " force-applies " +
    describeOp(op) + " — packet in flight…");
  sendPacket(client.label + " force", client.id, "to-server", "op", function () {
    deliverToServer(client, op, true);
  });
}

/* ---------------- Wiring ---------------- */

lagSlider.addEventListener("input", function () {
  lagValue.textContent = lagMs() + " ms";
  updateFlightText();
});

document.querySelectorAll(".edit-form").forEach(function (form) {
  var client = clients[form.getAttribute("data-client")];

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var submitter = event.submitter;
    var key = submitter && submitter.getAttribute("data-set");
    if (!key) return;
    var field = form.elements[key];
    submitOp(client, "set", key, field.value);
  });

  form.querySelector("[data-increment]").addEventListener("click", function () {
    submitOp(client, "increment", "count", 1);
  });
});

/* Loading state first, then reveal the simulation. */
render();
window.setTimeout(function () {
  el("loading").hidden = true;
  var app = el("app");
  app.hidden = false;
  app.setAttribute("aria-busy", "false");
  render();
}, 600);
