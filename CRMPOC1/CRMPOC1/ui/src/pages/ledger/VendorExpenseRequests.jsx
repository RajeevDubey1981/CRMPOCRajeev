import { useEffect, useState } from "react";

import { accountLedgerApi } from "../../api/accountLedger.js";
import { vendorExpenseRequestsApi } from "../../api/vendorExpenseRequests.js";
import ExpenseRequestDetail, { StageBadge, fmtMoney } from "../../components/ledger/ExpenseRequestDetail.jsx";
import { useAuth } from "../../auth/AuthContext.jsx";
import { roleKey } from "../../utils/roles.js";
import { fmtIST } from "../../utils/time.js";

function Tile({ label, value, sub, tone }) {
  return (
    <div className={`rounded-lg border-t-4 bg-white p-3 shadow-sm ${tone.border}`}>
      <div className="text-[11px] font-bold uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`text-xl font-bold ${tone.text}`}>{value}</div>
      <div className="text-[11px] text-slate-500">{sub}</div>
    </div>
  );
}
const TONES = {
  slate: { border: "border-slate-500", text: "text-slate-700" },
  amber: { border: "border-amber-500", text: "text-amber-700" },
  green: { border: "border-emerald-500", text: "text-emerald-700" },
  red: { border: "border-red-500", text: "text-red-700" },
  blue: { border: "border-blue-500", text: "text-blue-700" },
  violet: { border: "border-violet-500", text: "text-violet-700" },
};
const sum = (rows, pred) => rows.filter(pred).reduce((a, r) => a + Number(r.amount || 0), 0);
const WHO = { sales: "Sales", service_team: "Service team", service_manager: "Service Manager" };

