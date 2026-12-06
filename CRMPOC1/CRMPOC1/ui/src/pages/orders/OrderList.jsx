import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import Modal from "../../components/Modal.jsx";
import DateRangeFilter, { DateRangeTag } from "../../components/DateRangeFilter.jsx";
import RegisteredCell from "../../components/RegisteredCell.jsx";
import Pagination from "../../components/Pagination.jsx";
import OrderSearchBar from "../../components/orders/OrderSearchBar.jsx";
import ParcelIntro from "../../components/ParcelIntro.jsx";
import { packOrder } from "../../components/parcelPack.js";
import { ordersApi } from "../../api/orders.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { fmtIST } from "../../utils/time.js";
import { BUYER_TYPES_BY_MARKET, buyerTypeLabel, hasBuyerTypes } from "../../constants/buyerTypes.js";

const ORDER_STATUSES = ["Pending", "Shipped", "In Transit", "Delivered", "Returned", "Cancelled"];

// the tiles above the list: each is a status, in its own colour (Pending is red)
const TILES = [
  { key: "", label: "Total orders", sub: "all statuses", color: "#334155", tint: "#f1f5f9" },
  { key: "Pending", label: "Pending", sub: "not shipped yet", color: "#dc2626", tint: "#fef2f2" },
  { key: "Shipped", label: "Shipped", sub: "left the vendor", color: "#2563eb", tint: "#eff6ff" },
  { key: "In Transit", label: "In Transit", sub: "on the way", color: "#ea580c", tint: "#fff7ed" },
  { key: "Delivered", label: "Delivered", sub: "reached the customer", color: "#16a34a", tint: "#f0fdf4" },
  { key: "Returned", label: "Returned", sub: "came back", color: "#6b7280", tint: "#f3f4f6" },
];
const EMPTY_BOXES = { order_id: "", order_no: "", vendor_id: "", mobile: "", email: "" };

const STATUS_BADGE = {
  Pending: "bg-amber-100 text-amber-700",
  Shipped: "bg-indigo-100 text-indigo-700",
  "In Transit": "bg-blue-100 text-blue-700",
  Delivered: "bg-green-100 text-green-700",
  Returned: "bg-red-100 text-red-700",
  Cancelled: "bg-slate-200 text-slate-600",
};

function StatusBadge({ value }) {
  const cls = STATUS_BADGE[value] || "bg-slate-100 text-slate-600";
  return (
    <span className={`inline-block whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-semibold leading-snug ${cls}`}>
      {value}
    </span>
  );
}

const ORDER_TABLE_COL = {
  id: "w-14 whitespace-nowrap px-3 py-2",
  orderNo: "min-w-[12rem] whitespace-nowrap px-3 py-2",
  date: "whitespace-nowrap px-3 py-2",
  oem: "hidden max-w-[7rem] truncate px-3 py-2 lg:table-cell",
  status: "min-w-[7.5rem] whitespace-nowrap px-3 py-2",
  vendor: "max-w-[9rem] truncate px-3 py-2",
  courier: "hidden max-w-[6rem] truncate px-3 py-2 xl:table-cell",
  customer: "min-w-[8rem] max-w-[11rem] px-3 py-2",
  city: "hidden max-w-[6rem] truncate px-3 py-2 md:table-cell",
  exp: "hidden whitespace-nowrap px-3 py-2 lg:table-cell",
  actions: "min-w-[11.5rem] whitespace-nowrap px-3 py-2 text-right",
};

function fmtDate(s) {
  if (!s) return "-";
  try { return fmtIST(s, "Date"); } catch { return s; }
}

function buildFileUrl(path) {
  if (!path) return null;
  if (/^https?:\/\//i.test(path)) return path;
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return new URL(normalized, import.meta.env.VITE_API_BASE_URL || window.location.origin).toString();
}

function fileNameFromPath(path) {
  if (!path) return "order-document";
  const parts = path.split("/");
  return parts[parts.length - 1] || "order-document";
}

function SpinnerLabel({ label = "Loading..." }) {
  return (
    <span className="inline-flex items-center gap-2 text-slate-500">
      <span className="inline-block animate-spin">|</span>
      <span>{label}</span>
    </span>
  );
}

function ViewIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

function EditIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 20h9" />
      <path d="m16.5 3.5 4 4L7 21l-4 1 1-4L16.5 3.5Z" />
    </svg>
  );
}

function DeleteIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 6h18" />
      <path d="M8 6V4h8v2" />
      <path d="M19 6l-1 14H6L5 6" />
      <path d="M10 11v6" />
      <path d="M14 11v6" />
    </svg>
  );
}

const MARKET_OPTIONS = [
  { value: "gem", label: "GeM" },
  { value: "csd", label: "CSD" },
  { value: "retail", label: "Retail" },
  { value: "spare", label: "Spare parts" },
  { value: "dealer", label: "Dealer" },
  { value: "tender", label: "State tender" },
  { value: "corp", label: "Corporate / project" },
  { value: "export", label: "Export" },
];
export default function OrderList() {
  const navigate = useNavigate();
  const openOrder = (o) => packOrder(o.order_no || `Order ${o.id}`, () => navigate(`/orders/${o.id}`));
  const { user } = useAuth();
  const orderPermission = (Array.isArray(user?.permissions) ? user.permissions : [])
    .find((permission) => permission.module === "orders");
  const canCreateOrders = Boolean(orderPermission?.can_create);
  const canEditOrders = Boolean(orderPermission?.can_edit);
  const canDeleteOrders = Boolean(orderPermission?.can_delete);
  const canExportOrders = Boolean(orderPermission?.can_export);
  const listRequestRef = useRef(0);

  const [data, setData] = useState({ items: [], total: 0 });
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [activeSearch, setActiveSearch] = useState("");
  const [filters, setFilters] = useState({ status: "", date_from: "", date_to: "", market: "", csd_tier: "" });
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(100);
  const [confirmDelete, setConfirmDelete] = useState(null);
  // the separate search boxes: typing waits for a short pause before it searches
  const [typed, setTyped] = useState(EMPTY_BOXES);
  const [boxes, setBoxes] = useState(EMPTY_BOXES);
  const [vendors, setVendors] = useState([]);
  const [counts, setCounts] = useState(null);
  useEffect(() => {
    const timer = setTimeout(() => { setBoxes(typed); setPage(1); }, 350);
    return () => clearTimeout(timer);
  }, [typed]);
  useEffect(() => { ordersApi.vendors().then((v) => setVendors(Array.isArray(v) ? v : [])).catch(() => setVendors([])); }, []);
  const idText = boxes.order_id.trim();
  const idNumber = /^\d+$/.test(idText) ? parseInt(idText, 10) : undefined;

  const params = useMemo(() => ({
    page,
    per_page: perPage,
    status: filters.status || undefined,
    search: activeSearch || undefined,
    date_from: filters.date_from || undefined,
    date_to: filters.date_to || undefined,
    market: filters.market || undefined,
    csd_tier: filters.csd_tier || undefined,
    order_id: idNumber,
    // text typed into the ID box that is not a number is looked up as an order number
    order_no: boxes.order_no.trim() || (idText && idNumber === undefined ? idText : undefined),
    vendor_id: boxes.vendor_id || undefined,
    mobile: boxes.mobile.trim() || undefined,
    email: boxes.email.trim() || undefined,
  }), [page, perPage, filters.status, filters.date_from, filters.date_to, filters.market, filters.csd_tier, activeSearch, boxes, idNumber, idText]);

  // the tiles follow every filter except the status itself, so a tile equals the rows shown when it is pressed
  useEffect(() => {
    const { page: _p, per_page: _pp, status: _s, ...rest } = params;
    let active = true;
    ordersApi.statusCounts(rest).then((c) => { if (active) setCounts(c); }).catch(() => { if (active) setCounts(null); });
    return () => { active = false; };
  }, [params.search, params.date_from, params.date_to, params.market, params.csd_tier, params.order_id, params.order_no, params.vendor_id, params.mobile, params.email, data.total]);

  async function load() {
    const requestId = ++listRequestRef.current;
    setLoading(true);
    setErr("");
    try {
      const result = await ordersApi.list(params);
      if (requestId !== listRequestRef.current) return;
      setData(result);
    } catch (e) {
      if (requestId !== listRequestRef.current) return;
      setErr(e.response?.data?.detail || "Failed to load orders");
    } finally {
      if (requestId === listRequestRef.current) {
        setLoading(false);
      }
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [params]);

  function applyStatus(value) {
    setFilters((f) => ({ ...f, status: value }));
    setPage(1);
  }

  function selectSuggestion(item, searchValue) {
    setSearchInput(searchValue);
    setActiveSearch(searchValue);
    setPage(1);
  }

  function handleDebouncedSearch(value) {
    setPage(1);
    setActiveSearch(value);
  }

  async function doDelete() {
    if (!confirmDelete) return;
    try {
      await ordersApi.remove(confirmDelete.id);
      setConfirmDelete(null);
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Failed to delete");
    }
  }

  function exportCsv() {
    const url = ordersApi.exportUrl({
      status: filters.status || undefined,
      search: activeSearch || undefined,
      date_from: filters.date_from || undefined,
      date_to: filters.date_to || undefined,
      market: filters.market || undefined,
      csd_tier: filters.csd_tier || undefined,
      order_id: params.order_id,
      order_no: params.order_no,
      vendor_id: params.vendor_id,
      mobile: params.mobile,
      email: params.email,
    });
    const token = localStorage.getItem("indcool_token");
    const requestUrl = url.startsWith("http") ? url : `${window.location.origin}${url}`;
    fetch(requestUrl, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => r.blob())
      .then((blob) => {
        const a = document.createElement("a");
        const obj = URL.createObjectURL(blob);
        a.href = obj;
        a.download = `orders_${new Date().toISOString().slice(0, 10)}.csv`;
        a.click();
        URL.revokeObjectURL(obj);
      });
  }

  return (
    <div className="space-y-4">
      <ParcelIntro />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold text-slate-800">Order List</h1>
        <div className="flex gap-2">
          {canExportOrders && (
            <button
              onClick={exportCsv}
              disabled={loading}
              className="rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
            >
              Export CSV
            </button>
          )}
          {canCreateOrders && (
            <Link
              to="/orders/new"
              className="rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700"
            >
              + New Order
            </Link>
          )}
        </div>
      </div>

      {counts && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
          {TILES.map((t) => {
            const value = t.key ? counts.counts?.[t.key] ?? 0 : counts.total;
            const on = filters.status === t.key;
            return (
              <button
                key={t.label}
                type="button"
                onClick={() => applyStatus(on ? "" : t.key)}
                className="rounded-xl border-2 bg-white p-3 text-left shadow-sm transition hover:shadow-md"
                style={{ borderTop: `5px solid ${t.color}`, borderColor: on ? t.color : undefined, backgroundColor: on ? t.tint : undefined }}
                aria-pressed={on}
              >
                <div className="text-[11px] font-bold uppercase tracking-wide text-slate-500">{t.label}</div>
                <div className="text-2xl font-extrabold leading-tight" style={{ color: t.color }}>{value}</div>
                <div className="text-[11px] text-slate-500">{t.sub}</div>
              </button>
            );
          })}
        </div>
      )}

      <div className="rounded-lg bg-white p-4 shadow-sm">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <OrderSearchBar
            className="md:col-span-2"
            value={searchInput}
            onChange={setSearchInput}
            onDebouncedSearch={handleDebouncedSearch}
            onSelect={selectSuggestion}
          />
          <select
            value={filters.status}
            onChange={(e) => applyStatus(e.target.value)}
            disabled={loading}
            className="rounded-md border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:bg-slate-50"
          >
            <option value="">All statuses</option>
            {ORDER_STATUSES.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </div>
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
          <input value={typed.order_id} onChange={(e) => setTyped((b) => ({ ...b, order_id: e.target.value }))} placeholder="Order ID" aria-label="Order ID" className="rounded-md border border-slate-300 px-3 py-2 text-sm" />
          <input value={typed.order_no} onChange={(e) => setTyped((b) => ({ ...b, order_no: e.target.value }))} placeholder="Order no / GeM no" aria-label="Order number" className="rounded-md border border-slate-300 px-3 py-2 text-sm" />
          <select value={typed.vendor_id} onChange={(e) => setTyped((b) => ({ ...b, vendor_id: e.target.value }))} aria-label="Vendor" className="rounded-md border border-slate-300 px-3 py-2 text-sm">
            <option value="">All vendors</option>
            {vendors.map((v) => <option key={v.id} value={v.id}>{v.name_of_firm || v.name}</option>)}
          </select>
          <input value={typed.mobile} onChange={(e) => setTyped((b) => ({ ...b, mobile: e.target.value }))} placeholder="Customer mobile" aria-label="Customer mobile" className="rounded-md border border-slate-300 px-3 py-2 text-sm" />
          <input value={typed.email} onChange={(e) => setTyped((b) => ({ ...b, email: e.target.value }))} placeholder="Customer email" aria-label="Customer email" className="rounded-md border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          <select
            value={filters.market}
            onChange={(e) => { setFilters((f) => ({ ...f, market: e.target.value, csd_tier: "" })); setPage(1); }}
            disabled={loading}
            className="rounded-md border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:bg-slate-50"
          >
            <option value="">All markets</option>
            {MARKET_OPTIONS.map((m) => (
              <option key={m.value} value={m.value}>{m.label}</option>
            ))}
          </select>
          {hasBuyerTypes(filters.market) && (
            <select
              value={filters.csd_tier}
              onChange={(e) => { setFilters((f) => ({ ...f, csd_tier: e.target.value })); setPage(1); }}
              disabled={loading}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm disabled:cursor-not-allowed disabled:bg-slate-50"
            >
              <option value="">Any buyer type</option>
              {[...BUYER_TYPES_BY_MARKET[filters.market], { value: "unset", label: "Unset -- needs a look" }].map((t) => (
                <option key={t.value} value={t.value}>{t.label}</option>
              ))}
            </select>
          )}
        </div>
        <div className="mt-3">
          <DateRangeFilter from={filters.date_from} to={filters.date_to} onChange={(a, b) => { setFilters((f) => ({ ...f, date_from: a, date_to: b })); setPage(1); }} />
        </div>
      </div>
      <DateRangeTag from={filters.date_from} to={filters.date_to} onClear={() => { setFilters((f) => ({ ...f, date_from: "", date_to: "" })); setPage(1); }} count={data.total} />

      {err && (
        <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>
      )}

      <div className="crm-scroll rounded-lg bg-white shadow-sm">
        <table className="w-full min-w-[1160px] text-sm">
          <thead className="bg-slate-100 text-left text-slate-700">
            <tr>
              <th className={ORDER_TABLE_COL.id}>ID</th>
              <th className={ORDER_TABLE_COL.orderNo}>Order No</th>
              <th className={ORDER_TABLE_COL.date}>Date</th>
              <th className="whitespace-nowrap bg-sky-50 px-3 py-2 text-indcool-navy">Registered</th>
              <th className={ORDER_TABLE_COL.oem}>OEM Bill</th>
              <th className={ORDER_TABLE_COL.status}>Status</th>
              <th className={ORDER_TABLE_COL.vendor}>Vendor Name</th>
              <th className={ORDER_TABLE_COL.courier}>Courier</th>
              <th className={ORDER_TABLE_COL.customer}>Customer</th>
              <th className={ORDER_TABLE_COL.city}>City</th>
              <th className={ORDER_TABLE_COL.exp}>Exp. Delivery</th>
              <th className={ORDER_TABLE_COL.actions}>Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {loading && (
              <tr>
                <td colSpan={12} className="px-3 py-6 text-center">
                  <SpinnerLabel label="Loading orders..." />
                </td>
              </tr>
            )}
            {!loading && data.items.length === 0 && (
              <tr>
                <td colSpan={12} className="px-3 py-6 text-center text-slate-500">No orders found.</td>
              </tr>
            )}
            {!loading && data.items.map((o) => (
              <tr
                key={o.id}
                className="cursor-pointer hover:bg-slate-50"
                onClick={(e) => {
                  if (e.target.closest("a, button, input, select, textarea")) return;
                  openOrder(o);
                }}
              >
                {(() => {
                  const orderDocumentUrl = buildFileUrl(o.order_file_path);
                  return (
                    <>
                <td className={`${ORDER_TABLE_COL.id} font-medium text-slate-700`}>{o.id}</td>
                <td className={ORDER_TABLE_COL.orderNo}>
                  <span className="font-mono text-xs font-bold text-slate-800">{o.order_no || "-"}</span>
                </td>
                <td className={`${ORDER_TABLE_COL.date} text-slate-600`}>{fmtDate(o.order_date)}</td>
                <td className="px-3 py-2"><RegisteredCell at={o.created_at} /></td>
                <td className={`${ORDER_TABLE_COL.oem} text-slate-600`} title={o.oem_bill_no || ""}>{o.oem_bill_no || "-"}</td>
                <td className={ORDER_TABLE_COL.status}><StatusBadge value={o.status} /></td>
                <td className={`${ORDER_TABLE_COL.vendor} text-slate-600`} title={o.vendor_name || ""}>{o.vendor_name || "-"}</td>
                <td className={`${ORDER_TABLE_COL.courier} text-slate-600`} title={o.courier_name || ""}>{o.courier_name || "-"}</td>
                <td className={`${ORDER_TABLE_COL.customer} text-slate-600`} title={o.customer_name || ""}>
                  <div className="truncate">{o.customer_name || "-"}</div>
                  {o.market && (
                    <div className="mt-0.5 flex flex-wrap gap-1">
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide text-slate-600">
                        {MARKET_OPTIONS.find((m) => m.value === o.market)?.label || o.market}
                      </span>
                      {hasBuyerTypes(o.market) && (
                        <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wide ${o.csd_tier ? "bg-emerald-100 text-emerald-700" : "bg-amber-100 text-amber-700"}`}>
                          {buyerTypeLabel(o.market, o.csd_tier)?.split(" (")[0] || "Unset"}
                        </span>
                      )}
                    </div>
                  )}
                </td>
                <td className={`${ORDER_TABLE_COL.city} text-slate-600`} title={o.customer_city || ""}>{o.customer_city || "-"}</td>
                <td className={`${ORDER_TABLE_COL.exp} text-slate-600`}>{fmtDate(o.expected_delivery_date)}</td>
                <td className={ORDER_TABLE_COL.actions}>
                  <div className="flex flex-nowrap items-center justify-end gap-1">
                    {orderDocumentUrl && (
                      <>
                        <a
                          title="View document"
                          href={orderDocumentUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="whitespace-nowrap rounded px-1 py-0.5 text-xs text-sky-700 hover:bg-sky-50"
                        >
                          View Doc
                        </a>
                        <a
                          title="Download document"
                          href={orderDocumentUrl}
                          download={fileNameFromPath(o.order_file_path)}
                          className="whitespace-nowrap rounded px-1 py-0.5 text-xs text-emerald-700 hover:bg-emerald-50"
                        >
                          Download
                        </a>
                      </>
                    )}
                    <button
                      title="View"
                      onClick={() => openOrder(o)}
                      className="rounded p-1 text-slate-600 hover:bg-slate-100"
                    >
                      <ViewIcon />
                    </button>
                    {canEditOrders && (
                      <button
                        title="Edit"
                        onClick={() => openOrder(o)}
                        className="rounded p-1 text-slate-600 hover:bg-slate-100"
                      >
                        <EditIcon />
                      </button>
                    )}
                    {canDeleteOrders && (
                      <button
                        title="Delete"
                        onClick={() => setConfirmDelete(o)}
                        className="rounded p-1 text-rose-600 hover:bg-rose-50"
                      >
                        <DeleteIcon />
                      </button>
                    )}
                  </div>
                </td>
                    </>
                  );
                })()}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Pagination
        page={page}
        perPage={perPage}
        total={data.total}
        onPageChange={setPage}
        onPerPageChange={(n) => { setPerPage(n); setPage(1); }}
      />

      <Modal
        open={!!confirmDelete}
        onClose={() => setConfirmDelete(null)}
        title="Delete order?"
      >
        <div className="space-y-4">
          <p className="text-sm text-slate-700">
            This will soft-delete order{" "}
            <span className="font-mono font-semibold">{confirmDelete?.order_no}</span>.
            This action cannot be undone from the UI.
          </p>
          <div className="flex justify-end gap-2">
            <button
              onClick={() => setConfirmDelete(null)}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm"
            >
              Cancel
            </button>
            <button
              onClick={doDelete}
              className="rounded-md bg-rose-600 px-3 py-2 text-sm text-white hover:bg-rose-700"
            >
              Delete
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
