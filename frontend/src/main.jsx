import React, { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";

const API = "http://127.0.0.1:8000";

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, options);
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return response.json();
}

function formatMoney(minor) {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  }).format(minor / 100);
}

function App() {
  const [health, setHealth] = useState("checking");
  const [requests, setRequests] = useState([]);
  const [approvals, setApprovals] = useState([]);
  const [selectedId, setSelectedId] = useState("");
  const [audit, setAudit] = useState([]);
  const [auditValid, setAuditValid] = useState(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [form, setForm] = useState({
    requester: "u_alice",
    cost_center: "CC-100",
    sku: "LAP-14",
    quantity: 12,
    urgency: "normal",
    justification: "Quarterly equipment refresh",
  });

  const refresh = async () => {
    try {
      const healthData = await api("/health");
      setHealth(healthData.status);
      setApprovals(await api("/approvals"));
      setError("");
    } catch (err) {
      setHealth("offline");
      setError(err.message);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const selectedRequest = useMemo(
    () => requests.find((item) => item.request_id === selectedId),
    [requests, selectedId],
  );

  const submitRequest = async (event) => {
    event.preventDefault();
    setError("");
    setMessage("");
    try {
      const result = await api("/requests", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": `demo-${crypto.randomUUID()}`,
        },
        body: JSON.stringify({
          ...form,
          quantity: Number(form.quantity),
        }),
      });
      setRequests((current) => [result, ...current.filter((item) => item.request_id !== result.request_id)]);
      setSelectedId(result.request_id);
      setMessage(`Request created: ${result.request_id}`);
      await refresh();
    } catch (err) {
      setError(err.message);
    }
  };

  const loadDetails = async (requestId) => {
    setSelectedId(requestId);
    setError("");
    setAudit([]);
    setAuditValid(null);
    try {
      const details = await api(`/requests/${requestId}`);
      setRequests((current) => [details, ...current.filter((item) => item.request_id !== requestId)]);
      setAudit(await api(`/requests/${requestId}/audit`));
      const verification = await api(`/requests/${requestId}/audit/verify`);
      setAuditValid(verification.valid);
    } catch (err) {
      setError(err.message);
    }
  };

  const decide = async (approval, decision) => {
    setError("");
    setMessage("");
    try {
      const params = new URLSearchParams({
        decision,
        approver_id: "u_dir",
        draft_hash: approval.draft_hash,
      });
      if (decision === "reject") {
        params.set("reason", "Rejected after a procurement review");
      }
      await api(`/approvals/${approval.approval_id}/decision?${params}`, { method: "POST" });
      setMessage(`Approval ${decision === "approve" ? "approved" : "rejected"}`);
      await refresh();
      await loadDetails(approval.request_id);
    } catch (err) {
      setError(err.message);
    }
  };

  const cancelRequest = async (requestId) => {
    try {
      await api(`/requests/${requestId}/cancel`, { method: "POST" });
      setMessage("Request cancelled");
      await refresh();
      await loadDetails(requestId);
    } catch (err) {
      setError(err.message);
    }
  };

  const sweep = async () => {
    try {
      const result = await api("/admin/sweep", { method: "POST" });
      setMessage(`Sweep complete: ${result.expired_approvals} approval(s) expired`);
      await refresh();
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <main>
      <header>
        <div>
          <span className="eyebrow">PROCUREMENT CONTROL PLANE</span>
          <h1>P2P Demo Console</h1>
        </div>
        <div className="header-actions">
          <span className={`health ${health}`}>
            <i /> Backend {health}
          </span>
          <button className="secondary" onClick={refresh}>Refresh</button>
          <button className="secondary" onClick={sweep}>Run sweep</button>
        </div>
      </header>

      {(message || error) && (
        <div className={`notice ${error ? "error" : ""}`}>
          {error || message}
        </div>
      )}

      <section className="grid">
        <article className="panel create-panel">
          <div className="panel-heading">
            <div>
              <span className="step">01</span>
              <h2>Create purchase request</h2>
            </div>
          </div>
          <form onSubmit={submitRequest}>
            <label>Requester
              <select value={form.requester} onChange={(e) => setForm({ ...form, requester: e.target.value })}>
                <option value="u_alice">u_alice</option>
              </select>
            </label>
            <label>Cost center
              <select value={form.cost_center} onChange={(e) => setForm({ ...form, cost_center: e.target.value })}>
                <option value="CC-100">CC-100</option>
              </select>
            </label>
            <label>SKU
              <select value={form.sku} onChange={(e) => setForm({ ...form, sku: e.target.value })}>
                <option value="LAP-14">LAP-14 — 14-inch Laptop</option>
                <option value="OFF-PAPER">OFF-PAPER — Office Paper</option>
                <option value="UNKNOWN-SKU">UNKNOWN-SKU — Negative case</option>
              </select>
            </label>
            <label>Quantity
              <input type="number" min="1" max="1000000" value={form.quantity}
                onChange={(e) => setForm({ ...form, quantity: e.target.value })} />
            </label>
            <label>Urgency
              <select value={form.urgency} onChange={(e) => setForm({ ...form, urgency: e.target.value })}>
                <option value="low">Low</option>
                <option value="normal">Normal</option>
                <option value="high">High</option>
                <option value="critical">Critical</option>
              </select>
            </label>
            <label className="wide">Justification
              <textarea value={form.justification}
                onChange={(e) => setForm({ ...form, justification: e.target.value })} />
            </label>
            <button className="primary wide" type="submit">Submit purchase request</button>
          </form>
        </article>

        <article className="panel">
          <div className="panel-heading">
            <div>
              <span className="step">02</span>
              <h2>Approval queue</h2>
            </div>
            <span className="count">{approvals.filter((item) => item.status === "pending").length}</span>
          </div>
          <div className="approval-list">
            {approvals.length === 0 && <p className="empty">No approvals to review.</p>}
            {approvals.map((approval) => (
              <div className="approval" key={approval.approval_id}>
                <div className="approval-top">
                  <div>
                    <strong>{approval.request_id}</strong>
                    <small>Tier {approval.required_tier} required</small>
                  </div>
                  <span className={`status ${approval.status}`}>{approval.status}</span>
                </div>
                <div className="approval-value">
                  <span>Approved ceiling</span>
                  <strong>{formatMoney(approval.approved_total_minor)}</strong>
                </div>
                {approval.status === "pending" && (
                  <div className="approval-actions">
                    <button className="approve" onClick={() => decide(approval, "approve")}>Approve</button>
                    <button className="reject" onClick={() => decide(approval, "reject")}>Reject</button>
                  </div>
                )}
                <button className="text-button" onClick={() => loadDetails(approval.request_id)}>View audit</button>
              </div>
            ))}
          </div>
        </article>
      </section>

      <section className="panel requests-panel">
        <div className="panel-heading">
          <div>
            <span className="step">03</span>
            <h2>Request trace</h2>
          </div>
        </div>
        {requests.length === 0 ? (
          <p className="empty">Submit a request to begin the workflow.</p>
        ) : (
          <div className="trace-layout">
            <div className="request-list">
              {requests.map((request) => (
                <button
                  key={request.request_id}
                  className={selectedId === request.request_id ? "request active" : "request"}
                  onClick={() => loadDetails(request.request_id)}
                >
                  <span>
                    <strong>{request.request_id}</strong>
                    <small>{request.sku} × {request.quantity}</small>
                  </span>
                  <span className={`status ${request.state?.toLowerCase()}`}>{request.state}</span>
                </button>
              ))}
            </div>
            <div className="trace-detail">
              {selectedRequest ? (
                <>
                  <div className="detail-head">
                    <div>
                      <span>Selected request</span>
                      <strong>{selectedRequest.request_id}</strong>
                    </div>
                    {!["COMPLETED", "REJECTED", "CANCELLED", "FAILED", "EXPIRED"].includes(selectedRequest.state) && (
                      <button className="reject" onClick={() => cancelRequest(selectedRequest.request_id)}>Cancel</button>
                    )}
                  </div>
                  <div className="integrity">
                    <span>Audit chain</span>
                    <strong className={auditValid ? "valid" : "invalid"}>
                      {auditValid === null ? "Not verified" : auditValid ? "Verified" : "Invalid"}
                    </strong>
                  </div>
                  <div className="audit-list">
                    {audit.map((entry) => (
                      <div className="audit-entry" key={entry.seq}>
                        <span className="audit-seq">{String(entry.seq).padStart(2, "0")}</span>
                        <div>
                          <strong>{entry.event_type}</strong>
                          <small>
                            {entry.from_state || "START"} → {entry.to_state || "END"} · {entry.actor_type}:{entry.actor_id}
                          </small>
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              ) : (
                <p className="empty">Select a request to inspect its audit trail.</p>
              )}
            </div>
          </div>
        )}
      </section>
    </main>
  );
}

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
