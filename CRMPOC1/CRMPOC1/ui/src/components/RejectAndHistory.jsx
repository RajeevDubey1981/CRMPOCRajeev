import { useState } from "react";

import { api } from "../api/client.js";
import { formatApiError } from "../utils/apiError.js";
import { fmtIST } from "../utils/time.js";

// "History" and "Reject" for one service or installation request. Rejecting closes it for good: the customer is
// mailed and has to register a new one. Only Admin and Service Manager get the Reject button (the server checks too).
const FINISHED = {
  services: ["Closed", "Cancelled", "Service Completed", "Completion Pending Approval", "Payment Requested", "Payment Completed"],
  installations: ["Completed", "Settlement Approved", "Payment Pending", "Cancelled", "Return Approved - Closed"],
};

let reasonsPromise = null;
function loadReasons() {
  reasonsPromise = reasonsPromise || api.get("/api/services/lookup/reject-reasons").then((r) => r.data).catch(() => { reasonsPromise = null; return { allowed: false, reasons: [] }; });
  return reasonsPromise;
}

export default function RejectAndHistory({ kind = "services", id, label, status, rejectedAt, role, onRejected }) {
  const allowed = role === undefined || ["admin", "service_manager"].includes(String(role).toLowerCase().replace(/\s+/g, "_"));
  const [view, setView] = useState(null); // "history" | "reject"
  const [audit, setAudit] = useState(null);
  const [reasons, setReasons] = useState([]);
  const [form, setForm] = useState({ reason: "", remarks: "", customer_text: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const canReject = allowed && !rejectedAt && !FINISHED[kind].includes(status);

  async function openHistory() {
    setView("history");
    setAudit(null);
    setError("");
    try {
      setAudit((await api.get(`/api/${kind}/${id}/audit`)).data);
    } catch (e) {
      setError(formatApiError(e, "Could not load the history"));
    }
  }

  async function openReject() {
    setForm({ reason: "", remarks: "", customer_text: "" });
    setError("");
    setView("reject");
    const data = await loadReasons();
    setReasons(data.reasons);
  }

  async function submit() {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/${kind}/${id}/reject`, form);
      setView(null);
      onRejected?.();
    } catch (e) {
      setError(formatApiError(e, "Could not reject"));
    } finally {
      setBusy(false);
    }
  }

  const ready = form.reason && form.remarks.trim().length >= 10 && (form.reason !== "other" || form.customer_text.trim().length >= 10);
  const picked = reasons.find((r) => r.code === form.reason);

  return (
    <span className="inline-flex flex-wrap gap-2">
      <button type="button" onClick={openHistory} className="rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50">History</button>
      {canReject && (
        <button type="button" onClick={openReject} className="rounded-md border border-rose-600 bg-white px-3 py-2 text-sm font-semibold text-rose-700 hover:bg-rose-50">Reject</button>
      )}
      {rejectedAt && <span className="rounded-md bg-rose-100 px-3 py-2 text-sm font-semibold text-rose-700">Rejected and closed</span>}

      {view && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-auto bg-slate-900/60 p-4 text-left">
          <div className="w-full max-w-2xl rounded-xl bg-white p-5 text-sm text-slate-800 shadow-xl" role="dialog" aria-modal="true">
            {view === "history" && (
              <>
                <h2 className="text-base font-bold">Complete audit history</h2>
                {audit && (
                  <div className="text-slate-600">
                    <span className="font-mono">{audit.request_no}</span>
                    {audit.complaint_no && <> · <span className="font-mono">{audit.complaint_no}</span></>} · {audit.customer_name} · {audit.status}
                  </div>
                )}
                {audit?.earlier_rejected?.length > 0 && (
                  <div className="mt-2 rounded-md bg-amber-50 px-3 py-2 text-amber-900">
                    Earlier rejected requests from this mobile: {audit.earlier_rejected.map((r) => r.request_no).join(", ")}
                  </div>
                )}
                {!audit && !error && <p className="mt-3 text-slate-500">Loading…</p>}
                <ul className="mt-3 border-l-2 border-slate-200 pl-4">
                  {audit?.entries.map((e, i) => (
                    <li key={i} className="pb-3">
                      <div className="font-semibold">{e.action}</div>
                      <div className="text-xs text-slate-500">
                        {e.at ? fmtIST(e.at, "String") : ""} · {e.by}{e.role ? ` (${e.role})` : ""} · {e.source} {e.ref}
                      </div>
                      <div>
                        {e.new_status && <span className="mr-2 rounded-full bg-slate-100 px-2 py-0.5 text-xs">{e.old_status && e.old_status !== e.new_status ? `${e.old_status} → ${e.new_status}` : e.new_status}</span>}
                        {e.remarks}
                      </div>
                    </li>
                  ))}
                </ul>
              </>
            )}
            {view === "reject" && (
              <>
                <h2 className="text-base font-bold">Reject {label}</h2>
                <label className="mt-3 block text-xs font-semibold">Reason</label>
                <select value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2">
                  <option value="">Choose a reason</option>
                  {reasons.map((r) => <option key={r.code} value={r.code}>{r.label}</option>)}
                </select>
                {form.reason === "other" && (
                  <>
                    <label className="mt-3 block text-xs font-semibold">Sentence the customer will read</label>
                    <input value={form.customer_text} onChange={(e) => setForm({ ...form, customer_text: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2" />
                  </>
                )}
                {picked?.customer_text && <p className="mt-1 text-xs text-slate-500">The customer reads: “{picked.customer_text}”</p>}
                <label className="mt-3 block text-xs font-semibold">Internal remarks (at least 10 characters, not sent to the customer)</label>
                <textarea rows={3} value={form.remarks} onChange={(e) => setForm({ ...form, remarks: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2" />
                <p className="mt-2 text-xs text-slate-500">This closes the request for good. The customer is mailed and has to register a new request.</p>
              </>
            )}
            {error && <div className="mt-2 rounded-md bg-rose-50 px-3 py-2 text-rose-700">{error}</div>}
            <div className="mt-3 flex gap-2">
              {view === "reject" && (
                <button type="button" disabled={!ready || busy} onClick={submit} className="rounded-md bg-rose-600 px-4 py-2 font-semibold text-white disabled:opacity-50">
                  {busy ? "Rejecting…" : "Reject request"}
                </button>
              )}
              <button type="button" onClick={() => setView(null)} className="rounded-md border border-slate-300 px-4 py-2">Close</button>
            </div>
          </div>
        </div>
      )}
    </span>
  );
}
