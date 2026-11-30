import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { salesApi } from "../../api/sales.js";
import { btn, errText, fieldClass, fmtDate, fmtDateTime } from "./salesUi.jsx";

const rupees = (n) => `Rs ${Number(n || 0).toLocaleString("en-IN")}`;
const STATUS_CLS = { recorded: "bg-amber-100 text-amber-800", verified: "bg-emerald-100 text-emerald-800", rejected: "bg-rose-100 text-rose-800" };
const EVENT = { receipt: "Application received", briefing: "Briefing booked" };

// Money, stock and the Dealer Master record of one Army Appliance Store application.
export default function ArmyStoreMoney({ lead, perms, reload }) {
  const a = lead.application;
  const [m, setM] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [form, setForm] = useState({ kind: "security", amount: "", received_on: new Date().toISOString().slice(0, 10), mode: "Bank transfer", reference: "", receipt_no: "", invoice_no: "" });
  const [stockRef, setStockRef] = useState("");
  const [refund, setRefund] = useState({ id: null, amount: "", ref: "" });
  const [rejecting, setRejecting] = useState({ id: null, reason: "" });
  const [dealer, setDealer] = useState(null);

  const load = () => salesApi.armyMoney(lead.id).then(setM).catch((e) => setMsg(errText(e)));
  useEffect(() => { load(); }, [lead.id, a.stage]); // eslint-disable-line react-hooks/exhaustive-deps

  async function run(fn, ok) {
    setBusy(true); setMsg("");
    try { const r = await fn(); if (r && r.payments) setM(r); else await load(); setMsg(ok); reload?.(); return r; } catch (e) { setMsg(errText(e)); } finally { setBusy(false); }
  }
  if (!m) return null;
  const showMoney = ["agreement", "payment", "live"].includes(a.stage) || m.payments.length > 0;
  const recorded = (kind) => m.payments.some((p) => p.kind === kind && p.status !== "rejected");

  return (
    <div className="mt-3 rounded-lg border border-slate-200 p-3">
      {showMoney && (
        <>
          <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Money and stock</div>
          <p className="mt-1 text-xs text-slate-500">Refundable security {rupees(m.need_security)} and opening stock {rupees(m.need_stock)}, recorded apart. Finance verifies each one (never the person who recorded it).</p>
          <table className="mt-2 min-w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500"><tr><th className="py-1 pr-2">For</th><th className="pr-2">Amount</th><th className="pr-2">Received</th><th className="pr-2">Receipt / invoice</th><th className="pr-2">Status</th><th /></tr></thead>
            <tbody className="divide-y divide-slate-100">
              {m.payments.map((p) => (
                <tr key={p.id} className={p.status === "rejected" ? "opacity-60" : ""}>
                  <td className="py-1.5 pr-2 font-medium">{p.kind === "security" ? "Security" : "Opening stock"}</td>
                  <td className="pr-2">{rupees(p.amount)}</td>
                  <td className="pr-2">{fmtDate(p.received_on)}<div className="text-[11px] text-slate-400">{p.mode} {p.reference}</div></td>
                  <td className="pr-2">{p.receipt_no}{p.invoice_no ? ` / ${p.invoice_no}` : ""}<div className="text-[11px] text-slate-400">by {p.recorded_by}</div></td>
                  <td className="pr-2">
                    <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${STATUS_CLS[p.status]}`}>{p.status}</span>
                    {p.verified_by && <div className="text-[11px] text-slate-400">{p.verified_by}</div>}
                    {p.reject_reason && <div className="text-[11px] text-rose-600">{p.reject_reason}</div>}
                    {p.refunded_at && <div className="text-[11px] text-slate-600">Refunded {rupees(p.refund_amount)} ({p.refund_ref})</div>}
                  </td>
                  <td className="whitespace-nowrap text-right">
                    {perms.finance && p.status === "recorded" && (
                      <>
                        <button type="button" className={btn.go} disabled={busy} onClick={() => run(() => salesApi.armyVerify(p.id), "Verified")}>Verify</button>{" "}
                        <button type="button" className={btn.plain} disabled={busy} onClick={() => setRejecting({ id: p.id, reason: "" })}>Reject</button>
                      </>
                    )}
                    {perms.finance && p.kind === "security" && p.status === "verified" && !p.refunded_at && <button type="button" className={btn.plain} onClick={() => setRefund({ id: p.id, amount: String(p.amount), ref: "" })}>Refund</button>}
                  </td>
                </tr>
              ))}
              {m.payments.length === 0 && <tr><td colSpan={6} className="py-2 text-slate-500">No payment recorded yet.</td></tr>}
            </tbody>
          </table>
          {rejecting.id && (
            <div className="mt-2 flex flex-wrap items-center gap-2"><input className={`${fieldClass} !w-72`} placeholder="Reason (required)" value={rejecting.reason} onChange={(e) => setRejecting({ ...rejecting, reason: e.target.value })} />
              <button type="button" className={btn.danger} disabled={busy} onClick={() => run(() => salesApi.armyReject(rejecting.id, rejecting.reason), "Rejected").then(() => setRejecting({ id: null, reason: "" }))}>Reject payment</button>
              <button type="button" className={btn.plain} onClick={() => setRejecting({ id: null, reason: "" })}>Cancel</button></div>
          )}
          {refund.id && (
            <div className="mt-2 flex flex-wrap items-center gap-2"><input className={`${fieldClass} !w-32`} placeholder="Amount" value={refund.amount} onChange={(e) => setRefund({ ...refund, amount: e.target.value })} />
              <input className={`${fieldClass} !w-64`} placeholder="Bank reference of the refund" value={refund.ref} onChange={(e) => setRefund({ ...refund, ref: e.target.value })} />
              <button type="button" className={btn.primary} disabled={busy} onClick={() => run(() => salesApi.armyRefund(refund.id, { amount: Number(refund.amount), refund_ref: refund.ref }), "Security refunded").then(() => setRefund({ id: null, amount: "", ref: "" }))}>Refund the security</button>
              <button type="button" className={btn.plain} onClick={() => setRefund({ id: null, amount: "", ref: "" })}>Cancel</button></div>
          )}

          {["agreement", "payment"].includes(a.stage) && a.approval_ref && (!recorded("security") || !recorded("stock")) && (
            <form className="mt-3 flex flex-wrap items-end gap-2 rounded bg-slate-50 p-2" onSubmit={(e) => { e.preventDefault(); run(() => salesApi.armyAddPayment(lead.id, { ...form, amount: Number(form.amount), invoice_no: form.kind === "stock" ? form.invoice_no : null }), "Payment recorded. Waiting for Finance."); }}>
              <div><label className="mb-1 block text-[11px] text-slate-500">For</label><select className={`${fieldClass} !w-auto`} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value, amount: "" })}>{!recorded("security") && <option value="security">Refundable security</option>}{!recorded("stock") && <option value="stock">Opening stock</option>}</select></div>
              <div><label className="mb-1 block text-[11px] text-slate-500">Amount received</label><input className={`${fieldClass} !w-32`} required type="number" min="1" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} /></div>
              <div><label className="mb-1 block text-[11px] text-slate-500">Received on</label><input className={`${fieldClass} !w-40`} required type="date" value={form.received_on} onChange={(e) => setForm({ ...form, received_on: e.target.value })} /></div>
              <div><label className="mb-1 block text-[11px] text-slate-500">Bank / UTR reference</label><input className={`${fieldClass} !w-44`} value={form.reference} onChange={(e) => setForm({ ...form, reference: e.target.value })} /></div>
              <div><label className="mb-1 block text-[11px] text-slate-500">Receipt no. *</label><input className={`${fieldClass} !w-32`} required value={form.receipt_no} onChange={(e) => setForm({ ...form, receipt_no: e.target.value })} /></div>
              {form.kind === "stock" && <div><label className="mb-1 block text-[11px] text-slate-500">Stock invoice no. *</label><input className={`${fieldClass} !w-32`} required value={form.invoice_no} onChange={(e) => setForm({ ...form, invoice_no: e.target.value })} /></div>}
              <button type="submit" className={btn.primary} disabled={busy}>Record payment</button>
            </form>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <b>Opening stock:</b>
            {m.stock_ready_at ? <span className="text-emerald-700">Ready, confirmed by {m.stock_ready_by} on {fmtDateTime(m.stock_ready_at)} ({m.stock_ready_ref})</span>
              : perms.ops ? (<><input className={`${fieldClass} !w-64`} placeholder="Order or dispatch number" value={stockRef} onChange={(e) => setStockRef(e.target.value)} /><button type="button" className={btn.primary} disabled={busy || !stockRef} onClick={() => run(() => salesApi.armyStockReady(lead.id, stockRef), "Stock confirmed ready")}>Confirm stock is ready</button></>)
              : <span className="text-slate-500">Waiting for Operations to confirm.</span>}
          </div>
          {m.not_ready && a.stage !== "live" && <p className="mt-1 text-xs text-rose-600">Cannot go live yet: {m.not_ready}</p>}
        </>
      )}

      {a.stage === "live" && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded border border-emerald-200 bg-emerald-50 p-2 text-sm">
          <b>Dealer Master:</b>
          {m.dealer_registration_no ? <Link className="text-indcool-blue underline" to="/partner-registrations">{m.dealer_registration_no}</Link>
            : perms.convert ? <button type="button" className={btn.go} disabled={busy} onClick={() => run(async () => { const r = await salesApi.armyConvert(lead.id); setDealer(r); await load(); }, "Dealer Master record ready")}>Make the Dealer Master record (CSD Dealer)</button>
            : <span className="text-slate-600">Not made yet. An authorised person makes it.</span>}
          {dealer?.linked_existing && <span className="text-xs text-slate-600">Linked to the existing {dealer.partner_type} record. Its classification was not changed.</span>}
        </div>
      )}

      <div className="mt-3">
        <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Automatic WhatsApp messages</div>
        {m.messages.length === 0 ? <p className="text-xs text-slate-500">None sent yet.</p> : (
          <ul className="mt-1 space-y-0.5 text-xs">{m.messages.map((x) => <li key={x.event}><b>{EVENT[x.event] || x.event}:</b> <span className={x.status === "sent" ? "text-emerald-700" : "text-amber-700"}>{x.status}</span>{x.detail ? ` (${x.detail}). Follow up by call.` : ""}</li>)}</ul>
        )}
      </div>
      {msg && <p className="mt-2 text-xs text-slate-600">{msg}</p>}
    </div>
  );
}
