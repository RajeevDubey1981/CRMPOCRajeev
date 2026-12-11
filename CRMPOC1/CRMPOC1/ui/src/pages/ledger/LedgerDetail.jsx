import { useEffect, useState } from "react";
import { useParams, Link } from "react-router-dom";

import { accountLedgerApi } from "../../api/accountLedger.js";
import { ordersApi } from "../../api/orders.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { fmtIST } from "../../utils/time.js";
import { roleKey as normalizedRole, isSystemAdminRole } from "../../utils/roles.js";

// ledger lines whose source is an order: the line opens that order
const ORDER_SOURCES = ["oem_bill", "freight", "return", "return_freight"];

function inputClass() {
  return "mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm disabled:bg-slate-100 disabled:text-slate-500";
}

function fmtMoney(n) {
  return `₹${Number(n || 0).toLocaleString("en-IN")}`;
}

function fmtDate(d) {
  if (!d) return "—";
  try { return fmtIST(d, "Date", "en-IN", { day: "2-digit", month: "short", year: "numeric" }); } catch { return d; }
}

// "Credit" = owed to the party (an OEM bill, a payout): Dena hai (Cr). "Debit" = already paid to them: Diya (Dr).
// Said in Hindi and in accounts terms together, so Sales/Service and Accounts both read it the same way.
const ENTRY_LABEL = { credit: "Dena hai (Cr)", debit: "Diya (Dr)" };
const ENTRY_STYLE = { credit: "bg-rose-100 text-rose-700", debit: "bg-emerald-100 text-emerald-700" };

function canCoordinateWithVendor(user) {
  const role = (user?.role || "").toLowerCase();
  if (role === "vendor" || role === "engineer") return false;
  return (Array.isArray(user?.permissions) ? user.permissions : []).some((p) => p.module === "orders" && p.can_view);
}

/** Sales/Service raise an extra delivery/installation expense for this vendor to approve on their own
 * portal -- the same action as the one on an Order's own page, but reachable straight from the vendor's
 * ledger so you don't have to already know which order to open first. */
