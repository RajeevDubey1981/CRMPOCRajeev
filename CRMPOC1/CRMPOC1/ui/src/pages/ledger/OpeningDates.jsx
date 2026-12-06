import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { accountLedgerApi } from "../../api/accountLedger.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { roleKey } from "../../utils/roles.js";

// Opening balances saved before the date box existed carry only the day they were typed in. Admin and Sub Admin set the
// real date here, party by party; only the date changes, never the amount, and every change is logged.
const TYPE_LABEL = { vendor: "Vendor", engineer: "Engineer", courier: "Courier" };

function fmtMoney(n) {
  return `₹${Number(n || 0).toLocaleString("en-IN")}`;
}
function fmtDate(d) {
  if (!d) return "—";
  const date = new Date(`${String(d).slice(0, 10)}T00:00:00`);
  return date.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
}

export default function OpeningDates() {
  const { user } = useAuth();
  const allowed = ["admin", "sub_admin"].includes(roleKey(user?.role));
  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("all");
  const [type, setType] = useState("all");
  const [edited, setEdited] = useState({});
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const today = new Date().toISOString().slice(0, 10);

  function load() {
    setLoading(true);
    accountLedgerApi.openingBalances()
      .then((d) => setRows(d.items || []))
      .catch((e) => setErr(e.response?.data?.detail || "Could not load the opening balances"))
      .finally(() => setLoading(false));
  }
  useEffect(() => { if (allowed) load(); else setLoading(false); }, [allowed]);

  const shown = useMemo(() => rows.filter((r) => (type === "all" || r.party_type === type)
    && (filter === "all" || (filter === "open" ? !r.confirmed : r.confirmed))), [rows, type, filter]);
  const key = (r) => `${r.party_type}-${r.party_id}`;
  const changedCount = Object.keys(edited).length;
  const notConfirmed = rows.filter((r) => !r.confirmed).length;

  function setDate(r, value) {
    setEdited((cur) => {
      const next = { ...cur };
      if (value && value !== String(r.entry_date).slice(0, 10)) next[key(r)] = value;
      else delete next[key(r)];
      return next;
    });
  }

  async function save() {
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const items = rows.filter((r) => edited[key(r)]).map((r) => ({ party_type: r.party_type, party_id: r.party_id, as_of: edited[key(r)] }));
      const d = await accountLedgerApi.saveOpeningDates({ items });
      setRows(d.items || []);
      setEdited({});
      setMsg(`${items.length} opening balance date${items.length === 1 ? "" : "s"} saved.`);
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not save the dates");
    } finally {
      setBusy(false);
    }
  }

  if (!allowed) return <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">Only Admin or Sub Admin can open this page.</div>;

  return (
    <div className="space-y-4">
      <div>
        <Link to="/ledger/dashboard" className="text-sm text-brand-600 hover:underline">Back to Accounts Dashboard</Link>
        <h1 className="mt-1 text-lg font-semibold text-slate-800">Opening balances: which date was taken</h1>
        <p className="text-sm text-slate-500">
          Opening balances saved before the date box existed carry only the day they were typed in. Choose the real date for each and save.
          Only the date changes, never the amount. Overdue days are worked out from these dates.
        </p>
      </div>

      <div className="rounded-lg bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center gap-2">
          <select value={filter} onChange={(e) => setFilter(e.target.value)} className="rounded-md border border-slate-300 px-3 py-2 text-sm">
            <option value="all">All parties</option>
            <option value="open">Date not confirmed</option>
            <option value="done">Date confirmed</option>
          </select>
          <select value={type} onChange={(e) => setType(e.target.value)} className="rounded-md border border-slate-300 px-3 py-2 text-sm">
            <option value="all">Vendors, engineers, couriers</option>
            {Object.entries(TYPE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <span className="flex-1" />
          <button type="button" disabled={!changedCount || busy} onClick={save} className="rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {busy ? "Saving…" : "Save changed dates"}
          </button>
        </div>

        {err && <div className="mt-3 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}
        {msg && <div className="mt-3 rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-700">{msg}</div>}

        <div className="mt-3 overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-100 text-left text-slate-600">
              <tr>
                <th className="px-3 py-2">Party</th>
                <th className="px-3 py-2">Type</th>
                <th className="px-3 py-2 text-right">Opening balance</th>
                <th className="px-3 py-2">Side</th>
                <th className="px-3 py-2">Date now on ledger</th>
                <th className="px-3 py-2">Date confirmed?</th>
                <th className="px-3 py-2">Date opening was taken</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading && <tr><td colSpan={7} className="px-3 py-6 text-center text-slate-500">Loading…</td></tr>}
              {!loading && shown.length === 0 && <tr><td colSpan={7} className="px-3 py-6 text-center text-slate-500">Nothing in this list.</td></tr>}
              {shown.map((r) => (
                <tr key={key(r)}>
                  <td className="px-3 py-2"><Link to={`/ledger/${r.party_type}/${r.party_id}`} className="font-medium text-brand-700 hover:underline">{r.name}</Link></td>
                  <td className="px-3 py-2">{TYPE_LABEL[r.party_type]}</td>
                  <td className="px-3 py-2 text-right font-mono">{fmtMoney(r.amount)}</td>
                  <td className="px-3 py-2">
                    <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${r.entry_type === "credit" ? "bg-rose-100 text-rose-700" : "bg-emerald-100 text-emerald-700"}`}>
                      {r.entry_type === "credit" ? "Dena hai (Cr)" : "Lena hai (Dr)"}
                    </span>
                  </td>
                  <td className="px-3 py-2">{fmtDate(r.entry_date)}</td>
                  <td className="px-3 py-2">
                    {r.confirmed
                      ? <span className="inline-flex rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-bold text-emerald-700">Confirmed</span>
                      : <span className="inline-flex rounded-full bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-800">Entry date only</span>}
                  </td>
                  <td className="px-3 py-2">
                    <input type="date" max={today} value={edited[key(r)] || String(r.entry_date).slice(0, 10)} onChange={(e) => setDate(r, e.target.value)} className="rounded-md border border-slate-300 px-2 py-1" />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-slate-500">
          {changedCount
            ? `${changedCount} date${changedCount === 1 ? "" : "s"} changed. Overdue days are worked out again from the new dates when you save.`
            : `${notConfirmed} of ${rows.length} opening balances still carry only their entry date.`}
        </p>
      </div>
    </div>
  );
}
