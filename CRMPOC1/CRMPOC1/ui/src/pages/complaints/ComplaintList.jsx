import { hasPermission } from "../../utils/permissions.js";
import { useEffect, useMemo, useRef, useState } from "react";
import DateRangeFilter, { DateRangeTag } from "../../components/DateRangeFilter.jsx";
import RegisteredCell, { registeredParts } from "../../components/RegisteredCell.jsx";
import PriorityBadge from "../../components/complaints/PriorityBadge.jsx";
import { BOUNCED_BUTTON, BounceBadge } from "../../components/EmailBounceNotice.jsx";
import { Link, useNavigate } from "react-router-dom";
import {
  Bar, BarChart, CartesianGrid, Cell,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

import Modal from "../../components/Modal.jsx";
import Pagination from "../../components/Pagination.jsx";
import StatusBadge from "../../components/StatusBadge.jsx";
import ComplaintQuickViewModal from "../../components/complaints/ComplaintQuickViewModal.jsx";
import LinkedRequestCell from "../../components/complaints/LinkedRequestCell.jsx";
import ReferenceChip from "../../components/complaints/ReferenceChip.jsx";
import CallRecordingPlayer from "../../components/CallRecordingPlayer.jsx";
import PageLoader from "../../components/PageLoader.jsx";
import { complaintsApi } from "../../api/complaints.js";
import { servicesApi } from "../../api/services.js";
import { api } from "../../api/client.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { isOperationsAdminRole } from "../../utils/roles.js";
import ComplaintEdit from "./ComplaintEdit.jsx";
import { getComplaintWorkflowStatus } from "../../utils/complaintWorkflowAction.js";
import { fmtIST } from "../../utils/time.js";

const STATUSES   = ["Pending", "Under Process", "In Process", "Resolved", "Rejected"];
const QUERY_TYPES = ["Service", "Installation", "Sales", "Others"];
const ACTIONS    = ["Ask for Invoice", "Request Sent", "Documents Received"];

const ACTION_STYLE = {
  "Ask for Invoice":    "bg-orange-500 text-white border-orange-500",
  "Request Sent":       "bg-blue-500 text-white border-blue-500",
  "Email Already Sent": "bg-blue-500 text-white border-blue-500",
  "Documents Received": "bg-emerald-600 text-white border-emerald-600",
};

// Default action button shown when no prior action recorded, keyed by query_type
// Default action button shown when no prior action recorded, keyed by query_type.
// Business decision: for all complaint types (including legacy imports),
// show "Ask for Invoice" as the default starting action.
const DEFAULT_ACTION = {
  Installation: "Ask for Invoice",
  Service:      "Ask for Invoice",
  Sales:        "Ask for Invoice",
  Others:       "Ask for Invoice",
};

const STAT_CARDS = [
  { key: "pending",       label: "Pending",       edge: "border-t-[#E0A415]",   ring: "ring-amber-300",  filter: "Pending"       },
  { key: "resolved",      label: "Resolved",      edge: "border-t-[#1D9E75]", ring: "ring-emerald-400", filter: "Resolved"      },
  { key: "under_process", label: "Under Process", edge: "border-t-[#378ADD]",     ring: "ring-sky-300",    filter: "Under Process" },
  { key: "rejected",      label: "Rejected",      edge: "border-t-[#D64545]",    ring: "ring-rose-400",   filter: "Rejected"      },
  { key: "in_process",    label: "In Process",    edge: "border-t-[#1E3A78]",   ring: "ring-slate-400",  filter: "In Process"    },
];

const CHART_FILL = {
  Pending: "#fbbf24", Resolved: "#059669",
  "Under Process": "#38bdf8", Rejected: "#e11d48", "In Process": "#64748b",
};

function fmtDate(s) {
  if (!s) return "—";
  try { return fmtIST(s, "Date", "en-IN", { day: "2-digit", month: "2-digit", year: "numeric" }); }
  catch { return s; }
}

function trunc(s, n = 28) {
  if (!s) return "—";
  return s.length > n ? s.slice(0, n) + "…" : s;
}

// Shown when a search finds nothing. A Registered date range is the usual reason, so it can be cleared from here.
function NoMatch({ dates, onClearDates }) {
  return (
    <div>
      <div>No complaints found.</div>
      {dates && (
        <div className="mt-2 text-sm text-slate-500">
          A Registered date range is set, and it may be hiding the complaint.{" "}
          <button type="button" onClick={onClearDates} className="font-semibold text-brand-600 hover:underline">Search all dates</button>
        </div>
      )}
    </div>
  );
}

function FilterField({ label, value, onChange, placeholder, type = "text" }) {
  return (
    <div>
      <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">
        {label}
      </label>
      <input
        type={type}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-base text-slate-700 focus:border-brand-500 focus:outline-none sm:text-sm"
      />
    </div>
  );
}

function CellLabel({ children }) {
  return (
    <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{children}</span>
  );
}

function CardRow({ label, children }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{label}</dt>
      <dd className="break-words text-slate-800">{children}</dd>
    </div>
  );
}