function VendorExpenseRaisePanel({ vendorId }) {
  const { user } = useAuth();
  const [orders, setOrders] = useState([]);
  const [expenses, setExpenses] = useState([]);
  const [orderId, setOrderId] = useState("");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [raiseAgain, setRaiseAgain] = useState(null);
  const [again, setAgain] = useState({ amend: false, amount: "", reason: "" });

  useEffect(() => {
    ordersApi.list({ vendor_id: vendorId, per_page: 100 }).then((r) => setOrders(r.items || [])).catch(() => {});
    accountLedgerApi.listVendorExpenses({ vendor_id: vendorId }).then(setExpenses).catch(() => {});
  }, [vendorId]);

  if (!canCoordinateWithVendor(user)) return null;

  async function raise() {
    if (!orderId || !amount || !reason.trim()) { setErr("Pick an order, an amount, and a reason"); return; }
    setBusy(true); setErr("");
    try {
      const created = await accountLedgerApi.raiseVendorExpense({ order_id: Number(orderId), amount: Number(amount), reason: reason.trim() });
      setExpenses((prev) => [created, ...prev]);
      setOrderId(""); setAmount(""); setReason("");
    } catch (e) {
      setErr(e.response?.data?.detail || "Failed to raise this");
    } finally {
      setBusy(false);
    }
  }

  async function sendAgain() {
    setErr("");
    try {
      const created = await accountLedgerApi.reraiseVendorExpense(raiseAgain.id, again.amend ? { amend: true, amount: Number(again.amount), reason: again.reason } : {});
      setExpenses((prev) => [created, ...prev.map((x) => (x.id === raiseAgain.id ? { ...x, reraised_as_id: created.id } : x))]);
      setRaiseAgain(null);
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not raise it again");
    }
  }

  return (
    <div className="mt-5 rounded-md border border-slate-200 bg-slate-50 p-3">
      {raiseAgain && (
        <div className="mb-3 rounded-md border border-blue-200 bg-blue-50 p-3 text-xs">
          <p className="font-semibold">Raise {raiseAgain.ref} again ({fmtMoney(raiseAgain.amount)})</p>
          <div className="mt-1 flex gap-4">
            <label><input type="radio" checked={!again.amend} onChange={() => setAgain({ ...again, amend: false })} /> As it was</label>
            <label><input type="radio" checked={again.amend} onChange={() => setAgain({ amend: true, amount: raiseAgain.amount, reason: "" })} /> With an amendment</label>
          </div>
          {again.amend && (
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
              <input type="number" value={again.amount} onChange={(e) => setAgain({ ...again, amount: e.target.value })} className={inputClass()} placeholder="New amount (₹)" />
              <input value={again.reason} onChange={(e) => setAgain({ ...again, reason: e.target.value })} className={`${inputClass()} sm:col-span-2`} placeholder="What changed (new reason)" />
            </div>
          )}
          <div className="mt-2 flex gap-2">
            <button type="button" onClick={sendAgain} className="rounded-md bg-brand-600 px-3 py-1.5 font-medium text-white">Send for approval again</button>
            <button type="button" onClick={() => setRaiseAgain(null)} className="rounded-md border border-slate-300 px-3 py-1.5">Cancel</button>
          </div>
        </div>
      )}
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Raise an extra delivery/installation expense for this vendor</p>
      <p className="mt-0.5 text-xs text-slate-500">A Sub Admin or the Admin approves it first. Only then does the vendor see it, and nothing debits the vendor until they approve it themselves, on their own portal.</p>
      {err && <p className="mt-2 text-xs text-rose-700">{err}</p>}
      <div className="mt-2 grid gap-2 sm:grid-cols-4">
        <select value={orderId} onChange={(e) => setOrderId(e.target.value)} className={`${inputClass()} sm:col-span-1`}>
          <option value="">Order…</option>
          {orders.map((o) => <option key={o.id} value={o.id}>{o.order_no || `#${o.id}`} ({o.status})</option>)}
        </select>
        <input type="number" placeholder="Amount (₹)" value={amount} onChange={(e) => setAmount(e.target.value)} className={inputClass()} />
        <input placeholder="Reason" value={reason} onChange={(e) => setReason(e.target.value)} className={`${inputClass()} sm:col-span-2`} />
      </div>
      <div className="mt-2 flex justify-end">
        <button type="button" disabled={busy} onClick={raise} className="rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50">
          {busy ? "Sending…" : "Send for approval"}
        </button>
      </div>
      {expenses.length > 0 && (
        <ul className="mt-3 space-y-1 border-t border-slate-200 pt-2 text-xs">
          {expenses.map((exp) => (
            <li key={exp.id} className="flex flex-wrap items-center justify-between gap-2">
              <span>{exp.ref} · {exp.created_at ? fmtDate(exp.created_at) : ""} · {exp.order_no || `#${exp.order_id}`} — {exp.reason} — {fmtMoney(exp.amount)}
                {(exp.review_note || exp.decision_note) && exp.status === "Rejected" ? <span className="text-slate-500"> ({exp.review_note || exp.decision_note})</span> : null}
              </span>
              <span className="flex items-center gap-2">
                <span className={
                  exp.status === "Approved" ? "font-semibold text-emerald-700"
                  : exp.status === "Rejected" ? "font-semibold text-rose-700"
                  : "font-semibold text-amber-700"
                }>{exp.reraised_as_id ? "Raised again" : exp.where}</span>
                {exp.status === "Rejected" && !exp.reraised_as_id && exp.raised_by_user_id === user?.id && (
                  <button type="button" onClick={() => setRaiseAgain(exp)} className="rounded border border-brand-600 px-2 py-0.5 font-semibold text-brand-700">Re-raise</button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function LedgerDetail() {
  const { partyType, id } = useParams();
  const { user: viewer } = useAuth();
  const canSetOpeningDate = ["admin", "sub_admin"].includes(normalizedRole(viewer?.role));
  const isAdmin = normalizedRole(viewer?.role) === "admin";
  const canCheckDuplicates = ["admin", "sub_admin", "accounts", "audit"].includes(normalizedRole(viewer?.role));
  const canPrint = ["admin", "sub_admin", "accounts"].includes(normalizedRole(viewer?.role));
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [deleting, setDeleting] = useState(null); // the entry Admin is about to delete
  const [deleteReason, setDeleteReason] = useState("");
  const [deleteErr, setDeleteErr] = useState("");
  // Admin, Sub Admin, Accounts and Audit (and anyone with the orders permission) can open the order behind a line
  const canOpenOrder = isSystemAdminRole(viewer?.role)
    || ["sub_admin", "accounts", "audit"].includes(normalizedRole(viewer?.role))
    || (viewer?.permissions || []).some((p) => p.module === "orders" && p.can_view);
  const partyId = Number(id);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const [openingAmount, setOpeningAmount] = useState("");
  const [openingType, setOpeningType] = useState("credit");
  const [openingDate, setOpeningDate] = useState("");
  const [cycleDays, setCycleDays] = useState("");
  const [entryType, setEntryType] = useState("debit");
  const [entryAmount, setEntryAmount] = useState("");
  const [entryDesc, setEntryDesc] = useState("");

  function load() {
    setLoading(true);
    setErr("");
    accountLedgerApi.get(partyType, partyId)
      .then((d) => {
        setData(d);
        setOpeningAmount(d.opening_balance != null ? String(d.opening_balance) : "");
        setOpeningType(d.opening_balance_type || "credit");
        setOpeningDate(d.opening_balance_date ? String(d.opening_balance_date).slice(0, 10) : new Date().toISOString().slice(0, 10));
        setCycleDays(d.payment_cycle_days != null ? String(d.payment_cycle_days) : "");
      })
      .catch((e) => setErr(e.response?.data?.detail || "Failed to load"))
      .finally(() => setLoading(false));
  }

  useEffect(() => { load(); }, [partyType, partyId]);

  async function saveOpening() {
    if (openingAmount === "" || Number(openingAmount) < 0) { setErr("Enter an opening balance amount"); return; }
    if (canSetOpeningDate && !openingDate) { setErr("Choose the date of the opening balance"); return; }
    setBusy(true); setErr("");
    try {
      await accountLedgerApi.setOpeningBalance(partyType, partyId, { amount: Number(openingAmount), entry_type: openingType, ...(canSetOpeningDate ? { as_of: openingDate } : {}) });
      load();
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not save opening balance");
    } finally { setBusy(false); }
  }

  async function markCorrect(entry) {
    setBusy(true); setErr("");
    try {
      await accountLedgerApi.markDuplicateOk(entry.id);
      load();
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not mark it");
    } finally { setBusy(false); }
  }

  async function confirmDelete() {
    if (deleteReason.trim().length < 10) { setDeleteErr("Write a reason of at least 10 characters."); return; }
    setBusy(true); setDeleteErr("");
    try {
      await accountLedgerApi.deleteEntry(deleting.id, deleteReason.trim());
      setDeleting(null); setDeleteReason("");
      load();
    } catch (e) {
      setDeleteErr(e.response?.data?.detail || "Could not delete this entry");
    } finally { setBusy(false); }
  }

  async function saveCycle() {
    setBusy(true); setErr("");
    try {
      await accountLedgerApi.setCycle(partyType, partyId, { payment_cycle_days: cycleDays === "" ? null : Number(cycleDays) });
      load();
    } catch (e) {
      setErr(e.response?.data?.detail || "Could not save payment cycle");
    } finally { setBusy(false); }
  }

  const [dupWarning, setDupWarning] = useState("");
  const todayLocal = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const [entryDate, setEntryDate] = useState("");
  async function addEntry(confirmDuplicate = false) {
    if (!entryAmount || Number(entryAmount) <= 0) { setErr("Enter an amount"); return; }
    if (!entryDesc.trim()) { setErr("Describe this entry"); return; }
    setBusy(true); setErr(""); setDupWarning("");
    try {
      await accountLedgerApi.addEntry(partyType, partyId, { entry_type: entryType, amount: Number(entryAmount), description: entryDesc.trim(), entry_date: entryDate || todayLocal, confirm_duplicate: confirmDuplicate });
      setEntryAmount(""); setEntryDesc(""); setEntryDate("");
      load();
    } catch (e) {
      const detail = e.response?.data?.detail;
      if (detail && typeof detail === "object") {
        if (detail.code === "same_day") setDupWarning(detail.message);
        else setErr(detail.message);
      } else {
        setErr(detail || "Could not add entry");
      }
    } finally { setBusy(false); }
  }

  if (loading) return <div className="p-4 text-sm text-slate-500">Loading…</div>;
  if (!data) return <div className="p-4 text-sm text-rose-700">{err || "Not found"}</div>;

  const debitHeading = partyType === "vendor" ? "Lena hai (Dr)" : "Diya (Dr)";
  const day = (e) => String(e.entry_date).slice(0, 10);
  const inPeriod = (e) => (!fromDate || day(e) >= fromDate) && (!toDate || day(e) <= toDate);
  const shown = data.entries.filter(inPeriod);
  const sumOf = (rows, type) => rows.filter((e) => e.entry_type === type).reduce((a, e) => a + Number(e.amount), 0);
  const before = fromDate ? data.entries.filter((e) => day(e) < fromDate) : [];
  const broughtForward = sumOf(before, "credit") - sumOf(before, "debit");
  const periodCredit = sumOf(shown, "credit");
  const periodDebit = sumOf(shown, "debit");
  const closing = broughtForward + periodCredit - periodDebit;
  const side = (n) => (n >= 0 ? `Dena hai (Cr) ${fmtMoney(n)}` : `${debitHeading} ${fmtMoney(-n)}`);
  const periodText = fromDate || toDate ? `${fromDate ? fmtDate(fromDate) : "start"} to ${toDate ? fmtDate(toDate) : "today"}` : "All dates";

  const canEdit = data.can_edit;
  const overdue = data.overdue_days > 0 && data.balance > 0;

  return (
    <div className="space-y-4">
      <Link to={partyType === "vendor" ? "/ledger/vendors" : partyType === "courier" ? "/ledger/couriers" : "/ledger/engineers"} className="text-sm text-brand-700 hover:underline">
        ← Back to {partyType === "vendor" ? "vendor" : partyType === "courier" ? "courier" : "engineer"} search
      </Link>

      <div className="rounded-lg bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h1 className="text-lg font-semibold text-slate-800">
              {data.name}
              {overdue && (
                <span className="ml-2 inline-flex items-center rounded-full border border-rose-300 bg-rose-50 px-2.5 py-0.5 text-xs font-bold text-rose-700">
                  ⚠ Overdue {data.overdue_days} day{data.overdue_days === 1 ? "" : "s"}
                </span>
              )}
            </h1>
            <p className="text-xs text-slate-500">{partyType === "vendor" ? "Vendor" : partyType === "courier" ? "Courier" : "Engineer"} account</p>
          </div>
        </div>

        {err && <div className="mt-3 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>}

        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-md border border-slate-200 p-3">
            <div className="text-[10px] uppercase tracking-wide text-slate-500">Opening balance</div>
            <div className="text-lg font-bold">{data.opening_balance != null ? fmtMoney(data.opening_balance) : "—"}</div>
            {data.opening_balance != null && (
              <div className="text-xs text-slate-500">
                {data.opening_balance_type === "debit" ? "Lena hai (Dr)" : "Dena hai (Cr)"}{data.opening_balance_date ? ` · ${fmtDate(data.opening_balance_date)} se` : ""}{data.opening_balance_date_confirmed === false ? " (date confirm nahi)" : ""}
              </div>
            )}
          </div>
          <div className="rounded-md border border-slate-200 p-3">
            <div className="text-[10px] uppercase tracking-wide text-slate-500">Kul Dena hai (Cr)</div>
            <div className="text-lg font-bold text-rose-700">{fmtMoney(data.total_credit)}</div>
            <div className="text-xs text-slate-500">Humein jitna dena tha</div>
          </div>
          <div className="rounded-md border border-slate-200 p-3">
            <div className="text-[10px] uppercase tracking-wide text-slate-500">Kul Diya (Dr)</div>
            <div className="text-lg font-bold text-emerald-700">{fmtMoney(data.total_debit)}</div>
            <div className="text-xs text-slate-500">Jitna humne chuka diya</div>
          </div>
          <div className="rounded-md border border-brand-300 bg-brand-50 p-3">
            <div className="text-[10px] uppercase tracking-wide text-slate-500">Balance: {Number(data.balance) < 0 ? "Lena hai (Dr)" : Number(data.balance) > 0 ? "Dena hai (Cr)" : "Nil"}</div>
            <div className="text-lg font-bold">{fmtMoney(Math.abs(Number(data.balance || 0)))}</div>
            <div className="text-xs text-slate-500">{Number(data.balance) < 0 ? "Humein ye party se lena hai" : Number(data.balance) > 0 ? "Humein ye party ko dena hai" : "Kuch baki nahi"}</div>
          </div>
        </div>

        {data.location && (
          <div className="mt-4 rounded-md border border-amber-300 bg-amber-50 p-4">
            <p className="text-xs font-semibold uppercase tracking-wide text-amber-800">📍 Location</p>
            <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-4">
              <div>
                <div className="text-[10px] uppercase text-amber-700">State</div>
                <div className="font-semibold text-slate-900">{data.location.state || "—"}</div>
              </div>
              <div>
                <div className="text-[10px] uppercase text-amber-700">District</div>
                <div className="font-semibold text-slate-900">{data.location.district || "—"}</div>
              </div>
              {data.location.pincode && (
                <div>
                  <div className="text-[10px] uppercase text-amber-700">Pincode</div>
                  <div className="font-mono font-semibold text-slate-900">{data.location.pincode}</div>
                </div>
              )}
              {data.location.extra_pincodes && (
                <div className="sm:col-span-2">
                  <div className="text-[10px] uppercase text-amber-700">Other pincodes covered</div>
                  <div className="font-mono font-semibold text-slate-900">{data.location.extra_pincodes}</div>
                </div>
              )}
            </div>
          </div>
        )}

        {partyType === "engineer" && (data.bank_details || data.has_bank_details != null) && (
          <div className="mt-4 rounded-md border border-slate-200 bg-slate-50 p-4">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Bank account on file</p>
              {data.bank_details && (
                <button
                  type="button"
                  onClick={async () => {
                    try { await navigator.clipboard.writeText(data.bank_details.bank_account_number || ""); } catch { /* ignore */ }
                  }}
                  className="text-xs font-semibold text-brand-700 hover:underline"
                >
                  Copy account no.
                </button>
              )}
            </div>
            {data.bank_details ? (
              <>
                <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-4">
                  <div>
                    <div className="text-[10px] uppercase text-slate-500">Holder</div>
                    <div className="font-medium">{data.bank_details.bank_account_holder_name || "—"}</div>
                  </div>
                  <div>
                    <div className="text-[10px] uppercase text-slate-500">Bank</div>
                    <div className="font-medium">{data.bank_details.bank_name || "—"}</div>
                  </div>
                  <div>
                    <div className="text-[10px] uppercase text-slate-500">Account no.</div>
                    <div className="font-mono font-medium">{data.bank_details.bank_account_number || "—"}</div>
                  </div>
                  <div>
                    <div className="text-[10px] uppercase text-slate-500">IFSC</div>
                    <div className="font-mono font-medium">{data.bank_details.bank_ifsc || "—"}</div>
                  </div>
                </div>
                {data.bank_details.bank_branch && <p className="mt-2 text-xs text-slate-500">Branch: {data.bank_details.bank_branch}</p>}
              </>
            ) : (
              <p className="mt-1 text-xs text-slate-500">
                {data.has_bank_details ? "Bank details are on file — only Accounts/Admin can see the account number." : "No bank details on file yet."}
              </p>
            )}
          </div>
        )}

        {canEdit && (
          <>
            <div className="mt-5 flex flex-wrap items-end gap-2">
              <div className="flex-1 min-w-[160px]">
                <label className="text-xs uppercase tracking-wide text-slate-500">Opening balance — set once</label>
                <input type="number" min="0" value={openingAmount} onChange={(e) => setOpeningAmount(e.target.value)} className={inputClass()} />
              </div>
              <div className="w-40">
                <label className="text-xs uppercase tracking-wide text-slate-500">Type</label>
                <select value={openingType} onChange={(e) => setOpeningType(e.target.value)} className={inputClass()}>
                  <option value="credit">Dena hai (Cr) — humein dena hai</option>
                  <option value="debit">Lena hai (Dr) — unse lena hai</option>
                </select>
              </div>
              {canSetOpeningDate && (
                <div className="w-44">
                  <label className="text-xs uppercase tracking-wide text-slate-500">Opening date — kis date se</label>
                  <input type="date" max={new Date().toISOString().slice(0, 10)} value={openingDate} onChange={(e) => setOpeningDate(e.target.value)} className={inputClass()} />
                </div>
              )}
              <button type="button" disabled={busy} onClick={saveOpening} className="mb-0.5 rounded-md border border-slate-300 px-4 py-2 text-sm hover:bg-slate-50 disabled:opacity-50">Save</button>
            </div>

            <div className="mt-4 flex flex-wrap items-end gap-2">
              <div className="flex-1 min-w-[160px]">
                <label className="text-xs uppercase tracking-wide text-slate-500">Payment cycle — pay within this many days</label>
                <input type="number" min="1" placeholder="e.g. 15" value={cycleDays} onChange={(e) => setCycleDays(e.target.value)} className={inputClass()} />
              </div>
              <button type="button" disabled={busy} onClick={saveCycle} className="mb-0.5 rounded-md border border-slate-300 px-4 py-2 text-sm hover:bg-slate-50 disabled:opacity-50">Save</button>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              {data.oldest_unpaid_since
                ? `Oldest unpaid amount is from ${fmtDate(data.oldest_unpaid_since)}${data.payment_cycle_days ? ` — against a ${data.payment_cycle_days}-day cycle` : ""}.`
                : "Nothing currently outstanding."}
            </p>

            <div className="mt-5 rounded-md border border-slate-200 bg-slate-50 p-3">
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-600">Add an entry</p>
              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
                <input type="date" aria-label="Entry date" title="Entry date" max={todayLocal} value={entryDate || todayLocal} onChange={(e) => setEntryDate(e.target.value)} className={inputClass()} />
                <select value={entryType} onChange={(e) => setEntryType(e.target.value)} className={inputClass()}>
                  <option value="debit">Diya (Dr) — balance kam hoga</option>
                  <option value="credit">Dena hai (Cr) — balance badhega</option>
                </select>
                <input type="number" min="0" placeholder="Amount (₹)" value={entryAmount} onChange={(e) => setEntryAmount(e.target.value)} className={inputClass()} />
                <input placeholder="Description" value={entryDesc} onChange={(e) => setEntryDesc(e.target.value)} className={`${inputClass()} sm:col-span-2`} />
              </div>
              {dupWarning && (
                <div role="alert" className="mt-2 rounded-md border border-amber-400 bg-amber-50 px-3 py-2 text-sm text-amber-900">
                  <b>Possible double entry.</b> {dupWarning}
                  <div className="mt-2 flex gap-2">
                    <button type="button" disabled={busy} onClick={() => addEntry(true)} className="rounded-md bg-amber-600 px-3 py-1.5 text-xs font-medium text-white">I checked the reference, enter it</button>
                    <button type="button" onClick={() => setDupWarning("")} className="rounded-md border border-slate-300 px-3 py-1.5 text-xs text-slate-700">Cancel</button>
                  </div>
                </div>
              )}
              <div className="mt-2 flex justify-end">
                <button type="button" disabled={busy} onClick={() => addEntry(false)} className="rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50">
                  {busy ? "Saving…" : "Add entry"}
                </button>
              </div>
            </div>
          </>
        )}

        {partyType === "vendor" && <VendorExpenseRaisePanel vendorId={partyId} />}

        {canEdit && data.pending_payments?.length > 0 && (
          <div className="mt-5 rounded-md border border-amber-200 bg-amber-50 p-3">
            <p className="text-xs font-semibold uppercase tracking-wide text-amber-800">Pending audit — not yet posted</p>
            <p className="mt-0.5 text-xs text-amber-700">Waiting on the Audit role to approve. Nothing here affects the balance above until it does.</p>
            <ul className="mt-2 space-y-1 text-sm">
              {data.pending_payments.map((p) => (
                <li key={p.id} className="flex items-center justify-between">
                  <span>{p.description}</span>
                  <span className="font-mono">{fmtMoney(p.amount)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        <p className="mt-6 text-xs font-semibold uppercase tracking-wide text-slate-500">Ledger</p>
        <div className="mt-2 flex flex-wrap items-end gap-3 rounded-md border border-slate-200 bg-slate-50 p-3 text-sm">
          <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">From
            <input type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} className={`${inputClass()} mt-1 block`} />
          </label>
          <label className="text-xs font-semibold uppercase tracking-wide text-slate-500">To
            <input type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} className={`${inputClass()} mt-1 block`} />
          </label>
          {(fromDate || toDate) && (
            <button type="button" onClick={() => { setFromDate(""); setToDate(""); }} className="rounded-md border border-slate-300 px-3 py-2 text-sm text-slate-700">Clear dates</button>
          )}
          {canPrint && (
            <button type="button" onClick={() => window.print()} className="ml-auto rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700">Print ledger{fromDate || toDate ? " for this period" : ""}</button>
          )}
        </div>
        <div className="mt-2 overflow-x-auto">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-100 text-left text-slate-600">
              <tr>
                <th className="px-3 py-2">Date</th>
                <th className="px-3 py-2">Description</th>
                <th className="px-3 py-2">Source</th>
                <th className="px-3 py-2 text-right">Dena hai (Cr)</th>
                <th className="px-3 py-2 text-right">{debitHeading}</th>
                {isAdmin && <th className="px-3 py-2" />}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.entries.length === 0 ? (
                <tr><td colSpan={6} className="px-3 py-6 text-center text-slate-500">No entries{fromDate || toDate ? " in this period" : " yet"}.</td></tr>
              ) : [...shown].reverse().map((e) => (
                <tr key={e.id} className={e.possible_duplicate ? (e.duplicate_checked_by ? "bg-emerald-50" : "bg-amber-100") : ""} title={e.possible_duplicate ? (e.duplicate_checked_by ? `Checked and correct, by ${e.duplicate_checked_by}` : "Same amount entered more than once - check if this is a mistake") : undefined}>
                  <td className="px-3 py-2 text-xs">{fmtDate(e.entry_date)}</td>
                  <td className="px-3 py-2">
                    {canOpenOrder && ORDER_SOURCES.includes(e.source_type) && e.source_id ? (
                      <Link to={`/orders/${e.source_id}`} className="text-brand-600 hover:underline" title="Open the order">{e.description}</Link>
                    ) : e.description}
                    {e.possible_duplicate && !e.duplicate_checked_by && (<span className="ml-2 rounded-full bg-amber-500 px-2 py-0.5 text-[10px] font-semibold text-white">{e.possible_duplicate === "same_reference" ? "Same reference and amount - check" : "Same amount, same day - check"}</span>)}
                    {e.possible_duplicate && e.duplicate_checked_by && (<span className="ml-2 rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white">✓ Checked, correct — {e.duplicate_checked_by}</span>)}
                    {e.possible_duplicate && !e.duplicate_checked_by && canCheckDuplicates && (
                      <button type="button" disabled={busy} onClick={() => markCorrect(e)} className="ml-2 rounded-md border border-emerald-600 bg-white px-2 py-0.5 text-[10px] font-semibold text-emerald-700 hover:bg-emerald-50">Mark correct</button>
                    )}
                  </td>
                  <td className="px-3 py-2 text-xs text-slate-500">{e.source_type.replace(/_/g, " ")}</td>
                  <td className="px-3 py-2 text-right font-mono text-rose-700">{e.entry_type === "credit" ? fmtMoney(e.amount) : ""}</td>
                  <td className="px-3 py-2 text-right font-mono text-emerald-700">
                    {e.entry_type === "debit" ? fmtMoney(e.amount) : ""}
                    {e.audit_bypassed && (
                      <span className="ml-1 inline-flex rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 font-sans text-xs font-bold text-amber-700" title="An Admin posted this directly, skipping the Audit queue">
                        ⚠ Unaudited
                      </span>
                    )}
                  </td>
                  {isAdmin && (
                    <td className="px-3 py-2 text-right text-xs">
                      {e.deletable ? (
                        <button type="button" onClick={() => { setDeleting(e); setDeleteReason(""); setDeleteErr(""); }} className="rounded-md border border-rose-300 px-2 py-1 font-medium text-rose-700">Delete</button>
                      ) : (
                        <span className="text-slate-400">{e.source_type === "opening" ? "Edit the opening balance above" : "Delete it from the order"}</span>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
            {shown.length > 0 && (
              <tfoot className="border-t-2 border-slate-300 bg-slate-50 font-semibold">
                <tr>
                  <td className="px-3 py-2" colSpan={3}>Total{fromDate || toDate ? " for this period" : ""}</td>
                  <td className="px-3 py-2 text-right font-mono text-rose-700">{fmtMoney(periodCredit)}</td>
                  <td className="px-3 py-2 text-right font-mono text-emerald-700">{fmtMoney(periodDebit)}</td>
                  {isAdmin && <td />}
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      </div>
      {canPrint && (
        <div id="ledger-print" className="hidden">
          <style>{"@media print { body * { visibility: hidden !important; } #ledger-print, #ledger-print * { visibility: visible !important; } #ledger-print { display: block !important; position: absolute; left: 0; top: 0; width: 100%; color: #000; font-size: 12px; } @page { margin: 12mm; } }"}</style>
          <h2 style={{ fontSize: 18, fontWeight: 700 }}>INDcool — Ledger statement</h2>
          <p style={{ marginTop: 4 }}><b>{data.name}</b> ({partyType === "vendor" ? "Vendor" : "Engineer"})</p>
          <p>Period: {periodText}</p>
          <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 10 }}>
            <thead>
              <tr style={{ borderBottom: "2px solid #000" }}>
                <th style={{ textAlign: "left", padding: 4 }}>Date</th>
                <th style={{ textAlign: "left", padding: 4 }}>Description</th>
                <th style={{ textAlign: "right", padding: 4 }}>Dena hai (Cr)</th>
                <th style={{ textAlign: "right", padding: 4 }}>{debitHeading}</th>
              </tr>
            </thead>
            <tbody>
              {fromDate && (
                <tr style={{ borderBottom: "1px solid #999" }}>
                  <td style={{ padding: 4 }}>{fmtDate(fromDate)}</td>
                  <td style={{ padding: 4 }}><i>Brought forward from before this period</i></td>
                  <td style={{ padding: 4, textAlign: "right" }}>{broughtForward > 0 ? fmtMoney(broughtForward) : ""}</td>
                  <td style={{ padding: 4, textAlign: "right" }}>{broughtForward < 0 ? fmtMoney(-broughtForward) : ""}</td>
                </tr>
              )}
              {shown.map((e) => (
                <tr key={e.id} style={{ borderBottom: "1px solid #ccc" }}>
                  <td style={{ padding: 4 }}>{fmtDate(e.entry_date)}</td>
                  <td style={{ padding: 4 }}>{e.description}</td>
                  <td style={{ padding: 4, textAlign: "right" }}>{e.entry_type === "credit" ? fmtMoney(e.amount) : ""}</td>
                  <td style={{ padding: 4, textAlign: "right" }}>{e.entry_type === "debit" ? fmtMoney(e.amount) : ""}</td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr style={{ borderTop: "2px solid #000", fontWeight: 700 }}>
                <td style={{ padding: 4 }} colSpan={2}>Total for this period</td>
                <td style={{ padding: 4, textAlign: "right" }}>{fmtMoney(periodCredit)}</td>
                <td style={{ padding: 4, textAlign: "right" }}>{fmtMoney(periodDebit)}</td>
              </tr>
            </tfoot>
          </table>
          <p style={{ marginTop: 10, fontWeight: 700 }}>Balance at the end of this period: {side(closing)}</p>
          <p style={{ marginTop: 14, fontSize: 10, color: "#555" }}>Printed from INDcool CRM on {fmtDate(new Date().toISOString())}</p>
        </div>
      )}
      {deleting && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <div className="w-full max-w-md rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-base font-semibold text-slate-900">Delete this entry for good?</h3>
            <p className="mt-1 text-sm text-slate-700"><b>{deleting.description}</b> · {fmtMoney(deleting.amount)}</p>
            <p className="mt-1 rounded-md bg-rose-50 px-3 py-2 text-xs text-rose-700">It leaves the ledger, the balance and every print. This cannot be undone.</p>
            <label className="mt-3 block text-xs font-semibold uppercase tracking-wide text-slate-500">Reason (required)</label>
            <textarea value={deleteReason} onChange={(e) => { setDeleteReason(e.target.value); setDeleteErr(""); }} rows={3} className={inputClass()} placeholder="e.g. Entered twice by mistake" />
            {deleteErr && <p role="alert" className="mt-1 text-xs text-rose-700">{deleteErr}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={() => setDeleting(null)} disabled={busy} className="rounded-md border border-slate-300 px-4 py-2 text-sm text-slate-700">Cancel</button>
              <button type="button" onClick={confirmDelete} disabled={busy} className="rounded-md bg-rose-600 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? "Deleting…" : "Delete entry"}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
