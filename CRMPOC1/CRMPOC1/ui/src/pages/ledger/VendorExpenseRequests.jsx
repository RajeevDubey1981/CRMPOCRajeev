import { useEffect, useState } from "react";

import { vendorExpenseRequestsApi } from "../../api/vendorExpenseRequests.js";
import ExpenseRequestDetail, { StageBadge, fmtMoney } from "../../components/ledger/ExpenseRequestDetail.jsx";
import { fmtIST } from "../../utils/time.js";

// Sub Admin, Accounts, Audit and Admin: the vendor expense requests waiting for you, and all of them.
export default function VendorExpenseRequests() {
  const [tab, setTab] = useState("mine");
  const [data, setData] = useState({ items: [], waiting_for_me: 0 });
  const [detailId, setDetailId] = useState(null);
  const [err, setErr] = useState("");

  function load() {
    vendorExpenseRequestsApi.list(tab === "mine" ? { queue: true } : {}).then(setData).catch((e) => setErr(e.response?.data?.detail || "Could not load the requests"));
  }
  useEffect(() => { setErr(""); load(); }, [tab]);

  return (
    <div className="space-y-3">
      <div>
        <h1 className="text-lg font-semibold text-slate-800">Vendor expense requests</h1>
        <p className="text-sm text-slate-500">Extra expenses vendors raised on their orders. Sub Admin, Accounts, Audit and Admin approve in turn; the Admin's approval posts to the vendor ledger.</p>
      </div>
      <div className="flex gap-2">
        <button type="button" onClick={() => setTab("mine")} className={`rounded-full px-4 py-1.5 text-sm font-semibold ${tab === "mine" ? "bg-brand-600 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>Waiting for me{data.waiting_for_me ? ` (${data.waiting_for_me})` : ""}</button>
        <button type="button" onClick={() => setTab("all")} className={`rounded-full px-4 py-1.5 text-sm font-semibold ${tab === "all" ? "bg-brand-600 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>All requests</button>
      </div>
      {err && <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
      <div className="overflow-x-auto rounded-lg bg-white shadow-sm">
        <table className="min-w-full text-sm">
          <thead className="bg-slate-100 text-left text-slate-600">
            <tr><th className="px-3 py-2">Request</th><th className="px-3 py-2">Raised</th><th className="px-3 py-2">Vendor</th><th className="px-3 py-2">Order</th><th className="px-3 py-2">Kind</th><th className="px-3 py-2 text-right">Amount</th><th className="px-3 py-2">Where it is</th></tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {data.items.length === 0 && <tr><td colSpan={7} className="px-3 py-8 text-center text-slate-500">{tab === "mine" ? "Nothing is waiting for you." : "No requests yet."}</td></tr>}
            {data.items.map((r) => (
              <tr key={r.id} className="cursor-pointer hover:bg-slate-50" onClick={() => setDetailId(r.id)}>
                <td className="px-3 py-2 font-mono text-xs">{r.ref}</td>
                <td className="px-3 py-2 text-xs">{r.created_at ? fmtIST(r.created_at, "String") : ""}</td>
                <td className="px-3 py-2">{r.vendor_name}</td>
                <td className="px-3 py-2">{r.order_no}</td>
                <td className="px-3 py-2">{r.kind}</td>
                <td className="px-3 py-2 text-right font-mono">{fmtMoney(r.amount)}</td>
                <td className="px-3 py-2"><StageBadge row={r} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {detailId && <ExpenseRequestDetail id={detailId} onClose={() => setDetailId(null)} onChanged={load} />}
    </div>
  );
}
