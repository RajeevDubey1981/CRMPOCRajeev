import { useEffect, useState } from "react";

import { ordersApi } from "../../api/orders.js";
import { NewMark, useNewFeatureMark } from "../../hooks/useNewFeatureMark.jsx";
import { vendorExpenseRequestsApi } from "../../api/vendorExpenseRequests.js";
import ExpenseRequestDetail, { StageBadge, fmtMoney } from "../ledger/ExpenseRequestDetail.jsx";

const KINDS = ["Freight / transport", "Installation", "Repair / spares", "Other"];

/** On the vendor's dashboard: raise an extra expense on one of their own orders (Sub Admin, Accounts, Audit and
 * Admin approve it in turn; the Admin's approval posts it to the vendor ledger), and see where each request is. */
export default function VendorExpenseRequestsPanel() {
  const [rows, setRows] = useState([]);
  const [open, setOpen] = useState(false);
  const [detailId, setDetailId] = useState(null);
  const [orders, setOrders] = useState([]);
  const [form, setForm] = useState({ order_id: "", kind: KINDS[0], amount: "", reason: "" });
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [isNew, dismissNew] = useNewFeatureMark("expense_approval");

  function load() {
    vendorExpenseRequestsApi.list().then((d) => setRows(d.items || [])).catch(() => {});
  }
  useEffect(load, []);

  function openForm() {
    setErr("");
    setForm({ order_id: "", kind: KINDS[0], amount: "", reason: "" });
    setFile(null);
    setOpen(true);
    ordersApi.list({ per_page: 200 }).then((d) => setOrders(d.items || [])).catch(() => setOrders([]));
  }

  async function submit(e) {
    e.preventDefault();
    setErr("");
    if (!form.order_id) return setErr("Choose the order");
    if (!(Number(form.amount) > 0)) return setErr("Enter the amount");
    if (form.reason.trim().length < 5) return setErr("Say what the money was spent on (at least 5 letters)");
    if (!file) return setErr("Attach the bill or proof");
    setBusy(true);
    try {
      await vendorExpenseRequestsApi.raise({ ...form, order_id: Number(form.order_id), amount: Number(form.amount) }, file);
      setOpen(false);
      load();
    } catch (error) {
      setErr(error.response?.data?.detail || "Could not raise the request");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-lg bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-800">Expense approvals</h2>
          <p className="text-xs text-slate-500">Raise an extra expense on one of your orders. Sub Admin, Accounts, Audit and Admin approve it, then it is posted to your ledger.</p>
        </div>
        <button type="button" onClick={openForm} className="rounded-md bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700">Raise expense approval{isNew && <NewMark />}</button>
      </div>
      {isNew && (
        <div className="mt-3 flex items-center justify-between gap-3 rounded-md border border-blue-200 border-l-4 border-l-blue-600 bg-blue-50 px-3 py-2 text-sm">
          <span><b>New:</b> you can now raise an extra expense on an order. Sub Admin, Accounts, Audit and Admin approve it, then it is posted to your ledger.</span>
          <button type="button" onClick={dismissNew} className="whitespace-nowrap font-bold text-blue-800">Got it</button>
        </div>
      )}

      {rows.length > 0 && (
        <div className="mt-3 overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-100 text-left text-slate-600">
              <tr><th className="px-3 py-2">Request</th><th className="px-3 py-2">Order</th><th className="px-3 py-2">Kind</th><th className="px-3 py-2 text-right">Amount</th><th className="px-3 py-2">Where it is</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.map((r) => (
                <tr key={r.id} className="cursor-pointer hover:bg-slate-50" onClick={() => setDetailId(r.id)}>
                  <td className="px-3 py-2 font-mono text-xs">{r.ref}</td>
                  <td className="px-3 py-2">{r.order_no}</td>
                  <td className="px-3 py-2">{r.kind}</td>
                  <td className="px-3 py-2 text-right font-mono">{fmtMoney(r.amount)}</td>
                  <td className="px-3 py-2"><StageBadge row={r} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {open && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-auto bg-slate-900/60 p-4">
          <form onSubmit={submit} className="w-full max-w-lg rounded-xl bg-white p-5 text-sm shadow-xl">
            <h3 className="text-base font-bold text-slate-800">Raise expense approval</h3>
            {err && <div className="mt-2 rounded-md bg-rose-50 px-3 py-2 text-rose-700">{err}</div>}
            <label className="mt-3 block text-xs font-semibold text-slate-600">Order</label>
            <select value={form.order_id} onChange={(e) => setForm({ ...form, order_id: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2">
              <option value="">Choose the order</option>
              {orders.map((o) => <option key={o.id} value={o.id}>{o.order_no || `Order ${o.id}`} · {o.customer_name || ""}</option>)}
            </select>
            <label className="mt-3 block text-xs font-semibold text-slate-600">Kind of expense</label>
            <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2">
              {KINDS.map((k) => <option key={k}>{k}</option>)}
            </select>
            <label className="mt-3 block text-xs font-semibold text-slate-600">Amount (₹)</label>
            <input type="number" min="1" step="0.01" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2" />
            <label className="mt-3 block text-xs font-semibold text-slate-600">Why (what the money was spent on)</label>
            <textarea rows={2} value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} className="w-full rounded-md border border-slate-300 px-3 py-2" />
            <label className="mt-3 block text-xs font-semibold text-slate-600">Bill or proof (photo or PDF)</label>
            <input type="file" accept="image/*,application/pdf" onChange={(e) => setFile(e.target.files?.[0] || null)} className="w-full text-sm" />
            <p className="mt-2 text-xs text-slate-500">Nothing is added to your ledger until all four approvers have approved it.</p>
            <div className="mt-4 flex gap-2">
              <button type="submit" disabled={busy} className="rounded-md bg-brand-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{busy ? "Sending…" : "Raise request"}</button>
              <button type="button" onClick={() => setOpen(false)} className="rounded-md border border-slate-300 px-4 py-2">Cancel</button>
            </div>
          </form>
        </div>
      )}

      {detailId && <ExpenseRequestDetail id={detailId} onClose={() => setDetailId(null)} onChanged={load} />}
    </section>
  );
}
