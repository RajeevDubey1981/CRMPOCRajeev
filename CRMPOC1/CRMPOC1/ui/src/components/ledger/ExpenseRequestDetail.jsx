import { useEffect, useState } from "react";

import { vendorExpenseRequestsApi } from "../../api/vendorExpenseRequests.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { roleKey } from "../../utils/roles.js";
import { fmtIST } from "../../utils/time.js";

const STAGES = ["Sub Admin", "Accounts", "Admin"]; // Audit no longer approves these
const shown = (stage) => (stage >= 3 ? 2 : stage); // stage 2 (Audit) is skipped
const STAGE_KEYS = ["sub_admin", "accounts", "audit", "admin"];

export function fmtMoney(n) {
  return `₹${Number(n || 0).toLocaleString("en-IN")}`;
}

export function StageBadge({ row }) {
  const tone = row.status === "Posted" ? "bg-emerald-100 text-emerald-700" : row.status === "Rejected" ? "bg-rose-100 text-rose-700" : "bg-amber-100 text-amber-800";
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-bold ${tone}`}>{row.where}</span>;
}

function fileUrl(path) {
  if (!path) return null;
  if (/^https?:\/\//i.test(path)) return path;
  return new URL(path.startsWith("/") ? path : `/${path}`, import.meta.env.VITE_API_BASE_URL || window.location.origin).toString();
}

/** One request: the four stages, who did what, the bill, and (for the approver whose turn it is) Approve and Reject. */
export default function ExpenseRequestDetail({ id, onClose, onChanged }) {
  const { user } = useAuth();
  const key = roleKey(user?.role);
  const [r, setR] = useState(null);
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  function load() {
    vendorExpenseRequestsApi.get(id).then(setR).catch((e) => setErr(e.response?.data?.detail || "Could not load the request"));
  }
  useEffect(load, [id]);

  const myTurn = r && r.status === "Pending" && STAGE_KEYS[r.stage] === key;

  async function decide(kind) {
    setBusy(true);
    setErr("");
    try {
      setR(kind === "approve" ? await vendorExpenseRequestsApi.approve(id, note) : await vendorExpenseRequestsApi.reject(id, note));
      setNote("");
      onChanged?.();
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not save your decision");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-auto bg-slate-900/60 p-4">
      <div className="w-full max-w-2xl rounded-xl bg-white p-5 text-sm text-slate-800 shadow-xl" role="dialog" aria-modal="true">
        {!r && !err && <p className="text-slate-500">Loading…</p>}
        {err && <div className="mb-2 rounded-md bg-rose-50 px-3 py-2 text-rose-700">{err}</div>}
        {r && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-bold">{r.ref} <span className="font-normal text-slate-500">· {r.vendor_name}</span></h2>
              <StageBadge row={r} />
            </div>
            <div className="mt-1 text-slate-600">Order <b>{r.order_no}</b> · {r.kind} · <b>{fmtMoney(r.amount)}</b></div>
            <p className="mt-1">{r.reason}</p>
            {r.proof_path && <a href={fileUrl(r.proof_path)} target="_blank" rel="noreferrer" className="text-brand-600 hover:underline">Open the bill or proof</a>}

            <div className="mt-3 grid grid-cols-3 gap-1">
              {STAGES.map((label, i) => {
                const cur = shown(r.stage);
                const done = r.status === "Posted" || i < cur;
                const now = r.status === "Pending" && i === cur;
                const rej = r.status === "Rejected" && i === cur;
                return (
                  <div key={label} className={`border-t-4 px-2 py-2 text-center text-xs ${rej ? "border-rose-500 bg-rose-50" : done ? "border-emerald-500 bg-emerald-50" : now ? "border-blue-500 bg-blue-50" : "border-slate-200 bg-slate-50"}`}>
                    <b className="block text-sm">{label}</b>
                    {rej ? "rejected" : done ? "approved" : now ? "waiting" : "not yet"}
                  </div>
                );
              })}
            </div>

            <ul className="mt-3 border-l-2 border-slate-200 pl-4">
              {(r.steps || []).map((s, i) => (
                <li key={i} className="pb-2">
                  <div className="font-semibold capitalize">{s.action}{s.stage_label && s.action !== "raised" ? ` · ${s.stage_label}` : ""}</div>
                  <div className="text-xs text-slate-500">{s.at ? fmtIST(s.at, "String") : ""} · {s.by}</div>
                  {s.note && <div>{s.note}</div>}
                </li>
              ))}
            </ul>

            {myTurn && (
              <div className="mt-2 rounded-md border border-slate-200 p-3">
                <label className="block text-xs font-semibold text-slate-600">Note (needed to reject)</label>
                <input value={note} onChange={(e) => setNote(e.target.value)} className="w-full rounded-md border border-slate-300 px-3 py-2" />
                <div className="mt-2 flex gap-2">
                  <button type="button" disabled={busy} onClick={() => decide("approve")} className="rounded-md bg-emerald-600 px-4 py-2 font-semibold text-white disabled:opacity-50">
                    {r.stage === 3 ? "Approve and post to the ledger" : "Approve"}
                  </button>
                  <button type="button" disabled={busy || note.trim().length < 5} onClick={() => decide("reject")} className="rounded-md border border-rose-500 px-4 py-2 font-semibold text-rose-700 disabled:opacity-50">Reject</button>
                </div>
                <p className="mt-1 text-xs text-slate-500">The amount cannot be changed here. To change it, reject and ask the vendor to raise it again.</p>
              </div>
            )}
          </>
        )}
        <div className="mt-3"><button type="button" onClick={onClose} className="rounded-md border border-slate-300 px-4 py-2">Close</button></div>
      </div>
    </div>
  );
}