export default function ComplaintList() {
  const { user: permUser } = useAuth();
  const navigate = useNavigate();
  const { user } = useAuth();
  const rawRole = user?.role || "";
  const role = rawRole.toString().trim().toLowerCase();
  const isCallcenter = role === "callcenter";
  const isAdminLike = isOperationsAdminRole(role);
  const isSales =
    role === "sales" ||
    role === "sale" ||
    role === "sales_team" ||
    role === "sales team";

  // Prefer explicit permission flags from backend over hard-coded role checks.
  // This ensures roles like SALES, which have "Edit" enabled for complaints in
  // the role matrix, can actually see the Edit button in the grid.
  const permissions = Array.isArray(user?.permissions) ? user.permissions : [];
  const hasComplaintEditPermission = permissions.includes("complaints.can_edit");

  const canEditComplaints =
    hasComplaintEditPermission ||
    isCallcenter ||
    isAdminLike ||
    isSales;

  const [summary, setSummary]           = useState(null);
  const [data, setData]                 = useState({ items: [], total: 0 });
  const [loading, setLoading]           = useState(false);
  const [err, setErr]                   = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false); // phones: the long filter form starts folded away
  const [filters, setFilters]           = useState({
    id: "", comp_no: "", customer_name: "", email: "", status: "",
    mobile: "", source: "", date_from: "", date_to: "", priority: "", owner: "",
  });
  const [page, setPage]                 = useState(1);
  const [perPage, setPerPage]           = useState(100);
  const [editTarget, setEditTarget]     = useState(null);
  const [actionTarget, setActionTarget] = useState(null);
  const [actionType, setActionType]     = useState(null);
  const [actionRemark, setActionRemark] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [viewTarget, setViewTarget]       = useState(null);
  // Service Manager / Admin / Sub Admin give a complaint's service request to a service team member (its owner).
  // The lookup answers with an empty list for anyone else, so the button only shows for those who may use it.
  const [serviceUsers, setServiceUsers] = useState([]);
  const [ownerTarget, setOwnerTarget]   = useState(null);
  const [ownerId, setOwnerId]           = useState("");
  const [ownerBusy, setOwnerBusy]       = useState(false);
  const [ownerErr, setOwnerErr]         = useState("");
  useEffect(() => {
    api.get("/api/services/lookup/service-users").then((r) => setServiceUsers(Array.isArray(r.data) ? r.data : [])).catch(() => setServiceUsers([]));
  }, []);

  async function saveOwner() {
    if (!ownerTarget || !ownerId) return;
    setOwnerBusy(true);
    setOwnerErr("");
    try {
      await servicesApi.assignServiceUser(ownerTarget.service_request_id, { service_user_id: Number(ownerId), remarks: null });
      setOwnerTarget(null);
      setOwnerId("");
      load();
    } catch (e) {
      setOwnerErr(e.response?.data?.detail || "Could not assign the owner");
    } finally {
      setOwnerBusy(false);
    }
  }

  // Load summary counts for stat cards
  useEffect(() => {
    api.get("/api/dashboard/complaints-summary", { params: { date_from: filters.date_from || undefined, date_to: filters.date_to || undefined } })
      .then((r) => setSummary(r.data))
      .catch(() => {});
  }, [filters.date_from, filters.date_to]); // eslint-disable-line react-hooks/exhaustive-deps

  const params = useMemo(() => {
    const idText = (filters.id || "").trim();
    const idNumber = /^\d+$/.test(idText) ? parseInt(idText, 10) : undefined;
    return {
      page,
      per_page: perPage,
      id: idNumber,
      comp_no: filters.comp_no || (idText && idNumber === undefined ? idText : undefined),
      customer_name: filters.customer_name || undefined,
      mobile: filters.mobile || undefined,
      email: filters.email || undefined,
      status: filters.status || undefined,
      source: filters.source || undefined,
      priority: filters.priority || undefined,
      owner: filters.owner || undefined,
      // an exact ID is found whatever the Registered dates say
      date_from: idNumber ? undefined : (filters.date_from || undefined),
      date_to: idNumber ? undefined : (filters.date_to || undefined),
    };
  }, [page, perPage, filters]);

  // Typing searches after a short pause (not on every key), Enter or the Search button searches at once, and an
  // answer that arrives late for an older search can never replace the list of a newer one.
  const [liveParams, setLiveParams] = useState(params);
  const [refresh, setRefresh] = useState(0);
  const requestNo = useRef(0);

  useEffect(() => {
    const timer = setTimeout(() => setLiveParams(params), 350);
    return () => clearTimeout(timer);
  }, [params]);

  function searchNow() {
    setLiveParams(params);
    setRefresh((n) => n + 1);
  }

  async function load() {
    const mine = ++requestNo.current;
    setLoading(true);
    setErr("");
    try {
      const result = await complaintsApi.list(liveParams);
      if (mine === requestNo.current) setData(result);
    } catch (e) {
      if (mine === requestNo.current) setErr(e.response?.data?.detail || "Failed to load complaints");
    } finally {
      if (mine === requestNo.current) setLoading(false);
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [liveParams, refresh]);

  function patch(key, value) {
    setFilters((f) => ({ ...f, [key]: value }));
    setPage(1);
  }

  function resetFilters() {
    setFilters({ id: "", comp_no: "", customer_name: "", email: "", status: "", mobile: "", source: "", date_from: "", date_to: "", priority: "", owner: "" });
    setPage(1);
  }

  function clickStatCard(filter) {
    setFilters((f) => ({ ...f, status: f.status === filter ? "" : filter }));
    setPage(1);
  }

  async function submitAction() {
    if (!actionTarget || !actionType) return;
    try {
      await complaintsApi.recordAction(actionTarget.id, { action_taken: actionType, remark: actionRemark || null });
      setActionTarget(null); setActionType(null); setActionRemark("");
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Failed to record action");
    }
  }

  async function sendUploadLink(c) {
    const alreadySent = Boolean(c.document_link_sent);
    const bounceNote = c.email_bounced
      ? `WARNING: the last email to ${c.customer_email} BOUNCED (${c.email_bounce_reason || "not delivered"}).\nPlease correct the email address first (Edit).\n\n`
      : "";
    const message = bounceNote + (alreadySent
      ? `The customer upload link was already sent for ${c.comp_no}.\n\nDo you want to send it again to ${c.customer_email}?`
      : `Send the customer upload link for ${c.comp_no} to ${c.customer_email}?`);
    if (!window.confirm(message)) return;
    try {
      await complaintsApi.requestCustomerUploadLink(c.id, alreadySent);
      alert(`Upload link email ${alreadySent ? "resent" : "sent"} to ${c.customer_email}.`);
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Failed to send the upload link");
    }
  }

  async function togglePriority(c) {
    const next = c.priority === "High" ? "Normal" : "High";
    try {
      await complaintsApi.setPriority(c.id, next);
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Could not change the priority");
    }
  }

  async function doDelete() {
    if (!confirmDelete) return;
    try {
      await complaintsApi.remove(confirmDelete.id);
      setConfirmDelete(null);
      setViewTarget(null);
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Failed to delete");
    }
  }

  async function rejectComplaint(complaint) {
    if (!window.confirm(`Reject complaint ${complaint.comp_no}?`)) return;
    try {
      const fd = new FormData();
      fd.append("new_status", "Rejected");
      fd.append("remark", "Rejected by admin");
      await complaintsApi.updateStatus(complaint.id, fd);
      setViewTarget(null);
      load();
    } catch (e) {
      alert(e.response?.data?.detail || "Failed to reject complaint");
    }
  }

  function exportCsv() {
    const url = complaintsApi.exportUrl(params);
    const token = localStorage.getItem("indcool_token");
    fetch(url, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => r.blob())
      .then((blob) => {
        const a = document.createElement("a");
        const obj = URL.createObjectURL(blob);
        a.href = obj;
        a.download = `complaints_${new Date().toISOString().slice(0, 10)}.csv`;
        a.click();
        URL.revokeObjectURL(obj);
      });
  }

  const chartData = summary
    ? STAT_CARDS.map((c) => ({
        name:  c.label,
        value: summary[c.key] ?? 0,
        fill:  CHART_FILL[c.filter] ?? "#94a3b8",
      }))
    : [];

  function shownActionFor(c) {
    // For legacy-imported rows where last_action_taken was stored as
    // "Legacy import", treat that as "no previous action" so that
    // the button shows the normal default (Ask for Invoice).
    const lastAction = c.last_action_taken === "Legacy import" ? null : c.last_action_taken;
    const defaultAct = DEFAULT_ACTION[c.query_type] || "Ask for Invoice";
    return lastAction || defaultAct;
  }

  function renderActionButtons(c, shownAction, big) {
    const size = big ? "min-h-[40px] px-3 py-2 text-sm" : "px-2 py-0.5 text-xs";
    return (
      <>
        <button
          title="View"
          onClick={() => setViewTarget(c)}
          className={big
            ? "min-h-[40px] rounded border border-slate-300 px-3 py-2 text-sm text-slate-700 hover:text-brand-600"
            : "rounded p-1 text-slate-500 hover:text-brand-600"}
        >
          {big ? "👁 View" : "👁"}
        </button>
        {canEditComplaints && (
          <button
            title="Edit"
            onClick={() => setEditTarget(c)}
            className={`rounded border border-slate-300 text-slate-700 hover:bg-slate-50 ${size}`}
          >
            Edit
          </button>
        )}
        {serviceUsers.length > 0 && c.service_request_id && (
          <button
            title="Give this service request to a service team member (the owner)"
            onClick={() => { setOwnerTarget(c); setOwnerId(c.service_owner_id ? String(c.service_owner_id) : ""); setOwnerErr(""); }}
            className={`rounded border font-medium ${c.service_owner_name ? "border-violet-500 bg-violet-50 text-violet-800 hover:bg-violet-100" : "border-violet-300 text-violet-700 hover:bg-violet-50"} ${size}`}
          >
            {c.service_owner_name ? `Owner: ${c.service_owner_name}` : "Assign owner"}
          </button>
        )}
        {canEditComplaints && (
          <button
            title={c.priority === "High" ? "Remove the high priority mark" : "Mark as HIGH priority: it will blink and be shown first"}
            onClick={() => togglePriority(c)}
            className={`rounded border font-medium ${c.priority === "High" ? "border-orange-600 bg-orange-100 text-orange-800 hover:bg-orange-200" : "border-orange-300 text-orange-700 hover:bg-orange-50"} ${size}`}
          >
            {c.priority === "High" ? "Clear priority" : "Mark priority"}
          </button>
        )}
{hasPermission(permUser, "complaints", "can_delete", c.query_type) && (
        <button
          title="Delete"
          onClick={() => setConfirmDelete(c)}
          className={`rounded border border-rose-300 text-rose-700 hover:bg-rose-50 ${size}`}
        >
          Delete
        </button>
)}
        {canEditComplaints && (c.query_type || "").toLowerCase() === "service" && c.customer_email && (
          <button
            title={c.email_bounced ? `Email bounced: ${c.email_bounce_reason || "not delivered"}. Correct the email first.` : "Email the customer document upload link"}
            onClick={() => sendUploadLink(c)}
            className={`rounded border font-medium ${c.email_bounced ? BOUNCED_BUTTON : "border-sky-300 text-sky-800 hover:bg-sky-50"} ${size}`}
          >
            {c.email_bounced ? "Email bounced - fix & resend" : c.document_link_sent ? "Resend link" : "Send link"}
          </button>
        )}
        <button
          onClick={() => { setActionTarget(c); setActionType(shownAction); }}
          className={`inline-block rounded border font-medium leading-snug transition-opacity hover:opacity-80 ${big ? "min-h-[40px] px-3 py-2 text-sm" : "px-2.5 py-1 text-xs"} ${ACTION_STYLE[shownAction] || "bg-slate-100 text-slate-600 border-slate-200"}`}
        >
          {shownAction}
        </button>
      </>
    );
  }

  return (
    <div className="space-y-4">

      {/* ── Page Header ── */}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-slate-200 pb-3">
        <h1 className="text-xl font-semibold text-slate-800">
          Complaint Dashboard
          <span className="ml-2 text-sm font-normal text-slate-400">Overview</span>
        </h1>
        <nav className="flex items-center gap-1.5 text-xs text-slate-500">
          <span className="text-brand-600">🏠</span>
          <span>/</span>
          <span>Complaints</span>
        </nav>
        <div
          onClick={() => patch("priority", filters.priority === "High" ? "" : "High")}
          title="Click to show only the high priority complaints (click again to show all)"
          className={`min-w-[130px] basis-full cursor-pointer overflow-hidden rounded-lg border-t-4 border-orange-500 sm:basis-0 sm:flex-1 bg-white shadow transition-transform hover:-translate-y-0.5 hover:shadow-md ${filters.priority === "High" ? "ring-2 ring-orange-400 ring-offset-1" : ""}`}
        >
          <div className="px-3 py-2">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-orange-700">
              {(data.high_priority_total || 0) > 0 && <span className="prio-dot-orange" />}
              High Priority
            </div>
            <div className="text-2xl font-bold text-slate-800">{data.high_priority_total || 0}</div>
            <div className="text-xs text-slate-400">Complaints</div>
          </div>
        </div>
      </div>

      {/* ── Stat Cards ── */}
      <div className="grid grid-cols-3 gap-2 sm:flex sm:flex-wrap sm:gap-3">
        {STAT_CARDS.map((card) => (
          <div
            key={card.key}
            onClick={() => clickStatCard(card.filter)}
            className={`min-w-0 cursor-pointer sm:min-w-[130px] sm:flex-1 overflow-hidden rounded-lg border-t-4 bg-white shadow transition-transform hover:-translate-y-0.5 hover:shadow-md ${card.edge} ${filters.status === card.filter ? `ring-2 ring-offset-1 ${card.ring}` : ""}`}
          >
            <div className="px-2 pt-1.5 text-xs font-semibold text-slate-500 sm:px-3 sm:pt-2">
              {card.label}
            </div>
            <div className="px-2 pb-2 pt-0.5 sm:px-3 sm:pb-3 sm:pt-1">
              <p className="text-xl font-bold text-indcool-navy sm:text-2xl">{summary?.[card.key] ?? "—"}</p>
              <p className="mt-0.5 hidden text-xs text-slate-400 sm:block">Complaints</p>
            </div>
          </div>
        ))}
      </div>

      {/* ── Filter Box (always visible) ── */}
      <div className="rounded bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
          <h3 className="text-sm font-semibold text-slate-600">Filter</h3>
          <button
            type="button"
            onClick={() => setFiltersOpen((o) => !o)}
            className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-700 sm:hidden"
          >
            {filtersOpen ? "Hide filters" : "Show filters"}
          </button>
          <div className="flex gap-2">
            <button
              onClick={exportCsv}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
            >
              Export CSV
            </button>
            <Link
              to="/complaints/new"
              className="rounded bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700"
            >
              + New Complaint
            </Link>
          </div>
        </div>

        <div className={`space-y-3 ${filtersOpen ? "" : "hidden sm:block"}`} onKeyDown={(e) => { if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); searchNow(); } }}>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            <FilterField label="ID" value={filters.id} onChange={(v) => patch("id", v)} placeholder="ID" />
            <FilterField label="Service Request Number" value={filters.comp_no} onChange={(v) => patch("comp_no", v)} placeholder="Ref No" />
            <FilterField label="Customer Name" value={filters.customer_name} onChange={(v) => patch("customer_name", v)} placeholder="Customer Name" />
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">
                Select Status
              </label>
              <select
                value={filters.status}
                onChange={(e) => patch("status", e.target.value)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-base text-slate-700 sm:text-sm"
              >
                <option value="">-- Select --</option>
                {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
            <FilterField label="Customer Mobile Number" value={filters.mobile} onChange={(v) => patch("mobile", v)} placeholder="Mobile" />
            <FilterField label="Customer Email" value={filters.email} onChange={(v) => patch("email", v)} placeholder="Email" />
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">
                Select Created By
              </label>
              <select
                value={filters.source}
                onChange={(e) => patch("source", e.target.value)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-base text-slate-700 sm:text-sm"
              >
                <option value="">-- Select --</option>
                <option value="callcenter">callcenter</option>
                <option value="indcool">indcool</option>
                <option value="public">Public User</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-orange-700">
                Priority
              </label>
              <select
                value={filters.priority}
                onChange={(e) => patch("priority", e.target.value)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-base text-slate-700 sm:text-sm"
              >
                <option value="">-- All --</option>
                <option value="High">High priority</option>
                <option value="Normal">Normal</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">Registered</label>
              <DateRangeFilter from={filters.date_from} to={filters.date_to} onChange={(a, b) => { patch("date_from", a); patch("date_to", b); }} />
            </div>
            {serviceUsers.length > 0 && (
              <div>
                <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-violet-700">Owner (service team)</label>
                <select
                  value={filters.owner}
                  onChange={(e) => patch("owner", e.target.value)}
                  className="w-full rounded border border-violet-300 bg-violet-50 px-2.5 py-1.5 text-base text-slate-700 sm:text-sm"
                >
                  <option value="">-- All owners --</option>
                  <option value="none">Not given yet</option>
                  {serviceUsers.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
                </select>
              </div>
            )}
          </div>
          <div className="flex gap-2">
            <button
              onClick={searchNow}
              className="inline-flex items-center gap-1.5 rounded bg-brand-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-brand-700"
            >
              🔍 Search
            </button>
            <button
              onClick={resetFilters}
              className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-4 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
            >
              ↺ Reset
            </button>
          </div>
        </div>
      </div>

      {err && (
        <div className="rounded bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>
      )}

      {/* ── Table (wide screens): every field visible, no sideways scrolling ── */}
      <div className="hidden rounded bg-white shadow-sm xl:block">
        <table className="w-full table-fixed text-xs">
          <colgroup>
            <col style={{ width: "11%" }} />
            <col style={{ width: "9%" }} />
            <col style={{ width: "13%" }} />
            <col style={{ width: "10%" }} />
            <col style={{ width: "11%" }} />
            <col style={{ width: "13%" }} />
            <col style={{ width: "9%" }} />
            <col style={{ width: "6%" }} />
            <col style={{ width: "18%" }} />
          </colgroup>
          <thead className="text-left">
            <tr>
              {[
                "Id / Ref No",
                "Registered",
                "Customer Name / Mobile / Email",
                "Status / Status Date",
                "Query Type / Linked Request",
                "Model Details / Problem Description / Remark",
                "Assigned Engineer / Customer Address",
                "Created By",
                "Action",
              ].map((h) => (
                <th
                  key={h}
                  className="sticky -top-6 z-20 bg-indcool-navy px-3 py-3 align-bottom text-[13px] font-bold leading-snug text-white shadow-[0_3px_6px_-1px_rgba(15,23,42,0.45)]"
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {loading && (
              <tr>
                <td colSpan={9}><PageLoader /></td>
              </tr>
            )}
            {!loading && data.items.length === 0 && (
              <tr>
                <td colSpan={9} className="py-10 text-center text-slate-400"><NoMatch dates={Boolean(filters.date_from || filters.date_to)} onClearDates={() => { setFilters((f) => ({ ...f, date_from: "", date_to: "" })); setPage(1); }} /></td>
              </tr>
            )}
            {!loading && data.items.map((c) => {
              const shownAction = shownActionFor(c);
              return (
                <tr key={c.id} className={`align-top transition-colors ${c.email_bounced ? "bg-red-50 hover:bg-red-100/70" : "hover:bg-sky-50/40"} ${c.priority === "High" ? "prio-row" : ""}`}>
                  <td className="space-y-1 px-3 py-2">
                    <div className="font-medium tabular-nums text-slate-700">
                      <CellLabel>Id</CellLabel> {c.id}
                    </div>
                    <ReferenceChip
                      label={c.comp_no}
                      title={`Complaint ${c.comp_no}`}
                      asButton
                      onClick={() => setViewTarget(c)}
                    />
                    {c.priority === "High" && <div><PriorityBadge at={c.priority_at} /></div>}
                    {c.recording_call_id && <div className="pt-1"><CallRecordingPlayer callId={c.recording_call_id} icon /></div>}
                  </td>
                  <td className="px-3 py-2"><RegisteredCell at={c.created_at} /></td>
                  <td className="space-y-1 break-words px-3 py-2">
                    <div className="font-medium text-slate-800">{c.customer_name || "—"}</div>
                    <div className="tabular-nums"><CellLabel>Mobile</CellLabel> {c.customer_mobile || "—"}</div>
                    <div className={`break-all ${c.email_bounced ? "font-bold text-red-700" : ""}`}><CellLabel>Email</CellLabel> {c.customer_email || "—"}</div>
                    {c.email_bounced && <BounceBadge reason={c.email_bounce_reason} />}
                    {c.email_bounced && c.email_bounce_reason && (
                      <div className="text-[11px] leading-snug text-red-700">{c.email_bounce_reason.split(". Server said")[0]}</div>
                    )}
                  </td>
                  <td className="space-y-1 px-3 py-2">
                    <StatusBadge value={getComplaintWorkflowStatus(c) || c.status} />
                    <div><CellLabel>Status date</CellLabel> {fmtDate(c.status_date)}</div>
                  </td>
                  <td className="space-y-1 px-3 py-2">
                    <div><CellLabel>Type</CellLabel> {c.query_type || "—"}</div>
                    <div>
                      <CellLabel>Linked</CellLabel>{" "}
                      <LinkedRequestCell complaint={c} />
                    </div>
                  </td>
                  <td className="space-y-1 break-words px-3 py-2">
                    <div><CellLabel>Model</CellLabel> {c.model_details || "—"}</div>
                    <div><CellLabel>Problem</CellLabel> {c.problem_description || "—"}</div>
                    <div><CellLabel>Remark</CellLabel> {c.remark || "—"}</div>
                  </td>
                  <td className="space-y-1 break-words px-3 py-2">
                    <div><CellLabel>Engineer</CellLabel> {c.assigned_engineer_name || "—"}</div>
                    {c.service_request_id && <div><CellLabel>Owner</CellLabel> {c.service_owner_name || "—"}</div>}
                    <div><CellLabel>Address</CellLabel> {c.customer_address || "—"}</div>
                  </td>
                  <td className="space-y-1 break-words px-3 py-2">
                    <div><CellLabel>By</CellLabel> {c.created_by_name || "—"}</div>
                  </td>
                  <td className="px-3 py-2">
                    <div className="flex flex-wrap items-center gap-1">{renderActionButtons(c, shownAction, false)}</div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* ── Cards (phones, tablets, small laptops): same fields, same buttons ── */}
      <div className="space-y-3 xl:hidden">
        {loading && (
          <div className="rounded bg-white shadow-sm"><PageLoader /></div>
        )}
        {!loading && data.items.length === 0 && (
          <div className="rounded bg-white py-10 text-center text-slate-400 shadow-sm"><NoMatch dates={Boolean(filters.date_from || filters.date_to)} onClearDates={() => { setFilters((f) => ({ ...f, date_from: "", date_to: "" })); setPage(1); }} /></div>
        )}
        {!loading && data.items.map((c) => {
          const shownAction = shownActionFor(c);
          return (
            <div key={c.id} className={`rounded-lg p-3 shadow-sm ${c.email_bounced ? "border border-red-300 bg-red-50" : "bg-white"} ${c.priority === "High" ? "prio-card" : ""}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-medium tabular-nums text-slate-500">Id {c.id}</span>
                  <ReferenceChip
                    label={c.comp_no}
                    title={`Complaint ${c.comp_no}`}
                    asButton
                    onClick={() => setViewTarget(c)}
                  />
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {c.priority === "High" && <PriorityBadge at={c.priority_at} />}
                  <StatusBadge value={getComplaintWorkflowStatus(c) || c.status} />
                </div>
              </div>
              <dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-2 text-sm sm:grid-cols-2">
                <CardRow label="Customer Name">{c.customer_name || "—"}</CardRow>
                <CardRow label="Mobile">
                  {c.customer_mobile ? (
                    <a href={`tel:${c.customer_mobile}`} className="text-brand-700 underline">{c.customer_mobile}</a>
                  ) : "—"}
                </CardRow>
                <CardRow label="Email">
                  {c.customer_email ? (
                    <a href={`mailto:${c.customer_email}`} className={`break-all underline ${c.email_bounced ? "font-bold text-red-700" : "text-brand-700"}`}>{c.customer_email}</a>
                  ) : "—"}
                  {c.email_bounced && <BounceBadge reason={c.email_bounce_reason} className="ml-2" />}
                </CardRow>
                <CardRow label="Query Type">{c.query_type || "—"}</CardRow>
                <CardRow label="Linked Request"><LinkedRequestCell complaint={c} /></CardRow>
                <CardRow label="Status Date">{fmtDate(c.status_date)}</CardRow>
                <CardRow label="Model Details">{c.model_details || "—"}</CardRow>
                <CardRow label="Problem Description">{c.problem_description || "—"}</CardRow>
                <CardRow label="Remark">{c.remark || "—"}</CardRow>
                <CardRow label="Assigned Engineer">{c.assigned_engineer_name || "—"}</CardRow>
                {c.service_request_id && <CardRow label="Owner">{c.service_owner_name || "—"}</CardRow>}
                <CardRow label="Customer Address">{c.customer_address || "—"}</CardRow>
                <CardRow label="Created By">{c.created_by_name || "—"}</CardRow>
                <CardRow label="Registered">{registeredParts(c.created_at) ? `${registeredParts(c.created_at).date}, ${registeredParts(c.created_at).time} · ${registeredParts(c.created_at).ago}` : "—"}</CardRow>
              </dl>
              <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-100 pt-3">
                {renderActionButtons(c, shownAction, true)}
              </div>
            </div>
          );
        })}
      </div>

      {/* ── Table Footer ── */}
      <Pagination
        page={page}
        perPage={perPage}
        total={data.total}
        onPageChange={setPage}
        onPerPageChange={(n) => { setPerPage(n); setPage(1); }}
      />

      {/* ── Bar Chart ── */}
      <div className="rounded bg-white p-5 shadow-sm">
        <h3 className="mb-4 border-b border-slate-100 pb-2 text-base font-semibold text-slate-700">
          Complaint Status Chart
        </h3>
        <div className="h-72">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chartData} margin={{ top: 4, right: 16, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
              <XAxis dataKey="name" tick={{ fontSize: 12 }} />
              <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
              <Tooltip />
              <Bar dataKey="value" name="Complaints" radius={[3, 3, 0, 0]}>
                {chartData.map((entry, i) => (
                  <Cell key={i} fill={entry.fill} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      <ComplaintQuickViewModal
        complaint={viewTarget}
        open={!!viewTarget}
        onClose={() => setViewTarget(null)}
        isAdminLike={isAdminLike}
        canEdit={canEditComplaints}
        isCallcenter={isCallcenter}
        onEdit={(c) => { setEditTarget(c); setViewTarget(null); }}
        onDelete={(c) => { setConfirmDelete(c); setViewTarget(null); }}
        onReject={rejectComplaint}
      />

      {/* ── Edit Status Modal ── */}
      {editTarget && (
        <ComplaintEdit
          complaint={editTarget}
          onClose={() => setEditTarget(null)}
          onSaved={() => { setEditTarget(null); load(); }}
        />
      )}

      {/* ── Assign owner (service team member) ── */}
      <Modal open={!!ownerTarget} onClose={() => setOwnerTarget(null)} title="Assign owner">
        <div className="space-y-3">
          <p className="text-sm text-slate-600">
            Service request <span className="font-mono">{ownerTarget?.service_request_no}</span> — {ownerTarget?.customer_name}. The owner sees it in their own list and takes it forward.
          </p>
          <div className="grid gap-2">
            {serviceUsers.map((u) => (
              <label key={u.id} className={`flex cursor-pointer items-center gap-3 rounded border px-3 py-2 text-sm ${String(u.id) === ownerId ? "border-violet-500 bg-violet-50" : "border-slate-300 hover:bg-slate-50"}`}>
                <input type="radio" name="owner" value={u.id} checked={String(u.id) === ownerId} onChange={() => setOwnerId(String(u.id))} />
                <span className="font-medium text-slate-800">{u.name}</span>
                {u.phone && <span className="text-xs text-slate-500">{u.phone}</span>}
              </label>
            ))}
          </div>
          {ownerErr && <p className="text-sm text-rose-700">{ownerErr}</p>}
          <div className="flex justify-end gap-2">
            <button onClick={() => setOwnerTarget(null)} className="rounded border border-slate-300 px-3 py-2 text-sm">Cancel</button>
            <button onClick={saveOwner} disabled={!ownerId || ownerBusy} className="rounded bg-violet-700 px-3 py-2 text-sm text-white hover:bg-violet-800 disabled:opacity-50">
              {ownerBusy ? "Saving…" : "Assign owner"}
            </button>
          </div>
        </div>
      </Modal>

      {/* ── Record Action Modal ── */}
      <Modal
        open={!!actionTarget && !!actionType}
        onClose={() => { setActionTarget(null); setActionType(null); setActionRemark(""); }}
        title={`Record action: ${actionType || ""}`}
      >
        <div className="space-y-3">
          <p className="text-sm text-slate-600">
            Complaint <span className="font-mono">{actionTarget?.comp_no}</span> — {actionTarget?.customer_name}
          </p>
          <div className="flex flex-wrap gap-2">
            {ACTIONS.map((a) => (
              <button
                key={a}
                onClick={() => setActionType(a)}
                className={`rounded border px-3 py-1 text-xs font-medium transition-colors ${
                  actionType === a
                    ? ACTION_STYLE[a] || "bg-brand-600 text-white border-brand-600"
                    : "bg-white text-slate-600 border-slate-300 hover:bg-slate-50"
                }`}
              >
                {a}
              </button>
            ))}
          </div>
          <textarea
            value={actionRemark}
            onChange={(e) => setActionRemark(e.target.value)}
            rows={3}
            placeholder="Optional remark"
            className="w-full rounded border border-slate-300 px-3 py-2 text-sm"
          />
          <div className="flex justify-end gap-2">
            <button
              onClick={() => { setActionTarget(null); setActionType(null); setActionRemark(""); }}
              className="rounded border border-slate-300 px-3 py-2 text-sm"
            >
              Cancel
            </button>
            <button
              onClick={submitAction}
              className="rounded bg-brand-600 px-3 py-2 text-sm text-white hover:bg-brand-700"
            >
              Save
            </button>
          </div>
        </div>
      </Modal>

      {/* ── Delete Confirm Modal ── */}
      <Modal
        open={!!confirmDelete}
        onClose={() => setConfirmDelete(null)}
        title="Delete complaint?"
      >
        <div className="space-y-4">
          <p className="text-sm text-slate-700">
            This will soft-delete complaint{" "}
            <span className="font-mono">{confirmDelete?.comp_no}</span>.
          </p>
          <div className="flex justify-end gap-2">
            <button
              onClick={() => setConfirmDelete(null)}
              className="rounded border border-slate-300 px-3 py-2 text-sm"
            >
              Cancel
            </button>
            <button
              onClick={doDelete}
              className="rounded bg-rose-600 px-3 py-2 text-sm text-white hover:bg-rose-700"
            >
              Delete
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
