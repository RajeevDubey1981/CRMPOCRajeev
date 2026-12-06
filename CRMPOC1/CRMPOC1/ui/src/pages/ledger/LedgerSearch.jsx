import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { accountLedgerApi } from "../../api/accountLedger.js";
import { INDIAN_STATES } from "../../constants/indianStates.js";

function inputClass() {
  return "block w-full rounded-md border border-slate-300 px-3 py-2 text-sm";
}

function fmtMoney(n) {
  return `₹${Number(n || 0).toLocaleString("en-IN")}`;
}

/** One lookup screen, reused for both Sales (vendors only) and Service Team/Manager (engineers only) —
 * which party type it searches is fixed by the `partyType` prop, never a user choice. */
export default function LedgerSearch({ partyType }) {
  const navigate = useNavigate();
  const isVendor = partyType === "vendor";
  const isCourier = partyType === "courier";
  const [filters, setFilters] = useState({ state: "", district: "", phone: "", code: "", q: "" });
  const [rows, setRows] = useState([]);
  const [searched, setSearched] = useState(false);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [raisedBy, setRaisedBy] = useState(""); // vendors: who raised the extra delivery / other expenses

  function patch(field, value) {
    setFilters((cur) => ({ ...cur, [field]: value }));
  }

  async function search() {
    setLoading(true); setErr(""); setSearched(true);
    try {
      const params = { state: filters.state || undefined, district: filters.district || undefined, phone: filters.phone || undefined, q: filters.q || undefined };
      if (isVendor) { params.code = filters.code || undefined; params.raised_by = raisedBy || undefined; }
      const data = isCourier
        ? await accountLedgerApi.listCouriers({ q: filters.q || undefined })
        : isVendor ? await accountLedgerApi.listVendors(params) : await accountLedgerApi.listEngineers(params);
      setRows(data);
    } catch (e) {
      setErr(e.response?.data?.detail || "Search failed");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { if (isVendor && searched) search(); }, [raisedBy]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-slate-800">Find {isVendor ? "a vendor's" : isCourier ? "a courier's" : "an engineer's"} account</h1>
        <p className="text-sm text-slate-500">{isVendor ? "Vendors" : isCourier ? "Couriers/transporters" : "Engineers"} only.</p>
      </div>

      <div className="rounded-lg bg-white p-4 shadow-sm">
        {isCourier ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="text-xs uppercase tracking-wide text-slate-500">Courier name</label>
              <input value={filters.q} onChange={(e) => patch("q", e.target.value)} placeholder="e.g. Delhivery" className={`${inputClass()} mt-1`} />
            </div>
          </div>
        ) : (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
          <div>
            <label className="text-xs uppercase tracking-wide text-slate-500">State</label>
            <select value={filters.state} onChange={(e) => patch("state", e.target.value)} className={`${inputClass()} mt-1`}>
              <option value="">All states</option>
              {INDIAN_STATES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>
          <div>
            <label className="text-xs uppercase tracking-wide text-slate-500">District</label>
            <input value={filters.district} onChange={(e) => patch("district", e.target.value)} placeholder="District" className={`${inputClass()} mt-1`} />
          </div>
          <div>
            <label className="text-xs uppercase tracking-wide text-slate-500">Phone number</label>
            <input value={filters.phone} onChange={(e) => patch("phone", e.target.value)} placeholder="Phone number" className={`${inputClass()} mt-1`} />
          </div>
          <div>
            <label className="text-xs uppercase tracking-wide text-slate-500">{isVendor ? "Vendor code" : "Name"}</label>
            <input
              value={isVendor ? filters.code : filters.q}
              onChange={(e) => patch(isVendor ? "code" : "q", e.target.value)}
              placeholder={isVendor ? "e.g. DT-0117" : "Technician name"}
              className={`${inputClass()} mt-1`}
            />
          </div>
        </div>
        )}
        {isVendor && (
          <div className="mt-3">
            <label className="text-xs uppercase tracking-wide text-slate-500">Or company name</label>
            <input value={filters.q} onChange={(e) => patch("q", e.target.value)} placeholder="Company name" className={`${inputClass()} mt-1`} />
          </div>
        )}
        <div className="mt-3 flex justify-end">
          <button type="button" onClick={search} disabled={loading} className="rounded-md bg-brand-600 px-5 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50">
            {loading ? "Searching…" : "Search"}
          </button>
        </div>
        {err && <div className="mt-3 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
      </div>

      {searched && isVendor && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-xs text-slate-500">Extra delivery / other expense raised by:</span>
            {[["", "All"], ["sales", "Sales"], ["service_manager", "Service Manager"], ["service_team", "Service team"]].map(([v, label]) => (
              <button key={v} type="button" onClick={() => setRaisedBy(v)} className={`rounded-full px-3 py-1 text-xs font-semibold ${raisedBy === v ? "bg-brand-600 text-white" : "border border-slate-300 bg-white text-slate-700"}`}>{label}</button>
            ))}
          </div>
          <div className="overflow-x-auto rounded-lg bg-white shadow-sm">
            <table className="min-w-full text-sm">
              <thead className="text-left text-slate-600">
                <tr className="bg-slate-100">
                  <th rowSpan={2} className="px-3 py-2">Vendor</th>
                  <th rowSpan={2} className="px-3 py-2">Code</th>
                  <th rowSpan={2} className="px-3 py-2">Phone</th>
                  <th rowSpan={2} className="px-3 py-2 text-right">Balance</th>
                  <th colSpan={3} className="bg-indigo-700 px-3 py-1.5 text-center text-white">Vendor expense (raised by the vendor)</th>
                  <th colSpan={4} className="bg-orange-700 px-3 py-1.5 text-center text-white">Extra delivery / other expense (raised by Sales / Service)</th>
                  <th rowSpan={2} className="px-3 py-2 text-right">Total approved</th>
                </tr>
                <tr className="bg-slate-100 text-xs">
                  {["Raised", "Approved", "Rejected", "Raised", "Approved", "Awaiting", "Rejected"].map((h, i) => (
                    <th key={i} className={`px-3 py-1.5 text-right ${i < 3 ? "bg-indigo-50" : "bg-orange-50"}`}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {rows.length === 0 ? (
                  <tr><td colSpan={12} className="px-3 py-6 text-center text-slate-500">No results.</td></tr>
                ) : rows.map((r) => {
                  const ex = r.expenses || {};
                  const cells = [["vendor", "raised", "indigo"], ["vendor", "approved", "indigo"], ["vendor", "rejected", "indigo"], ["extra", "raised", "orange"], ["extra", "approved", "orange"], ["extra", "awaiting", "orange"], ["extra", "rejected", "orange"]];
                  return (
                    <tr key={r.id} className="cursor-pointer hover:bg-slate-50" onClick={() => navigate(`/ledger/${partyType}/${r.id}`)}>
                      <td className="px-3 py-2">
                        <div className="font-medium text-slate-800">{r.name}</div>
                        {r.overdue_days > 0 && <div className="text-xs font-semibold text-rose-700">⚠ Overdue {r.overdue_days}d</div>}
                      </td>
                      <td className="px-3 py-2 text-xs text-slate-500">{r.code}</td>
                      <td className="px-3 py-2 text-xs text-slate-500">{r.phone || "—"}</td>
                      <td className="px-3 py-2 text-right font-mono">{fmtMoney(Math.abs(Number(r.balance || 0)))}<span className="ml-1 text-[10px] font-sans font-semibold text-slate-500">{Number(r.balance) < 0 ? "Lena hai (Dr)" : Number(r.balance) > 0 ? "Dena hai (Cr)" : ""}</span></td>
                      {cells.map(([g, k], i) => {
                        const x = ex[g] || {};
                        const tone = k === "approved" ? "text-emerald-700" : k === "rejected" ? "text-rose-700" : k === "awaiting" ? "text-amber-700" : "text-blue-700";
                        return (
                          <td key={i} className={`px-3 py-2 text-right font-mono ${tone}`}>
                            {x[k] ? fmtMoney(x[k]) : "—"}
                            {k !== "approved" && x[`${k}_count`] > 0 && <div className="font-sans text-[10px] text-slate-500">{x[`${k}_count`]} req</div>}
                          </td>
                        );
                      })}
                      <td className="px-3 py-2 text-right font-mono font-bold">{ex.total_approved ? fmtMoney(ex.total_approved) : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {searched && !isVendor && (
        <div className="overflow-x-auto rounded-lg bg-white shadow-sm">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-100 text-left text-slate-600">
              <tr>
                <th className="px-3 py-2">{isVendor ? "Vendor" : isCourier ? "Courier" : "Engineer"}</th>
                <th className="px-3 py-2">Code</th>
                <th className="px-3 py-2">Phone</th>
                {!isVendor && !isCourier && <th className="px-3 py-2">Type</th>}
                <th className="px-3 py-2 text-right">Balance</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.length === 0 ? (
                <tr><td colSpan={5} className="px-3 py-6 text-center text-slate-500">No results.</td></tr>
              ) : rows.map((r) => (
                <tr key={r.id} className="cursor-pointer hover:bg-slate-50" onClick={() => navigate(`/ledger/${partyType}/${r.id}`)}>
                  <td className="px-3 py-2">
                    <div className="font-medium text-slate-800">{r.name}</div>
                    {r.overdue_days > 0 && <div className="text-xs font-semibold text-rose-700">⚠ Overdue {r.overdue_days}d</div>}
                  </td>
                  <td className="px-3 py-2 text-xs text-slate-500">{r.code}</td>
                  <td className="px-3 py-2 text-xs text-slate-500">{r.phone || "—"}</td>
                  {!isVendor && !isCourier && <td className="px-3 py-2 text-xs text-slate-500">{r.role}</td>}
                  <td className="px-3 py-2 text-right font-mono">{fmtMoney(Math.abs(Number(r.balance || 0)))}<span className="ml-1 text-[10px] font-sans font-semibold text-slate-500">{Number(r.balance) < 0 ? "Lena hai (Dr)" : Number(r.balance) > 0 ? "Dena hai (Cr)" : ""}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