/** Extra delivery / other expenses raised from the INDcool side: a Sub Admin or the Admin approves them before the vendor sees them. */
function ExtraExpenses({ canReview }) {
  const [rows, setRows] = useState([]);
  const [tab, setTab] = useState("All");
  const [note, setNote] = useState({});
  const [err, setErr] = useState("");

  function load() {
    accountLedgerApi.listVendorExpenses({}).then(setRows).catch((e) => setErr(e.response?.data?.detail || "Could not load"));
  }
  useEffect(load, []);

  async function review(r, decision) {
    setErr("");
    try {
      await accountLedgerApi.reviewVendorExpense(r.id, { decision, note: note[r.id] || "" });
      load();
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not save your decision");
    }
  }

  const reraised = (r) => r.status === "Rejected" && r.reraised_as_id;
  const isAwaiting = (r) => r.status === "Awaiting Approval" || r.status === "Pending";
  const groups = {
    All: () => true,
    Approved: (r) => r.status === "Approved",
    Awaiting: isAwaiting,
    Rejected: (r) => r.status === "Rejected" && !r.reraised_as_id,
    "Re-raised": reraised,
  };
  const shown = rows.filter(groups[tab]);
  return (
    <section className="space-y-3 rounded-lg bg-white p-4 shadow-sm">
      <div>
        <h2 className="text-base font-semibold text-slate-800">Extra delivery / other expenses</h2>
        <p className="text-sm text-slate-500">Raised by Sales, Service Manager or the Service team. A Sub Admin or the Admin approves each one before it goes to the vendor.</p>
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Tile label="Total raised" value={fmtMoney(sum(rows, () => true))} sub={`${rows.length} requests`} tone={TONES.slate} />
        <Tile label="Approved" value={fmtMoney(sum(rows, groups.Approved))} sub={`${rows.filter(groups.Approved).length} req`} tone={TONES.green} />
        <Tile label="Awaiting" value={fmtMoney(sum(rows, isAwaiting))} sub={`${rows.filter(isAwaiting).length} req`} tone={TONES.blue} />
        <Tile label="Rejected" value={fmtMoney(sum(rows, groups.Rejected))} sub={`${rows.filter(groups.Rejected).length} req`} tone={TONES.red} />
        <Tile label="Re-raised" value={fmtMoney(sum(rows, reraised))} sub={`${rows.filter(reraised).length} req`} tone={TONES.violet} />
      </div>
      <div className="flex flex-wrap gap-2">
        {Object.keys(groups).map((k) => (
          <button key={k} type="button" onClick={() => setTab(k)} className={`rounded-full px-3 py-1 text-xs font-semibold ${tab === k ? "bg-slate-800 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>{k}</button>
        ))}
      </div>
      {err && <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
      <div className="overflow-x-auto">
        <table className="min-w-full text-sm">
          <thead className="bg-slate-100 text-left text-slate-600">
            <tr><th className="px-3 py-2">Request</th><th className="px-3 py-2">Raised</th><th className="px-3 py-2">Vendor</th><th className="px-3 py-2">By</th><th className="px-3 py-2">Order</th><th className="px-3 py-2 text-right">Amount</th><th className="px-3 py-2">Where it is</th><th className="px-3 py-2">Reason</th><th className="px-3 py-2" /></tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {shown.length === 0 && <tr><td colSpan={9} className="px-3 py-6 text-center text-slate-500">Nothing here.</td></tr>}
            {shown.map((r) => (
              <tr key={r.id}>
                <td className="px-3 py-2 font-mono text-xs">{r.ref}{r.reraised_from_id ? <div className="text-[10px] text-violet-700">raised again{r.reraise_amended ? " (amended)" : ""}</div> : null}</td>
                <td className="px-3 py-2 text-xs">{r.created_at ? fmtIST(r.created_at, "Date") : ""}</td>
                <td className="px-3 py-2">{r.vendor_name}</td>
                <td className="px-3 py-2 text-xs">{r.raised_by_name || WHO[r.raised_by_type] || r.raised_by_type}<div className="text-[10px] text-slate-500">{WHO[r.raised_by_type]}</div></td>
                <td className="px-3 py-2">{r.order_no}</td>
                <td className="px-3 py-2 text-right font-mono">{fmtMoney(r.amount)}</td>
                <td className="px-3 py-2 text-xs">{r.reraised_as_id ? "Raised again" : r.where}{r.review_note || r.decision_note ? <div className="text-slate-500">{r.review_note || r.decision_note}</div> : null}</td>
                <td className="px-3 py-2 text-xs">{r.reason}</td>
                <td className="px-3 py-2">
                  {canReview && r.status === "Awaiting Approval" && (
                    <div className="flex flex-col gap-1">
                      <input value={note[r.id] || ""} onChange={(e) => setNote({ ...note, [r.id]: e.target.value })} placeholder="Note (needed to reject)" className="rounded border border-slate-300 px-2 py-1 text-xs" />
                      <div className="flex gap-1">
                        <button type="button" onClick={() => review(r, "Approved")} className="rounded bg-emerald-600 px-2 py-1 text-xs font-semibold text-white">Approve, send to vendor</button>
                        <button type="button" onClick={() => review(r, "Rejected")} className="rounded border border-rose-500 px-2 py-1 text-xs font-semibold text-rose-700">Reject</button>
                      </div>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// Sub Admin, Accounts and Admin: vendor-raised expenses waiting for you, all of them, and the extra delivery / other expenses.
export default function VendorExpenseRequests() {
  const { user } = useAuth();
  const key = roleKey(user?.role);
  const [tab, setTab] = useState("mine");
  const [data, setData] = useState({ items: [], waiting_for_me: 0 });
  const [all, setAll] = useState([]);
  const [detailId, setDetailId] = useState(null);
  const [err, setErr] = useState("");

  function load() {
    vendorExpenseRequestsApi.list(tab === "mine" ? { queue: true } : {}).then(setData).catch((e) => setErr(e.response?.data?.detail || "Could not load the requests"));
    vendorExpenseRequestsApi.list({}).then((d) => setAll(d.items || [])).catch(() => {});
  }
  useEffect(() => { setErr(""); load(); }, [tab]);

  const pending = (r) => r.status === "Pending";
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-slate-800">Vendor expenses</h1>
        <p className="text-sm text-slate-500">Expenses vendors raised on their orders (Sub Admin, Accounts and Admin approve in turn; the Admin's approval posts to the vendor ledger), and extra delivery / other expenses raised from our side.</p>
      </div>

      <section className="space-y-3 rounded-lg bg-white p-4 shadow-sm">
        <h2 className="text-base font-semibold text-slate-800">Vendor expense (raised by the vendor)</h2>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Tile label="Total raised" value={fmtMoney(sum(all, () => true))} sub={`${all.length} requests`} tone={TONES.slate} />
          <Tile label="Total pending" value={fmtMoney(sum(all, pending))} sub={`${all.filter(pending).length} with an approver`} tone={TONES.amber} />
          <Tile label="Total approved" value={fmtMoney(sum(all, (r) => r.status === "Posted"))} sub="posted to the ledger" tone={TONES.green} />
          <Tile label="Total rejected" value={fmtMoney(sum(all, (r) => r.status === "Rejected"))} sub={`${all.filter((r) => r.status === "Rejected").length} closed`} tone={TONES.red} />
        </div>
        <div className="flex gap-2">
          <button type="button" onClick={() => setTab("mine")} className={`rounded-full px-4 py-1.5 text-sm font-semibold ${tab === "mine" ? "bg-brand-600 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>Waiting for me{data.waiting_for_me ? ` (${data.waiting_for_me})` : ""}</button>
          <button type="button" onClick={() => setTab("all")} className={`rounded-full px-4 py-1.5 text-sm font-semibold ${tab === "all" ? "bg-brand-600 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>All requests</button>
        </div>
        {err && <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
        <div className="overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-100 text-left text-slate-600">
              <tr><th className="px-3 py-2">Request</th><th className="px-3 py-2">Raised date</th><th className="px-3 py-2">Vendor</th><th className="px-3 py-2">Order</th><th className="px-3 py-2">Kind</th><th className="px-3 py-2 text-right">Amount</th><th className="px-3 py-2">Where it is</th><th className="px-3 py-2">Approved on</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.items.length === 0 && <tr><td colSpan={8} className="px-3 py-8 text-center text-slate-500">{tab === "mine" ? "Nothing is waiting for you." : "No requests yet."}</td></tr>}
              {data.items.map((r) => (
                <tr key={r.id} className="cursor-pointer hover:bg-slate-50" onClick={() => setDetailId(r.id)}>
                  <td className="px-3 py-2 font-mono text-xs">{r.ref}</td>
                  <td className="px-3 py-2 text-xs">{r.created_at ? fmtIST(r.created_at, "Date") : ""}</td>
                  <td className="px-3 py-2">{r.vendor_name}</td>
                  <td className="px-3 py-2">{r.order_no}</td>
                  <td className="px-3 py-2">{r.kind}</td>
                  <td className="px-3 py-2 text-right font-mono">{fmtMoney(r.amount)}</td>
                  <td className="px-3 py-2"><StageBadge row={r} /></td>
                  <td className="px-3 py-2 text-xs">{r.status === "Posted" && r.closed_at ? fmtIST(r.closed_at, "Date") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <ExtraExpenses canReview={key === "sub_admin" || key === "admin"} />
      {detailId && <ExpenseRequestDetail id={detailId} onClose={() => setDetailId(null)} onChanged={load} />}
    </div>
  );
}
