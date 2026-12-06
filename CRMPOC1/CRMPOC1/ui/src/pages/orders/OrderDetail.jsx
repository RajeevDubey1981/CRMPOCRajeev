import InstallationReturns from "../../components/installations/InstallationReturns.jsx";
import OrderVendorActions from "../../components/orders/OrderVendorActions.jsx";
import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import Modal from "../../components/Modal.jsx";
import ConsigneeAddressesEditor from "../../components/orders/ConsigneeAddressesEditor.jsx";
import ScanSerialsModal from "../../components/orders/ScanSerialsModal.jsx";
import { BarcodeIcon } from "../../components/scan/ScanInput.jsx";
import { unlockAudio } from "../../components/scan/scanFeedback.js";
import VendorOrderLineItemsEditor, {
  collapseOrderItemsToLineItems,
  serializeVendorLineItems,
  validateVendorLineItems,
} from "../../components/orders/VendorOrderLineItemsEditor.jsx";
import { ordersApi } from "../../api/orders.js";
import { installationsApi } from "../../api/installations.js";
import { couriersApi } from "../../api/couriers.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { isOperationsAdminRole, isSystemAdminRole, isSubAdminRole } from "../../utils/roles.js";
import {
  buildOrderItemCsvColumns,
  parseOrderItemCsvHeader,
  rowValuesToCells,
  serialColumnsForCount,
} from "../../utils/orderItemCsv.js";
import { INDIAN_STATES_UTS } from "../../data/indianStates.js";
import InstallationStatusEdit from "../installations/InstallationStatusEdit.jsx";
import { ENGINEER_ASSIGNMENT_HINT, formatEngineerOptionLabel } from "../../utils/engineerAssignment.js";
import { fmtIST } from "../../utils/time.js";
import { VENDOR_NEXT, contactError, shippingProblems, SHIPPED_STATUSES, LRN_STATUSES } from "../../utils/orderRules.js";
import { BUYER_TYPES_BY_MARKET, buyerTypeLabel, hasBuyerTypes } from "../../constants/buyerTypes.js";

const WORK_STARTED_STATUSES = new Set([
  "In Progress", "Completed", "Settlement Pending", "Settlement Approved", "Rejected",
]);

const ORDER_STATUSES = ["Pending", "Shipped", "In Transit", "Delivered", "Returned", "Cancelled"];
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
const MARKET_LABELS = Object.fromEntries(MARKET_OPTIONS.map((o) => [o.value, o.label]));
const VENDOR_POST_SHIPMENT_STATUSES = new Set(["Shipped", "In Transit", "Delivered", "Returned", "Completed"]);
const VENDOR_LOCKED_SHIPMENT_STATUSES = new Set(["Shipped", "In Transit"]);

const BLANK_CONSIGNEE = {
  consignee_name: "",
  contact: "",
  email: "",
  city: "",
  state: "",
  address: "",
};

function mapConsigneesFromOrder(rows) {
  return (rows || []).map((row) => ({
    id: row.id,
    consignee_name: row.consignee_name || "",
    contact: row.contact || "",
    email: row.email || "",
    city: row.city || "",
    state: row.state || "",
    address: row.address || "",
  }));
}

function serializeConsigneesForApi(rows) {
  return (rows || [])
    .filter((row) => row.id || Object.values(row).some((value) => typeof value === "string" && value.trim()))
    .map((row) => ({
      ...(row.id ? { id: row.id } : {}),
      consignee_name: (row.consignee_name || "").trim() || null,
      contact: (row.contact || "").trim() || null,
      email: (row.email || "").trim() || null,
      city: (row.city || "").trim() || null,
      state: (row.state || "").trim() || null,
      address: (row.address || "").trim() || null,
    }));
}

function validateConsigneesForSave(rows) {
  for (let idx = 0; idx < (rows || []).length; idx += 1) {
    const row = rows[idx];
    const label = rows.length > 1 ? `Consignee address ${idx + 1}` : "Consignee address";
    if (!(row.consignee_name || "").trim()) return `${label}: Consignee name is required.`;
    if (!(row.address || "").trim()) return `${label}: Address is required.`;
    if (!row.contact) return `${label}: Mobile number is required.`;
    if (!/^[0-9]{10}$/.test(row.contact)) return `${label}: Mobile number must contain exactly 10 digits (0-9).`;
  }
  return null;
}

function consigneeSummaryLine(addresses) {
  const rows = addresses || [];
  if (!rows.length) return null;
  const names = rows.map((row) => row.consignee_name).filter(Boolean);
  if (names.length === 1) return names[0];
  if (names.length > 1) return `${names.length} consignees (${names.slice(0, 2).join(", ")}${names.length > 2 ? ", …" : ""})`;
  return `${rows.length} consignee address(es)`;
}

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
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${cls}`}>
      {value}
    </span>
  );
}

function Field({ label, value, mono = false, full = false }) {
  return (
    <div className={full ? "md:col-span-2" : ""}>
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`mt-0.5 text-sm text-slate-800 ${mono ? "font-mono" : ""}`}>
        {value != null && value !== "" ? value : <span className="text-slate-400">-</span>}
      </div>
    </div>
  );
}

function fmtDate(s) {
  if (!s) return null;
  try {
    return fmtIST(s, "Date");
  } catch {
    return s;
  }
}

function fmtDateTime(s) {
  if (!s) return null;
  try {
    return fmtIST(s, "String");
  } catch {
    return s;
  }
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

const fieldClass =
  "w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500";
const labelClass = "mb-1 block text-sm font-medium text-slate-700";

function parseCsvText(text) {
  const rows = [];
  let row = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (ch === "\"") {
      if (inQuotes && text[i + 1] === "\"") {
        cell += "\"";
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === "," && !inQuotes) {
      row.push(cell);
      cell = "";
    } else if ((ch === "\n" || ch === "\r") && !inQuotes) {
      if (ch === "\r" && text[i + 1] === "\n") i += 1;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }

  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }

  return rows;
}

function csvEscape(value) {
  const text = value == null ? "" : String(value);
  if (/[",\n\r]/.test(text)) {
    return `"${text.replace(/"/g, "\"\"")}"`;
  }
  return text;
}

function normalizeSerial(value) {
  return (value || "").trim().toLowerCase();
}

function normalizeItemCode(value) {
  return (value || "").trim() || "UNASSIGNED";
}

export default function OrderDetail() {
  const { id } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { user } = useAuth();
  const role = user?.role?.toLowerCase?.() || "";
  const isVendor = role === "vendor";
  const orderPermission = (Array.isArray(user?.permissions) ? user.permissions : [])
    .find((permission) => permission.module === "orders");
  const canUpdateOrder = Boolean(orderPermission?.can_edit);

  const [order, setOrder] = useState(null);
  const isVendorPendingOrder = isVendor && order?.status === "Pending";
  const isVendorShippedOrder = isVendor && VENDOR_POST_SHIPMENT_STATUSES.has(order?.status);
  const canManageOemBill = canUpdateOrder;
  const canVendorEditShippedFields = isVendorShippedOrder;
  const canVendorEditPendingItems = isVendorPendingOrder;
  const canManageItemCsv = canUpdateOrder;
  const canViewInstallationRequest = isOperationsAdminRole(role);
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState(false);
  const [installations, setInstallations] = useState([]);
  const [engineers, setEngineers] = useState([]);
  const [selectedInstIds, setSelectedInstIds] = useState(new Set());
  const [bulkEngineerPick, setBulkEngineerPick] = useState("");
  const [bulkBusy, setBulkBusy] = useState(false);
  const [instErr, setInstErr] = useState("");
  const [instMsg, setInstMsg] = useState("");
  const [progressTarget, setProgressTarget] = useState(null);
  const [progressLoading, setProgressLoading] = useState(false);
  const [editForm, setEditForm] = useState({});
  const [advanceInfo, setAdvanceInfo] = useState(null); // the vendor's advance, for the Bill Amount box
  const [lowBalance, setLowBalance] = useState(false);
  useEffect(() => {
    setLowBalance(false);
    if (!editing || !editForm.vendor_id || user?.role === "vendor") { setAdvanceInfo(null); return undefined; }
    let live = true;
    ordersApi.oemAdvance({ vendor_id: editForm.vendor_id, order_id: id }).then((d) => live && setAdvanceInfo(d)).catch(() => live && setAdvanceInfo(null));
    return () => { live = false; };
  }, [editing, editForm.vendor_id, id, user?.role]);
  const [editErr, setEditErr] = useState("");
  const [editSaving, setEditSaving] = useState(false);
  const [vendors, setVendors] = useState([]);
  const [couriers, setCouriers] = useState([]);
  const [freightCalcOpen, setFreightCalcOpen] = useState(false);
  const [freightCalcForm, setFreightCalcForm] = useState({
    weight_only: false, two_box: false,
    weight_kg: "", length_cm: "", width_cm: "", height_cm: "",
    box2_weight_kg: "", box2_length_cm: "", box2_width_cm: "", box2_height_cm: "",
    destination_pincode: "", is_oda: false,
  });
  const [freightCalcResult, setFreightCalcResult] = useState(null);
  const [freightCalcErr, setFreightCalcErr] = useState("");
  const [freightCalcBusy, setFreightCalcBusy] = useState(false);

  async function runFreightCalc() {
    setFreightCalcErr(""); setFreightCalcResult(null);
    if (!editForm.courier_id) { setFreightCalcErr("Pick a courier first"); return; }
    if (!editForm.customer_state) { setFreightCalcErr("Customer state is required to compute the zone"); return; }
    if (!freightCalcForm.weight_kg) { setFreightCalcErr("Weight is required"); return; }
    const f = freightCalcForm;
    setFreightCalcBusy(true);
    try {
      const result = await couriersApi.calculateFreight(Number(editForm.courier_id), {
        destination_state: editForm.customer_state,
        destination_pincode: f.destination_pincode.trim() || null,
        weight_kg: Number(f.weight_kg),
        weight_only: f.weight_only,
        length_cm: f.weight_only || !f.length_cm ? null : Number(f.length_cm),
        width_cm: f.weight_only || !f.width_cm ? null : Number(f.width_cm),
        height_cm: f.weight_only || !f.height_cm ? null : Number(f.height_cm),
        box2_weight_kg: f.two_box && f.box2_weight_kg ? Number(f.box2_weight_kg) : null,
        box2_length_cm: f.two_box && f.box2_length_cm ? Number(f.box2_length_cm) : null,
        box2_width_cm: f.two_box && f.box2_width_cm ? Number(f.box2_width_cm) : null,
        box2_height_cm: f.two_box && f.box2_height_cm ? Number(f.box2_height_cm) : null,
        is_oda: f.is_oda,
      });
      setFreightCalcResult(result);
    } catch (e) {
      setFreightCalcErr(e.response?.data?.detail || "Calculation failed — does this courier have a saved rate card?");
    } finally {
      setFreightCalcBusy(false);
    }
  }

  function useFreightCalcResult() {
    if (!freightCalcResult) return;
    setEF("freight_amount", freightCalcResult.total);
    setFreightCalcOpen(false);
  }
  const [selectedSerials, setSelectedSerials] = useState(new Set());
  const [submitting, setSubmitting] = useState(false);
  const [submitErr, setSubmitErr] = useState("");
  const [submitMsg, setSubmitMsg] = useState("");
  const [csvBusy, setCsvBusy] = useState(false);
  const [csvMsg, setCsvMsg] = useState("");
  const [csvErr, setCsvErr] = useState("");
  const [importPreview, setImportPreview] = useState(null);
  const [collapsedItemGroups, setCollapsedItemGroups] = useState({});
  const [scanScope, setScanScope] = useState(null);
  const [itemOptions, setItemOptions] = useState([]);
  const [editLineItems, setEditLineItems] = useState([]);
  const [editConsignees, setEditConsignees] = useState([]);
  const canManageConsignees = isVendor || isOperationsAdminRole(role);
  const [consigneeEditing, setConsigneeEditing] = useState(false);
  const [consigneeDrafts, setConsigneeDrafts] = useState([]);
  const [consigneeBusy, setConsigneeBusy] = useState(false);
  const [consigneeError, setConsigneeError] = useState("");
  const [consigneeMessage, setConsigneeMessage] = useState("");
  const [installationPolicyBusy, setInstallationPolicyBusy] = useState(false);
  const [installationPolicyError, setInstallationPolicyError] = useState("");
  const [installationPolicyMessage, setInstallationPolicyMessage] = useState("");
  const isInstallationPolicyAdmin = isSystemAdminRole(role) || isSubAdminRole(role);
  const canEditInstallationPolicy = canManageConsignees && (isInstallationPolicyAdmin
    || ["Pending", "Shipped", "In Transit"].includes(order?.status));

  async function setInstallationNotRequired(checked) {
    setInstallationPolicyBusy(true);
    setInstallationPolicyError("");
    setInstallationPolicyMessage("");
    try {
      setOrder(await ordersApi.updateInstallationRequirement(id, !checked));
      setSelectedSerials(new Set());
      setInstallationPolicyMessage("Installation preference saved.");
    } catch (e) {
      setInstallationPolicyError(e.response?.data?.detail || "Could not save installation preference.");
    } finally {
      setInstallationPolicyBusy(false);
    }
  }

  async function selectConsignee(itemId, value) {
    setConsigneeError("");
    setConsigneeMessage("");
    setConsigneeBusy(true);
    try {
      setOrder(await ordersApi.updateItemConsignee(id, itemId, value ? Number(value) : null));
      setConsigneeMessage("Consignee selection saved.");
    } catch (e) {
      setConsigneeError(e.response?.data?.detail || "Could not save consignee selection.");
    } finally {
      setConsigneeBusy(false);
    }
  }

  async function saveConsignees(e) {
    e.preventDefault();
    const error = validateConsigneesForSave(consigneeDrafts);
    if (error) { setConsigneeError(error); return; }
    setConsigneeError("");
    setConsigneeBusy(true);
    try {
      setOrder(await ordersApi.updateConsignees(id, serializeConsigneesForApi(consigneeDrafts)));
      setConsigneeEditing(false);
      setConsigneeMessage("Consignee addresses saved.");
    } catch (e) {
      setConsigneeError(e.response?.data?.detail || "Could not save consignee addresses.");
    } finally {
      setConsigneeBusy(false);
    }
  }

  async function load() {
    setErr("");
    try {
      setOrder(await ordersApi.get(id));
    } catch (e) {
      setErr(e.response?.data?.detail || "Failed to load order");
    }
  }

  async function loadInstallations() {
    try {
      const resp = await installationsApi.list({ order_id: id, per_page: 200 });
      setInstallations(resp.items || []);
    } catch {
      setInstallations([]);
    }
  }

  useEffect(() => {
    load();
    ordersApi.vendors().then(setVendors).catch(() => {});
    ordersApi.couriers().then(setCouriers).catch(() => {});
    if (!isVendor) {
      loadInstallations();
      installationsApi.engineerAssignmentOptions().then(setEngineers).catch(() => setEngineers([]));
    }
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [id]);

  useEffect(() => {
    // Re-fetch with include_id so a deactivated courier already on this order still shows in the
    // dropdown -- Deactivate only hides a courier from being picked for a NEW order.
    if (order?.courier_id) {
      ordersApi.couriers(order.courier_id).then(setCouriers).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [order?.courier_id]);

  useEffect(() => {
    if (order && searchParams.get("edit") === "1") {
      openEdit();
      const next = new URLSearchParams(searchParams);
      next.delete("edit");
      setSearchParams(next, { replace: true });
    }
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [order]);

  function toggleInstSelected(inst) {
    if (!(inst.status === "Submitted" || inst.status === "Assigned")) return;
    setSelectedInstIds((prev) => {
      const next = new Set(prev);
      if (next.has(inst.id)) next.delete(inst.id);
      else next.add(inst.id);
      return next;
    });
  }

  function installationIdsSelectableInGroup(group) {
    const ids = [];
    for (const item of group.rows) {
      const inst = installationForItem(item);
      if (inst && (inst.status === "Submitted" || inst.status === "Assigned")) {
        ids.push(inst.id);
      }
    }
    return ids;
  }

  function toggleSelectAllInstallationsInGroup(group) {
    const ids = installationIdsSelectableInGroup(group);
    if (!ids.length) return;
    const allSelected = ids.every((id) => selectedInstIds.has(id));
    setSelectedInstIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        ids.forEach((id) => next.delete(id));
      } else {
        ids.forEach((id) => next.add(id));
      }
      return next;
    });
  }

  function serialSelectionKeysForGroup(group, serialType) {
    const keys = [];
    for (const item of group.rows) {
      if (isItemLocked(item)) continue;
      if ((!serialType || serialType === "serial1") && item.serial_no) keys.push(`${item.id}-serial1`);
      if ((!serialType || serialType === "serial2") && item.serial_no_2) keys.push(`${item.id}-serial2`);
    }
    return keys;
  }

  function toggleSelectAllSerialsInGroup(group, serialType = null) {
    if (!canSubmitInstallationRequest) return;
    const keys = serialSelectionKeysForGroup(group, serialType);
    if (!keys.length) return;
    const allSelected = keys.every((key) => selectedSerials.has(key));
    setSubmitErr("");
    setSelectedSerials((prev) => {
      if (allSelected) {
        const next = new Set(prev);
        keys.forEach((key) => next.delete(key));
        return next;
      }
      return new Set(keys);
    });
  }

  async function openProgress(inst) {
    setInstErr("");
    setProgressLoading(true);
    try {
      setProgressTarget(await installationsApi.get(inst.id));
    } catch (e) {
      setInstErr(e.response?.data?.detail || "Failed to load installation request");
    } finally {
      setProgressLoading(false);
    }
  }

  async function bulkAssignSelected() {
    if (!bulkEngineerPick || selectedInstIds.size === 0) return;
    setInstErr("");
    setInstMsg("");
    setBulkBusy(true);
    try {
      const assignments = Array.from(selectedInstIds).map((instId) => ({
        installation_id: instId,
        engineer_id: Number(bulkEngineerPick),
      }));
      const result = await installationsApi.bulkAssign(assignments);
      setSelectedInstIds(new Set());
      setBulkEngineerPick("");
      await Promise.all([loadInstallations(), load()]);
      setInstMsg(`${result.assigned.length} row(s) assigned`);
    } catch (e) {
      setInstErr(e.response?.data?.detail || "Failed to assign engineer");
    } finally {
      setBulkBusy(false);
    }
  }

  async function bulkCancelSelected() {
    if (selectedInstIds.size === 0) return;
    setInstErr("");
    setInstMsg("");
    setBulkBusy(true);
    try {
      const result = await installationsApi.bulkCancel(Array.from(selectedInstIds));
      setSelectedInstIds(new Set());
      await Promise.all([loadInstallations(), load()]);
      setInstMsg(`${result.cancelled.length} row(s) cancelled`);
    } catch (e) {
      setInstErr(e.response?.data?.detail || "Failed to cancel submission(s)");
    } finally {
      setBulkBusy(false);
    }
  }

  function openEdit() {
    if (!canEditOrder) return;
    if (!order) return;
    setEditForm({
      order_no: order.order_no || "",
      order_date: order.order_date || "",
      oem_bill_no: order.oem_bill_no || "",
      oem_bill_line_no: order.oem_bill_line_no || "",
      oem_bill_amount: order.oem_bill_amount ?? "",
      oem_bill_qty: order.oem_bill_qty ?? "",
      boxes_per_unit: order.boxes_per_unit ?? 2,
      vendor_id: order.vendor_id ?? "",
      customer_name: order.customer_name || "",
      customer_contact: order.customer_contact || "",
      customer_email: order.customer_email || "",
      customer_city: order.customer_city || "",
      customer_state: order.customer_state || "",
      customer_address: order.customer_address || "",
      market: order.market || "",
      csd_tier: order.csd_tier || "",
      courier_id: order.courier_id ?? "",
      freight_amount: order.freight_amount ?? "",
      return_lrn_no: order.return_lrn_no || "",
      return_freight_amount: order.return_freight_amount ?? "",
      lrn_no: order.lrn_no || "",
      vendor_bill_no: order.vendor_bill_no || "",
      vendor_bill_date: order.vendor_bill_date || "",
      status: order.status || "Pending",
      expected_delivery_date: order.expected_delivery_date || "",
      actual_delivery_date: order.actual_delivery_date || "",
      items: (order.items || []).map((item) => ({
        id: item.id,
        item_name: item.item_name || "",
        item_code: item.item_code || "",
      })),
    });
    if (isVendor && order.status === "Pending") {
      setEditLineItems(collapseOrderItemsToLineItems(order.items || []));
      ordersApi.items().then(setItemOptions).catch(() => setItemOptions([]));
    }
    setEditConsignees(mapConsigneesFromOrder(order.consignee_addresses));
    setEditErr("");
    setEditing(true);
  }

  function setEF(field, value) {
    setEditForm((f) => ({ ...f, [field]: value }));
  }

  function setEditItemCode(itemId, value) {
    setEditForm((f) => ({
      ...f,
      items: (f.items || []).map((item) => (
        item.id === itemId ? { ...item, item_code: value } : item
      )),
    }));
  }

  function groupedItems(items) {
    const groups = new Map();
    items.forEach((item) => {
      const key = item.item_code || "UNASSIGNED";
      if (!groups.has(key)) {
        groups.set(key, {
          itemCode: item.item_code || "",
          itemName: item.item_name || "",
          serialCount: Number(item.serial_count ?? 1),
          rows: [],
        });
      }
      const group = groups.get(key);
      group.rows.push(item);
      if (!group.itemName && item.item_name) group.itemName = item.item_name;
      if (item.serial_count != null) group.serialCount = Number(item.serial_count);
    });
    return Array.from(groups.values());
  }

  function toggleItemGroup(itemCode) {
    setCollapsedItemGroups((prev) => ({ ...prev, [itemCode]: !prev[itemCode] }));
  }

  function downloadCsv(url, filename) {
    const token = localStorage.getItem("indcool_token");
    const requestUrl = url.startsWith("http") ? url : `${window.location.origin}${url}`;
    return fetch(requestUrl, { headers: { Authorization: `Bearer ${token}` } })
      .then(async (r) => {
        if (!r.ok) {
          let detail = "Failed to export CSV";
          try {
            const data = await r.json();
            detail = data.detail || detail;
          } catch {}
          throw new Error(detail);
        }
        return r.blob();
      })
      .then((blob) => {
        const a = document.createElement("a");
        const obj = URL.createObjectURL(blob);
        a.href = obj;
        a.download = filename;
        a.click();
        URL.revokeObjectURL(obj);
      });
  }

  async function handleExport(itemCode = "") {
    setCsvErr("");
    setCsvMsg("");
    setCsvBusy(true);
    try {
      const suffix = itemCode || "all";
      await downloadCsv(
        ordersApi.exportItemsUrl(id, itemCode || undefined),
        `order_${id}_items_${suffix}_${new Date().toISOString().slice(0, 10)}.csv`
      );
      setCsvMsg(`CSV exported${itemCode ? ` for ${itemCode}` : ""}`);
    } catch (e) {
      setCsvErr(e.message || "Failed to export CSV");
    } finally {
      setCsvBusy(false);
    }
  }

  async function handleImport(file, itemCode = "") {
    if (!file) return;
    setCsvErr("");
    setCsvMsg("");
    try {
      const text = await file.text();
      const parsedRows = parseCsvText(text);
      if (parsedRows.length === 0) {
        throw new Error("CSV is empty");
      }
      const [headerRow, ...dataRows] = parsedRows;
      const parsedHeader = parseOrderItemCsvHeader(headerRow);
      if (!parsedHeader) {
        throw new Error("CSV header does not match the expected order item template");
      }

      const rows = dataRows
        .filter((cols) => cols.some((value) => (value || "").trim() !== ""))
        .map((cols, index) => {
          const cells = rowValuesToCells(parsedHeader.columns, cols);
          return {
            previewId: `${Date.now()}-${index}`,
            rowNumber: index + 2,
            cells,
            duplicateReasons: [],
          };
        });

      setImportPreview({
        itemCode,
        fileName: file.name,
        columns: parsedHeader.columns,
        serialColumnCount: parsedHeader.serialColumnCount,
        rows,
      });
    } catch (e) {
      setCsvErr(e.message || "Failed to read CSV");
    }
  }

  function reviewScannedSerials(changed, serialColumnCount) {
    const columns = buildOrderItemCsvColumns(serialColumnCount);
    const rows = changed.map(({ item, serial1, serial2 }, index) => {
      const values = {
        "ID": String(item.id),
        "Item ID": item.item_id != null ? String(item.item_id) : "",
        "Item Name": item.item_name || "",
        "Item Code": item.item_code || "",
        "Serial Number 1": serial1,
        "Serial Number 2": serial2,
        "PCB Warranty": item.pcb_warranty_years != null ? String(item.pcb_warranty_years) : "",
        "Component Warranty": item.component_warranty_years != null ? String(item.component_warranty_years) : "",
        "Machine Warranty": item.machine_warranty_years != null ? String(item.machine_warranty_years) : "",
        "Free Services": String(item.free_service_count ?? 0),
        "Dry Free Services": String(item.dry_free_service_count ?? 0),
        "Wet Free Services": String(item.wet_free_service_count ?? 0),
        "Installation Status": item.installation_status || "",
      };
      return {
        previewId: `scan-${Date.now()}-${index}`,
        rowNumber: index + 2,
        cells: Object.fromEntries(columns.map((column) => [column, values[column] ?? ""])),
        duplicateReasons: [],
      };
    });
    setCsvErr("");
    setCsvMsg("");
    setImportPreview({
      itemCode: scanScope?.itemCode || "",
      fileName: "scanned-serials.csv",
      columns,
      serialColumnCount,
      rows,
    });
    setScanScope(null);
  }

  function closeImportPreview() {
    if (csvBusy) return;
    setImportPreview(null);
  }

  function removePreviewRow(previewId) {
    setImportPreview((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        rows: prev.rows.filter((row) => row.previewId !== previewId),
      };
    });
  }

  async function saveImportPreview() {
    if (!importPreview || !previewHasRows) {
      setCsvMsg("");
      setCsvErr("There are no rows available to import.");
      return;
    }
    if (previewHasIssues) {
      setCsvMsg("");
      setCsvErr("Please fix or delete the highlighted rows before saving.");
      return;
    }
    setCsvErr("");
    setCsvMsg("Saving import...");
    setCsvBusy(true);
    try {
      const preview = importPreview;
      const exportColumns = preview.columns || buildOrderItemCsvColumns(preview.serialColumnCount ?? 0);
      const csvLines = [
        exportColumns.map(csvEscape).join(","),
        ...preview.rows.map((row) => exportColumns.map((column) => csvEscape(row.cells[column] || "")).join(",")),
      ];
      const csvBlob = new Blob([csvLines.join("\r\n")], { type: "text/csv" });
      await ordersApi.importItemsCsv(
        id,
        csvBlob,
        preview.itemCode || undefined,
        preview.fileName || `order_${id}_items.csv`
      );
      const freshOrder = await ordersApi.get(id);
      setOrder(freshOrder);
      if (!isVendor) {
        await loadInstallations();
      }
      setImportPreview(null);
      setCsvMsg(`CSV imported${preview.itemCode ? ` for ${preview.itemCode}` : ""}`);
      window.requestAnimationFrame(() => {
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    } catch (e) {
      setCsvMsg("");
      setCsvErr(e.response?.data?.detail || e.message || "Failed to import CSV");
    } finally {
      setCsvBusy(false);
    }
  }

  function isItemLocked(item) {
    return item.installation_status && item.installation_status !== "Not Requested";
  }

  function installationForItem(item) {
    const chooseCurrentInstallation = (matches) => {
      matches = matches.filter(row => !["Return Approved - Closed", "Returned - Location Not Verified", "Return Location Verified"].includes(row.status));
      if (!matches.length) return null;
      const statusRank = {
        "Completed": 90,
        "Settlement Approved": 85,
        "Settlement Pending": 80,
        "Payment Pending": 75,
        "Installation Completed": 70,
        "Completion Pending Approval": 65,
        "Serial Pending Verification": 60,
        "In Progress": 50,
        "Assigned": 40,
        "Submitted": 30,
        "Order Verified": 20,
        "Admin Review Document": 15,
        "Document Requested": 10,
        "Pending": 5,
      };
      return [...matches].sort((a, b) => {
        const rankDiff = (statusRank[b.status] || 0) - (statusRank[a.status] || 0);
        if (rankDiff) return rankDiff;
        return new Date(b.request_date || 0) - new Date(a.request_date || 0);
      })[0];
    };

    const byOrderItem = installations.filter((inst) => inst.order_item_id === item.id);
    const currentByOrderItem = chooseCurrentInstallation(byOrderItem);
    if (currentByOrderItem) return currentByOrderItem;

    const itemSerials = new Set(
      [item.serial_no, item.serial_no_2].filter(Boolean).map(normalizeSerial),
    );
    if (itemSerials.size === 0) return null;

    return chooseCurrentInstallation(installations.filter((inst) => {
      const instSerials = [inst.serial_no, inst.serial_no_2].filter(Boolean).map(normalizeSerial);
      return instSerials.some((serial) => itemSerials.has(serial));
    }));
  }

  function installationStatusLabel(item, inst) {
    if (item.returned_installation_id) return "Returned - Ready for new request";
    if (item.installation_auto_completed) return "Installed";
    if (item.installation_status === "Returned - Location Not Verified") return item.installation_status;
    if (inst) return inst.status;
    if (item.installation_status === "Submitted") return "Locked (Submitted)";
    return item.installation_status;
  }

  function installationStatusClass(item, inst) {
    const label = installationStatusLabel(item, inst);
    if (item.returned_installation_id) return "font-bold text-red-900";
    if (label === "Returned - Location Not Verified") return "font-semibold text-amber-900";
    if (label === "Installed" || label === "Completed" || inst?.status === "Completed") {
      return "font-semibold text-green-700";
    }
    if (label === "Not Requested") {
      return "text-slate-600";
    }
    return "font-semibold text-amber-700";
  }

  function toggleSerial(item, serialType) {
    if (isItemLocked(item)) return;
    const key = `${item.id}-${serialType}`;
    const itemCode = normalizeItemCode(item.item_code);
    setSelectedSerials((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
        setSubmitErr("");
      } else {
        const selectedItemCodes = Array.from(next).reduce((codes, selectedKey) => {
          const [selectedItemIdStr] = selectedKey.split("-");
          const selectedItem = (order?.items || []).find((candidate) => String(candidate.id) === selectedItemIdStr);
          if (selectedItem) codes.add(normalizeItemCode(selectedItem.item_code));
          return codes;
        }, new Set());
        if (selectedItemCodes.size > 0 && !selectedItemCodes.has(itemCode)) {
          setSubmitErr(`Select serials from only one item code at a time. Current selection is for item code ${Array.from(selectedItemCodes)[0]}.`);
          return prev;
        }
        next.add(key);
        setSubmitErr("");
      }
      return next;
    });
  }

  function selectedSerialPairError(selection = selectedSerials) {
    const keys = Array.from(selection);
    if (!keys.length) return "";
    const selectedByItemId = new Map();
    for (const key of keys) {
      const [itemIdStr, slot] = key.split("-");
      if (!selectedByItemId.has(itemIdStr)) selectedByItemId.set(itemIdStr, new Set());
      selectedByItemId.get(itemIdStr).add(slot);
    }

    for (const [itemIdStr, slots] of selectedByItemId.entries()) {
      const item = (order?.items || []).find((candidate) => String(candidate.id) === itemIdStr);
      if (!item || Number(item.serial_count ?? 1) < 2) continue;
      if (item.serial_no && !slots.has("serial1")) {
        return "Select one Serial 1 and one Serial 2 for each installation unit.";
      }
      if (item.serial_no_2 && !slots.has("serial2")) {
        return "Select one Serial 1 and one Serial 2 for each installation unit.";
      }
    }
    return "";
  }

  async function submitSelectedSerials() {
    if (selectedSerials.size === 0) {
      setSubmitErr("Please select at least one serial number");
      return;
    }
    if (!canSubmitInstallationRequest) {
      setSubmitErr("Installation request submission is available only when the order is Delivered and OEM Bill No is present.");
      return;
    }
    if (selectedSubmitItemCodes.size > 1) {
      setSubmitErr("Select serials from only one item code at a time.");
      return;
    }
    const pairError = selectedSerialPairError();
    if (pairError) {
      setSubmitErr(pairError);
      return;
    }

    setSubmitErr("");
    setSubmitMsg("");
    setSubmitting(true);

    try {
      const result = await ordersApi.submitSerials(id, {
        order_id: parseInt(id, 10),
        selected_serials: Array.from(selectedSerials),
      });

      setSelectedSerials(new Set());
      await Promise.all([
        load(),
        isVendor ? Promise.resolve() : loadInstallations(),
      ]);

      const parts = [`${result.count} row(s) submitted`];
      if (result.skipped_already_submitted?.length) {
        parts.push(`${result.skipped_already_submitted.length} already submitted`);
      }
      setSubmitMsg(parts.join(", "));
    } catch (e) {
      setSubmitErr(e.response?.data?.detail || e.message || "Failed to submit serials");
    } finally {
      setSubmitting(false);
    }
  }

  async function saveEdit(e) {
    e.preventDefault();
    setEditErr("");
    if (!canEditOrder) {
      setEditErr("Your role cannot edit orders.");
      return;
    }
    setEditSaving(true);
    try {
      const consigneeError = validateConsigneesForSave(editConsignees);
      if (consigneeError) {
        setEditErr(consigneeError);
        return;
      }
      // the same rules the server checks: what the order will hold after this save
      const bill = isVendor && !canVendorEditPendingDetails ? order : editForm;
      const contactValue = isVendor && !canVendorEditPendingDetails ? order?.customer_contact : editForm.customer_contact;
      const ruleProblems = [
        contactError(contactValue),
        ...shippingProblems(editForm.status, {
          oem_bill_no: bill?.oem_bill_no, oem_bill_line_no: bill?.oem_bill_line_no, oem_bill_amount: bill?.oem_bill_amount,
          oem_bill_qty: bill?.oem_bill_qty, courier_id: bill?.courier_id, freight_amount: bill?.freight_amount, lrn_no: editForm.lrn_no,
        }),
      ].filter(Boolean);
      if (ruleProblems.length) {
        setEditErr(`Cannot save yet: ${ruleProblems.join("; ")}.`);
        return;
      }
      let latestOrder = null;
      if (isVendor && canVendorEditPendingItems) {
        const lineItemError = validateVendorLineItems(editLineItems);
        if (lineItemError) {
          setEditErr(lineItemError);
          return;
        }
        latestOrder = await ordersApi.update(id, {
          order_no: editForm.order_no?.trim() || null,
          order_date: editForm.order_date || null,
          customer_name: editForm.customer_name || null,
          customer_contact: editForm.customer_contact || null,
          customer_email: editForm.customer_email || null,
          customer_city: editForm.customer_city || null,
          customer_state: editForm.customer_state || null,
          customer_address: editForm.customer_address || null,
          market: editForm.market || null,
          csd_tier: editForm.csd_tier || null,
          consignee_addresses: serializeConsigneesForApi(editConsignees),
          expected_delivery_date: editForm.expected_delivery_date || null,
        });
        await ordersApi.replaceVendorLineItems(id, {
          items: serializeVendorLineItems(editLineItems),
        });
      } else {
      if (
        isVendor
        && editForm.status === "Pending"
        && Boolean((order?.oem_bill_no || "").trim())
        && VENDOR_LOCKED_SHIPMENT_STATUSES.has(order?.status)
      ) {
        setEditErr("Cannot set status back to Pending after the order is shipped or in transit with an OEM bill.");
        return;
      }
      const body = isVendor
        ? {
            lrn_no: editForm.lrn_no || null,
            vendor_bill_no: editForm.vendor_bill_no || null,
            vendor_bill_date: editForm.vendor_bill_date || null,
            status: editForm.status,
            expected_delivery_date: editForm.expected_delivery_date || null,
            actual_delivery_date: editForm.actual_delivery_date || null,
          }
        : {
            oem_bill_no: editForm.oem_bill_no || null,
            oem_bill_line_no: editForm.oem_bill_line_no || null,
            oem_bill_amount: editForm.oem_bill_amount === "" ? null : Number(editForm.oem_bill_amount),
            oem_bill_qty: editForm.oem_bill_qty === "" ? null : Number(editForm.oem_bill_qty),
            boxes_per_unit: editForm.boxes_per_unit === "" ? null : Number(editForm.boxes_per_unit),
            vendor_id: editForm.vendor_id !== "" ? Number(editForm.vendor_id) : null,
            customer_name: editForm.customer_name || null,
            customer_contact: editForm.customer_contact || null,
            customer_email: editForm.customer_email || null,
            customer_city: editForm.customer_city || null,
            customer_state: editForm.customer_state || null,
            customer_address: editForm.customer_address || null,
            market: editForm.market || null,
            csd_tier: editForm.csd_tier || null,
            consignee_addresses: serializeConsigneesForApi(editConsignees),
            courier_id: editForm.courier_id !== "" ? Number(editForm.courier_id) : null,
            freight_amount: editForm.freight_amount !== "" ? Number(editForm.freight_amount) : null,
            return_lrn_no: editForm.return_lrn_no || null,
            return_freight_amount: editForm.return_freight_amount !== "" ? Number(editForm.return_freight_amount) : null,
            lrn_no: editForm.lrn_no || null,
            vendor_bill_no: editForm.vendor_bill_no || null,
            vendor_bill_date: editForm.vendor_bill_date || null,
            status: editForm.status,
            expected_delivery_date: editForm.expected_delivery_date || null,
            actual_delivery_date: editForm.actual_delivery_date || null,
            items: (editForm.items || []).map((item) => ({
              id: item.id,
              item_code: item.item_code?.trim() || null,
            })),
          };
      latestOrder = await ordersApi.update(id, body);
      }
      if (latestOrder) {
        setOrder(latestOrder);
      }
      setEditing(false);
      await load();
    } catch (e) {
      const detail = e.response?.data?.detail;
      setEditErr(
        Array.isArray(detail)
          ? detail.map((d) => d.msg).join("; ")
          : detail || "Failed to save"
      );
    } finally {
      setEditSaving(false);
    }
  }

  const canEditOrder = canUpdateOrder || isVendorShippedOrder || isVendorPendingOrder;
  const canVendorEditPendingDetails = canVendorEditPendingItems;
  const vendorBlockedPendingStatus = isVendor
    && Boolean((order?.oem_bill_no || "").trim())
    && VENDOR_LOCKED_SHIPMENT_STATUSES.has(order?.status);
  // a vendor sees In Transit only once the order is Shipped, and Delivered only once it is In Transit
  const vendorStatusOptions = VENDOR_NEXT[order?.status] || [order?.status].filter(Boolean);
  const needsShipping = SHIPPED_STATUSES.includes(editForm.status);
  const needsLrn = LRN_STATUSES.includes(editForm.status);
  const Req = ({ on = true }) => (on ? <span className="text-rose-600"> *</span> : null);
  const orderDocumentUrl = buildFileUrl(order?.order_file_path);

  if (err) {
    return (
      <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</div>
    );
  }
  if (!order) {
    return <div className="text-slate-500">Loading...</div>;
  }

  const itemGroups = groupedItems(order.items || []);
  const lineItemSummaryText = (() => {
    const totals = new Map();
    let totalItems = 0;
    (order.items || []).forEach((item) => {
      const qty = Number(item.item_qty) || 0;
      const label = (item.item_name || item.item_code || "Unassigned").trim();
      totalItems += qty;
      totals.set(label, (totals.get(label) || 0) + qty);
    });
    const parts = [`Total Items: ${totalItems}`];
    Array.from(totals.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .forEach(([label, qty]) => {
        parts.push(`${label}: ${qty}`);
      });
    return parts.join(" | ");
  })();
  const existingSerialOwners = new Map();
  const existingItemsById = new Map();
  (order.items || []).forEach((item) => {
    existingItemsById.set(String(item.id), item);
    [item.serial_no, item.serial_no_2].forEach((serial) => {
      const normalized = normalizeSerial(serial);
      if (!normalized) return;
      if (!existingSerialOwners.has(normalized)) {
        existingSerialOwners.set(normalized, new Set());
      }
      existingSerialOwners.get(normalized).add(String(item.id));
    });
  });

  const previewRowsWithDuplicates = (importPreview?.rows || []).map((row) => {
    const rowId = (row.cells["ID"] || "").trim();
    const reasons = [];
    const existingItem = existingItemsById.get(rowId);

    if (!existingItem) {
      reasons.push(`Order item ${rowId || "-"} was not found on this order`);
    } else if (importPreview?.itemCode && (existingItem.item_code || "") !== importPreview.itemCode) {
      reasons.push(
        `Order item ${rowId} belongs to item code ${existingItem.item_code || "UNASSIGNED"}, but this import is for item code ${importPreview.itemCode}`
      );
    }

    const serialCount = Number(existingItem?.serial_count ?? 1);

    const rowSerials = serialColumnsForCount(Math.max(serialCount, importPreview?.serialColumnCount ?? 0))
      .map((column) => normalizeSerial(row.cells[column]))
      .filter(Boolean);

    if (serialCount >= 1 && !normalizeSerial(row.cells["Serial Number 1"])) {
      reasons.push("Serial Number 1 is required for this item code");
    }
    if (serialCount >= 2 && !normalizeSerial(row.cells["Serial Number 2"])) {
      reasons.push("Serial Number 2 is required for this item code (2 serials per unit)");
    }
    if (serialCount < 2 && normalizeSerial(row.cells["Serial Number 2"])) {
      reasons.push("Serial Number 2 is not used for this item code");
    }

    rowSerials.forEach((serial) => {
      const occursInPreview = (importPreview?.rows || []).filter((candidate) => (
        serialColumnsForCount(Math.max(serialCount, importPreview?.serialColumnCount ?? 0))
          .map((column) => normalizeSerial(candidate.cells[column]))
          .includes(serial)
      )).length;

      if (occursInPreview > 1) {
        reasons.push(`Duplicate serial in import: ${serial}`);
      }

      const owners = existingSerialOwners.get(serial);
      if (owners) {
        const otherOwners = Array.from(owners).filter((ownerId) => ownerId !== rowId);
        if (otherOwners.length > 0) {
          reasons.push(`Serial already exists in order: ${serial}`);
        }
      }
    });

    if (serialCount >= 2 && rowSerials.length !== new Set(rowSerials).size) {
      reasons.push("Serial Number 1 and Serial Number 2 cannot be the same");
    }

    return {
      ...row,
      duplicateReasons: Array.from(new Set(reasons)),
    };
  });
  const previewSerialColumns = serialColumnsForCount(importPreview?.serialColumnCount ?? 0);
  const previewHasIssues = previewRowsWithDuplicates.some((row) => row.duplicateReasons.length > 0);
  const previewHasRows = (importPreview?.rows?.length || 0) > 0;
  // API allows vendors to submit serials on their own orders (_can_submit_serials) without orders.can_edit.
  const canSubmitInstallationRequest = Boolean(
    order?.installation_required !== false
    && !installationPolicyBusy
    && (canUpdateOrder || isVendor)
    && order?.status === "Delivered"
    && (order?.oem_bill_no || "").trim(),
  );
  const selectedSubmitItemCodes = Array.from(selectedSerials).reduce((codes, key) => {
    const [itemIdStr] = key.split("-");
    const item = (order?.items || []).find((candidate) => String(candidate.id) === itemIdStr);
    if (item) codes.add(normalizeItemCode(item.item_code));
    return codes;
  }, new Set());
  const selectedSubmitItemCode = selectedSubmitItemCodes.size === 1 ? Array.from(selectedSubmitItemCodes)[0] : null;
  const selectedSubmitPairError = selectedSerialPairError();

  return (
    <div className="space-y-5">
      <InstallationReturns orderId={Number(id)} />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link to="/orders" className="text-sm text-brand-600 hover:underline">
            {"<- Back to Orders"}
          </Link>
          <h1 className="mt-1 flex flex-wrap items-center gap-3 text-2xl font-semibold text-slate-800">
            <span className="font-mono">{order.order_no}</span>
            <StatusBadge value={order.status} />
          </h1>
        </div>
        {canEditOrder && (
          <button
            onClick={openEdit}
            className="rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700"
          >
            {isVendor && canVendorEditShippedFields ? "Update LRN / Bill" : "Edit Order"}
          </button>
        )}
      </div>

      <section className="rounded-lg bg-white p-6 shadow-sm">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-slate-700">
          Order Details
        </h2>
        <div className="mb-4 rounded-md border border-sky-100 bg-sky-50/40 p-3">
          <label className="flex items-center gap-2 text-sm font-medium text-slate-800">
            <input type="checkbox" checked={order.installation_required === false}
              disabled={!canEditInstallationPolicy || installationPolicyBusy || editing || bulkBusy || submitting}
              onChange={(e) => setInstallationNotRequired(e.target.checked)} className="h-4 w-4" />
            Installation not required
          </label>
          <p className="mt-1 text-xs text-slate-600">When this order is Delivered, all its line items are automatically marked Installed.</p>
          <p className="mt-1 text-xs text-slate-500">{isInstallationPolicyAdmin ? "Admin can change this setting at any order status, including after delivery." : "This setting can be changed while the order is Pending, Shipped or In Transit."}</p>
          {installationPolicyError && <p role="alert" className="mt-2 text-sm text-rose-600">{installationPolicyError}</p>}
          {installationPolicyMessage && <p role="status" className="mt-2 text-sm text-green-700">{installationPolicyMessage}</p>}
        </div>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <Field label="Order Date" value={fmtDate(order.order_date)} />
          <Field label="OEM Bill No" value={order.oem_bill_no} />
          <Field label="Bill Line No" value={order.oem_bill_line_no} />
          <Field label="Bill Qty" value={order.oem_bill_qty} />
          <Field label="Status" value={order.status} />
          <Field label="Customer" value={order.customer_name} />
          <Field label="Consignee (ship-to)" value={consigneeSummaryLine(order.consignee_addresses)} />
          <Field label="Courier" value={order.courier_name} />
          <Field label="LRN No" value={order.lrn_no} mono />
          {order.return_lrn_no && <Field label="Return LR No" value={order.return_lrn_no} mono />}
          {order.return_freight_amount != null && <Field label="Return Freight Amount" value={`₹${order.return_freight_amount}`} />}
          <Field label="Vendor Bill No" value={order.vendor_bill_no} />
          <Field label="Vendor Bill Date" value={fmtDate(order.vendor_bill_date)} />
          <Field label="Expected Delivery" value={fmtDate(order.expected_delivery_date)} />
          <Field label="Actual Delivery" value={fmtDate(order.actual_delivery_date)} />
          {order.vendor_id && (Array.isArray(user?.permissions) ? user.permissions : []).some((p) => p.module === "vendor_ledger" && p.can_view) && (
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Vendor Account</p>
              <Link to={`/ledger/vendor/${order.vendor_id}`} className="mt-1 inline-block text-sm text-brand-700 hover:underline">View full ledger →</Link>
            </div>
          )}
          <Field label="Created At" value={fmtDateTime(order.created_at)} />
          <Field label="Updated At" value={fmtDateTime(order.updated_at)} />
        </div>
        <OrderVendorActions order={order} onOrderChanged={load} />
      </section>

      <section className="rounded-lg bg-white p-6 shadow-sm">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-slate-700">
          Order Document
        </h2>
        {orderDocumentUrl ? (
          <div className="flex flex-wrap items-center gap-3">
            <a
              href={orderDocumentUrl}
              target="_blank"
              rel="noreferrer"
              className="rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700"
            >
              View Document
            </a>
            <a
              href={orderDocumentUrl}
              download={fileNameFromPath(order.order_file_path)}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Download Document
            </a>
            <span className="text-xs text-slate-500">{order.order_file_path}</span>
          </div>
        ) : (
          <p className="text-sm text-slate-400">No document uploaded for this order.</p>
        )}
      </section>

      {(order.market === "csd" || order.market === "gem") && (
        <section className="rounded-lg bg-white p-6 shadow-sm">
          <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-slate-700">
            {order.market === "gem" ? "GeM Vendor Information" : "CSD Vendor Information"}
          </h2>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <Field label="Vendor Name" value={order.vendor_name} />
            <Field label="Vendor Code" value={order.vendor_code} mono />
            <Field label="GST No" value={order.vendor_gst_no} mono />
            <Field label="Contact" value={order.vendor_contact_mobile} mono />
            <Field label="Email" value={order.vendor_email} />
            <Field label="Market" value={MARKET_LABELS[order.market] || order.market} />
            <Field label="Buyer type" value={buyerTypeLabel(order.market, order.csd_tier) || "Unset — needs a look"} />
          </div>
        </section>
      )}

      <section className="rounded-lg bg-white p-6 shadow-sm">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wide text-slate-700">
          {order.market === "gem" ? "GeM Customer Information" : order.market === "csd" ? "CSD Customer Information" : "Customer Information"}
        </h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <Field label="Customer Name" value={order.customer_name} />
          <Field label="Contact" value={order.customer_contact} mono />
          <Field label="Email" value={order.customer_email} />
          <Field label="City" value={order.customer_city} />
          <Field label="State" value={order.customer_state} />
          {order.market !== "csd" && order.market !== "gem" && (
            <Field label="Market" value={MARKET_LABELS[order.market] || order.market || "— Unclassified —"} />
          )}
          <Field label="Address" value={order.customer_address} full />
        </div>
      </section>

      <section className="rounded-lg bg-white p-6 shadow-sm" id="order-consignee-addresses">
        {canManageConsignees && (
          <button type="button" disabled={consigneeBusy || editing} onClick={() => {
            setConsigneeDrafts(mapConsigneesFromOrder(order.consignee_addresses));
            setConsigneeError("");
            setConsigneeMessage("");
            setConsigneeEditing(true);
          }} className="float-right rounded-md border border-slate-300 px-3 py-2 text-sm disabled:opacity-50">
            Manage consignees
          </button>
        )}
        <h2 className="mb-1 text-sm font-semibold uppercase tracking-wide text-sky-900">
          Consignee addresses
        </h2>
        <p className="mb-4 text-xs text-slate-500">
          Additional delivery locations besides the primary customer address above.
        </p>
        {(order.consignee_addresses || []).length === 0 ? (
          <p className="text-sm text-slate-500">
            No consignee addresses on this order yet. {canManageConsignees && <>Use <strong>Manage consignees</strong> to add ship-to locations.</>}
          </p>
        ) : (
          <div className="space-y-6">
            {order.consignee_addresses.map((row, idx) => (
              <div
                key={row.id || idx}
                className="rounded-md border border-sky-100 bg-sky-50/40 p-4"
              >
                <div className="mb-3 text-sm font-medium text-sky-900">
                  Consignee {order.consignee_addresses.length > 1 ? idx + 1 : ""}
                  {row.consignee_name ? ` — ${row.consignee_name}` : ""}
                </div>
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <Field label="Consignee name" value={row.consignee_name} />
                  <Field label="Contact" value={row.contact} mono />
                  <Field label="Email" value={row.email} />
                  <Field label="City" value={row.city} />
                  <Field label="State" value={row.state} />
                  <Field label="Address" value={row.address} full />
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="rounded-lg bg-white p-6 shadow-sm">
        {consigneeError && !consigneeEditing && <p role="alert" className="mb-3 text-sm text-rose-600">{consigneeError}</p>}
        {consigneeMessage && <p role="status" className="mb-3 text-sm text-green-700">{consigneeMessage}</p>}
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-2xl font-semibold text-slate-800">
                Line Items
              </h2>
              <span className="rounded-full bg-blue-100 px-2.5 py-0.5 text-sm font-semibold text-blue-700">
                {order.items?.length ?? 0}
              </span>
            </div>
            <p className="mt-2 text-sm text-slate-500">Items are grouped by Item Code</p>
            <p className="mt-1 text-sm text-slate-600">{lineItemSummaryText}</p>
          </div>
          <div className="flex flex-col items-end gap-2">
            <div className={`rounded-full px-3 py-1 text-xs font-medium ${canManageItemCsv ? "bg-green-50 text-green-700" : "bg-amber-50 text-amber-700"}`}>
              {canManageItemCsv ? "Role: Incool Admin" : "Import/Export only for Admin"}
            </div>
            {canManageItemCsv && (
              <div className="flex gap-2">
                <label className={`cursor-pointer rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 ${csvBusy ? "pointer-events-none opacity-50" : ""}`}>
                  Import CSV
                  <input
                    type="file"
                    accept=".csv,text/csv"
                    className="hidden"
                    onChange={(e) => {
                      handleImport(e.target.files?.[0] || null);
                      e.target.value = "";
                    }}
                  />
                </label>
                <button
                  type="button"
                  onClick={() => handleExport()}
                  disabled={csvBusy}
                  className="rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
                >
                  Export CSV
                </button>
                <button
                  type="button"
                  onClick={() => { unlockAudio(); setScanScope({ itemCode: "", label: "all items", rows: order.items || [] }); }}
                  disabled={csvBusy}
                  className="inline-flex items-center gap-2 rounded-md border border-brand-300 bg-brand-50 px-4 py-2 text-sm font-medium text-brand-800 hover:bg-brand-100 disabled:opacity-50"
                >
                  <BarcodeIcon className="h-4 w-4" />
                  Scan serials
                </button>
              </div>
            )}
          </div>
        </div>

        {(!order.items || order.items.length === 0) ? (
          <p className="text-sm text-slate-400">No line items on this order.</p>
        ) : (
          <div className="space-y-4">
            {itemGroups.map((group) => (
              <div key={group.itemCode || "UNASSIGNED"} className="overflow-hidden rounded-xl border border-blue-100 bg-white shadow-sm">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-blue-100 bg-gradient-to-r from-blue-50 to-white px-4 py-3">
                  <button
                    type="button"
                    onClick={() => toggleItemGroup(group.itemCode || "UNASSIGNED")}
                    className="flex flex-wrap items-center gap-3 text-left text-sm"
                  >
                    <span className="text-slate-500">⌄</span>
                    <span className="text-slate-500">{collapsedItemGroups[group.itemCode || "UNASSIGNED"] ? ">" : "v"}</span>
                    <span className="font-semibold text-slate-800">Item Code:</span>
                    <span className="font-mono text-base font-semibold text-slate-900">{group.itemCode || "-"}</span>
                    <span className="rounded-full bg-blue-100 px-2 py-0.5 text-xs font-semibold text-blue-700">{group.rows.length}</span>
                    <span className="border-l border-slate-200 pl-3 text-slate-600">{group.itemName || "Unnamed Item"}</span>
                  </button>
                  {canManageItemCsv && (
                    <div className="flex gap-2">
                      <label className={`cursor-pointer rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 ${csvBusy ? "pointer-events-none opacity-50" : ""}`}>
                        Import CSV
                        <input
                          type="file"
                          accept=".csv,text/csv"
                          className="hidden"
                          onChange={(e) => {
                            handleImport(e.target.files?.[0] || null, group.itemCode);
                            e.target.value = "";
                          }}
                        />
                      </label>
                      <button
                        type="button"
                        onClick={() => handleExport(group.itemCode)}
                        disabled={csvBusy}
                        className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        Export CSV
                      </button>
                      <button
                        type="button"
                        onClick={() => { unlockAudio(); setScanScope({ itemCode: group.itemCode || "", label: group.itemName || group.itemCode || "this item", rows: group.rows }); }}
                        disabled={csvBusy}
                        className="inline-flex items-center gap-1.5 rounded-md border border-brand-300 bg-brand-50 px-3 py-1.5 text-sm font-medium text-brand-800 hover:bg-brand-100 disabled:opacity-50"
                      >
                        <BarcodeIcon className="h-4 w-4" />
                        Scan serials
                      </button>
                    </div>
                  )}
                </div>
                {!collapsedItemGroups[group.itemCode || "UNASSIGNED"] && <div className="overflow-x-auto">
                  <table className="min-w-full text-sm">
                    <thead className="bg-slate-50 text-left text-slate-600">
                      <tr>
                        {!isVendor && (
                          <th className="px-3 py-2">
                            {(() => {
                              const instIds = installationIdsSelectableInGroup(group);
                              if (!instIds.length) return null;
                              const allSelected = instIds.every((id) => selectedInstIds.has(id));
                              return (
                                <input
                                  type="checkbox"
                                  title="Select all submitted rows for engineer assignment"
                                  checked={allSelected}
                                  onChange={() => toggleSelectAllInstallationsInGroup(group)}
                                  className="h-4 w-4"
                                />
                              );
                            })()}
                          </th>
                        )}
                        <th className="px-3 py-2">#</th>
                        <th className="px-3 py-2">Item Name</th>
                        <th className="px-3 py-2">Item Code</th>
                        <th className="px-3 py-2">Consignee Address</th>
                        <th className="px-3 py-2">
                          {canSubmitInstallationRequest && serialSelectionKeysForGroup(group, "serial1").length > 0 ? (
                            <div className="flex items-center gap-2">
                              <input
                                type="checkbox"
                                title="Select all Serial 1 and Serial 2 values in this item code group"
                                checked={serialSelectionKeysForGroup(group).every((key) => selectedSerials.has(key))}
                                onChange={() => toggleSelectAllSerialsInGroup(group)}
                                className="h-4 w-4"
                              />
                              <span>Serial 1 <span className="text-xs">(select)</span></span>
                            </div>
                          ) : (
                            <>Serial 1 {canSubmitInstallationRequest && <span className="text-xs">(select)</span>}</>
                          )}
                        </th>
                        {group.serialCount >= 2 && (
                          <th className="px-3 py-2">
                            {canSubmitInstallationRequest && serialSelectionKeysForGroup(group, "serial2").length > 0 ? (
                              <div className="flex items-center gap-2">
                                <input
                                  type="checkbox"
                                  title="Select all Serial 1 and Serial 2 values in this item code group"
                                  checked={serialSelectionKeysForGroup(group).every((key) => selectedSerials.has(key))}
                                  onChange={() => toggleSelectAllSerialsInGroup(group)}
                                  className="h-4 w-4"
                                />
                                <span>Serial 2 <span className="text-xs">(select)</span></span>
                              </div>
                            ) : (
                              <>Serial 2 {canSubmitInstallationRequest && <span className="text-xs">(select)</span>}</>
                            )}
                          </th>
                        )}
                        <th className="px-3 py-2">PCB Warranty</th>
                        <th className="px-3 py-2">Component Warranty</th>
                        <th className="px-3 py-2">Machine Warranty</th>
                        <th className="px-3 py-2 text-center">Free Services</th>
                        <th className="px-3 py-2">Installation Status</th>
                        {!isVendor && <th className="px-3 py-2">Assigned Engineer</th>}
                        {!isVendor && <th className="px-3 py-2 text-right">Installation</th>}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                {group.rows.map((item, idx) => {
                  const inst = !isVendor ? installationForItem(item) : null;
                  const selectable = inst && (inst.status === "Submitted" || inst.status === "Assigned");
                  const canProgress = inst && (inst.status === "Assigned" || WORK_STARTED_STATUSES.has(inst.status));
                  return (
                    <tr key={item.id} className={item.returned_installation_id ? "bg-red-200 hover:bg-red-300" : "hover:bg-slate-50"}>
                      {!isVendor && (
                        <td className="px-3 py-2">
                          {selectable && (
                            <input
                              type="checkbox"
                              checked={selectedInstIds.has(inst.id)}
                              onChange={() => toggleInstSelected(inst)}
                              className="h-4 w-4"
                            />
                          )}
                        </td>
                      )}
                      <td className="px-3 py-2 text-slate-500">{idx + 1}</td>
                      <td className="px-3 py-2 font-medium text-slate-800">
                        {item.item_name || <span className="text-slate-400">-</span>}
                      </td>
                      <td className="px-3 py-2 text-slate-600">
                        {item.item_code || <span className="text-slate-400">-</span>}
                      </td>
                      <td className="min-w-[240px] px-3 py-2 align-top">
                        {canManageConsignees ? (
                          <select aria-label={`Consignee for line item ${item.id}`} value={item.consignee_address_id ?? ""}
                            disabled={item.consignee_locked || Boolean(inst?.assigned_engineer) || bulkBusy || consigneeBusy || editing || !(order.consignee_addresses || []).length}
                            title={item.consignee_locked || inst?.assigned_engineer ? "Consignee is locked after engineer assignment" : "Select consignee"}
                            onChange={(e) => selectConsignee(item.id, e.target.value)}
                            className="w-full rounded-md border border-slate-300 bg-white px-2 py-2 text-sm disabled:bg-slate-50">
                            <option value="">Select consignee</option>
                            {(order.consignee_addresses || []).map((consignee) => (
                              <option key={consignee.id} value={consignee.id}>{consignee.consignee_name}</option>
                            ))}
                          </select>
                        ) : <span>{item.consignee?.consignee_name || "Not selected"}</span>}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-2">
                          {canSubmitInstallationRequest && item.serial_no ? (
                            <input
                              type="checkbox"
                              checked={selectedSerials.has(`${item.id}-serial1`)}
                              onChange={() => toggleSerial(item, "serial1")}
                              disabled={isItemLocked(item)}
                              className="h-4 w-4 disabled:cursor-not-allowed"
                            />
                          ) : null}
                          <span className="font-mono text-xs text-slate-700">
                            {item.serial_no || <span className="text-slate-400">-</span>}
                          </span>
                        </div>
                      </td>
                      {group.serialCount >= 2 && (
                        <td className="px-3 py-2">
                          <div className="flex items-center gap-2">
                            {canSubmitInstallationRequest && item.serial_no_2 ? (
                              <input
                                type="checkbox"
                                checked={selectedSerials.has(`${item.id}-serial2`)}
                                onChange={() => toggleSerial(item, "serial2")}
                                disabled={isItemLocked(item)}
                                className="h-4 w-4 disabled:cursor-not-allowed"
                              />
                            ) : null}
                            <span className="font-mono text-xs text-slate-700">
                              {item.serial_no_2 || <span className="text-slate-400">-</span>}
                            </span>
                          </div>
                        </td>
                      )}
                      <td className="px-3 py-2 whitespace-nowrap text-slate-600">
                        {item.pcb_warranty_years ? `${item.pcb_warranty_years} Years` : <span className="text-slate-400">-</span>}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap text-slate-600">
                        {item.component_warranty_years ? `${item.component_warranty_years} Years` : <span className="text-slate-400">-</span>}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap text-slate-600">
                        {item.machine_warranty_years ? `${item.machine_warranty_years} Years` : <span className="text-slate-400">-</span>}
                      </td>
                      <td className="px-3 py-2 text-center font-semibold text-slate-700">
                        {item.free_service_count === 0
                          ? "-"
                          : `${item.free_service_count} (${item.dry_free_service_count || 0} Dry / ${item.wet_free_service_count || 0} Wet)`}
                      </td>
                      <td className="px-3 py-2">
                        {inst && canViewInstallationRequest ? (
                          <Link
                            to={`/installations/${inst.id}?edit=1`}
                            className={`inline-block min-w-[11rem] text-sm leading-5 underline-offset-2 hover:underline ${installationStatusClass(item, inst)}`}
                          >
                            {installationStatusLabel(item, inst)}
                          </Link>
                        ) : (
                          <span
                            className={`inline-block min-w-[11rem] text-sm leading-5 ${installationStatusClass(item, inst)}`}
                          >
                            {installationStatusLabel(item, inst)}
                          </span>
                        )}
                        {item.returned_installation_id && <div className="mt-1 max-w-xs text-xs font-semibold text-red-900">Return #{item.returned_installation_id}: {item.return_reason || "Return approved"}</div>}
                      </td>
                      {!isVendor && (
                        <td className="px-3 py-2">
                          {inst?.assigned_engineer_name || <span className="text-slate-400">-</span>}
                        </td>
                      )}
                      {!isVendor && (
                        <td className="px-3 py-2 text-right">
                          {inst && canViewInstallationRequest ? (
                            <div className="flex justify-end gap-2">
                              <Link
                                to={`/installations/${inst.id}?edit=1`}
                                className="rounded-md border border-sky-300 px-2 py-1 text-xs font-medium text-sky-700 hover:bg-sky-50"
                              >
                                View request
                              </Link>
                              {canProgress && (
                                <button
                                  onClick={() => openProgress(inst)}
                                  disabled={progressLoading}
                                  className="rounded-md border border-slate-300 px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                                >
                                  Progress
                                </button>
                              )}
                            </div>
                          ) : (
                            <span className="text-xs text-slate-400">-</span>
                          )}
                        </td>
                      )}
                    </tr>
                  );
                })}
                    </tbody>
                  </table>
                </div>}
              </div>
            ))}
          </div>
        )}

        {submitErr && (
          <div className="mt-4 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{submitErr}</div>
        )}
        {submitMsg && (
          <div className="mt-4 rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">OK {submitMsg}</div>
        )}

        {!isVendor && (
          <div className="mt-4 flex flex-wrap items-center gap-2 rounded-lg bg-brand-50 px-4 py-3">
            <span className="text-sm font-medium text-brand-700">
              {selectedInstIds.size > 0 ? `${selectedInstIds.size} row(s) selected` : "No rows selected"}
            </span>
            <select
              value={bulkEngineerPick}
              onChange={(e) => setBulkEngineerPick(e.target.value)}
              className="rounded-md border border-slate-300 px-2 py-1.5 text-sm"
              disabled={bulkBusy || selectedInstIds.size === 0}
            >
              <option value="">- Choose engineer -</option>
              {engineers.map((eng) => (
                <option key={eng.id} value={eng.id}>{formatEngineerOptionLabel(eng)}</option>
              ))}
            </select>
            <span className="text-xs text-slate-500">{ENGINEER_ASSIGNMENT_HINT}</span>
            <button
              onClick={bulkAssignSelected}
              disabled={bulkBusy || selectedInstIds.size === 0 || !bulkEngineerPick}
              className="rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
            >
              Assign
            </button>
            <button
              onClick={bulkCancelSelected}
              disabled={bulkBusy || selectedInstIds.size === 0}
              className="rounded-md border border-rose-300 px-3 py-1.5 text-sm font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-50"
            >
              Cancel
            </button>
            <button
              onClick={() => setSelectedInstIds(new Set())}
              disabled={bulkBusy || selectedInstIds.size === 0}
              className="rounded-md border border-slate-300 px-3 py-1.5 text-sm"
            >
              Clear
            </button>
          </div>
        )}

        {!isVendor && instErr && (
          <div className="mt-3 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{instErr}</div>
        )}
        {!isVendor && instMsg && (
          <div className="mt-3 rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">OK {instMsg}</div>
        )}
        {csvErr && (
          <div className="mt-3 rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{csvErr}</div>
        )}
        {csvMsg && (
          <div className="mt-3 rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">OK {csvMsg}</div>
        )}
        {!canManageItemCsv && (
          <div className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
            Import/Export is available only for admin and incool users.
          </div>
        )}

        {canSubmitInstallationRequest && (
          <div className="mt-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-sm text-slate-600">
                {selectedSubmitPairError ? (
                  <span className="font-semibold text-rose-600">{selectedSubmitPairError}</span>
                ) : selectedSerials.size > 0 ? (
                  <span className="font-semibold text-brand-600">
                    {selectedSerials.size} serial(s) selected{selectedSubmitItemCode ? ` for item code ${selectedSubmitItemCode}` : ""}
                  </span>
                ) : (
                  <span className="text-slate-400">Select serials from one item code to submit for engineer assignment</span>
                )}
              </span>
              <button
                onClick={submitSelectedSerials}
                disabled={submitting || selectedSerials.size === 0 || selectedSubmitItemCodes.size > 1 || Boolean(selectedSubmitPairError)}
                className="rounded-md bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {submitting ? "Submitting..." : `Submit (${selectedSerials.size})`}
              </button>
            </div>
          </div>
        )}
        {!canSubmitInstallationRequest && (
          <div className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
            {order.installation_required === false
              ? "Installation is not required for this order. Items are automatically marked Installed when the order is Delivered."
              : order.status !== "Delivered"
              ? `Installation requests can be raised only when the order is Delivered (current status: ${order.status}).`
              : !(order.oem_bill_no || "").trim()
                ? "OEM Bill No must be entered on this order before installation requests can be raised (typically set by INDcool/admin)."
                : "Installation request submission is not available for your role on this order."}
          </div>
        )}
      </section>

      <Modal open={consigneeEditing} onClose={() => { if (!consigneeBusy) setConsigneeEditing(false); }} title="Manage consignee addresses" maxWidth="max-w-2xl">
        <form onSubmit={saveConsignees} noValidate className="space-y-4">
          <p className="text-sm text-slate-600">Each consignee needs a name, address and a mobile number containing exactly 10 digits. Choose a consignee separately for each line item.</p>
          {consigneeError && <p role="alert" className="text-sm text-rose-600">{consigneeError}</p>}
          <ConsigneeAddressesEditor rows={consigneeDrafts} onChange={setConsigneeDrafts} items={order.items} disabled={consigneeBusy} />
          <div className="flex justify-end gap-2">
            <button type="button" disabled={consigneeBusy} onClick={() => setConsigneeEditing(false)} className="rounded-md border px-3 py-2 text-sm">Cancel</button>
            <button type="submit" disabled={consigneeBusy} className="rounded-md bg-brand-600 px-3 py-2 text-sm text-white disabled:opacity-50">{consigneeBusy ? "Saving..." : "Save consignees"}</button>
          </div>
        </form>
      </Modal>

      <Modal
        open={editing}
        onClose={() => setEditing(false)}
        title={isVendor && canVendorEditPendingDetails ? "Edit Order" : isVendor ? "Update Shipping / Bill" : "Edit Order"}
        maxWidth={canVendorEditPendingDetails ? "max-w-5xl" : "max-w-2xl"}
      >
        <form onSubmit={saveEdit} className="space-y-4">
          {editErr && (
            <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">{editErr}</div>
          )}

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {canVendorEditPendingDetails && (
              <>
                <div>
                  <label className={labelClass}>Order No / GEM No</label>
                  <input
                    value={editForm.order_no}
                    onChange={(e) => setEF("order_no", e.target.value)}
                    className={fieldClass}
                  />
                </div>
                <div>
                  <label className={labelClass}>Order Date</label>
                  <input
                    type="date"
                    value={editForm.order_date}
                    onChange={(e) => setEF("order_date", e.target.value)}
                    className={fieldClass}
                  />
                </div>
              </>
            )}
            <div>
              <label className={labelClass}>Status</label>
              {canVendorEditPendingDetails ? (
                <input value={editForm.status} readOnly className={`${fieldClass} bg-slate-50 text-slate-600`} />
              ) : (
                <select
                  value={editForm.status}
                  onChange={(e) => setEF("status", e.target.value)}
                  disabled={isVendor && !canVendorEditShippedFields && !order?.oem_bill_no}
                  className={fieldClass}
                >
                  {(isVendor && canVendorEditShippedFields ? vendorStatusOptions : ORDER_STATUSES).map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              )}
              {isVendor && !canVendorEditShippedFields && !canVendorEditPendingDetails && !order?.oem_bill_no && (
                <p className="mt-1 text-xs text-slate-400">Available after the OEM Bill is saved.</p>
              )}
              {vendorBlockedPendingStatus && (
                <p className="mt-1 text-xs text-amber-700">
                  Pending is not available once the order is shipped or in transit with an OEM bill.
                </p>
              )}
              {canVendorEditPendingDetails && (
                <p className="mt-1 text-xs text-slate-400">Status stays Pending until the order is shipped.</p>
              )}
            </div>
            <div>
              <label className={labelClass}>OEM Bill No<Req on={needsShipping} /></label>
              <input
                value={editForm.oem_bill_no}
                onChange={(e) => setEF("oem_bill_no", e.target.value)}
                disabled={isVendor || !canManageOemBill}
                className={fieldClass}
              />
              {isVendor && (
                <p className="mt-1 text-xs text-slate-400">OEM bill updates are restricted to admin or incool users.</p>
              )}
            </div>
            {!isVendor && (
              <div>
                <label className={labelClass}>Bill Line No<Req on={needsShipping} /></label>
                <input
                  value={editForm.oem_bill_line_no}
                  onChange={(e) => setEF("oem_bill_line_no", e.target.value)}
                  disabled={!canManageOemBill}
                  className={fieldClass}
                  placeholder="e.g. 1"
                />
                <p className="mt-1 text-xs text-slate-400">Which line on this bill this order is, if the bill has several.</p>
              </div>
            )}
            {!isVendor && (
              <div>
                <label className={labelClass}>Bill Amount (₹)<Req on={needsShipping} /></label>
                <input
                  type="number" min="0" step="0.01"
                  value={editForm.oem_bill_amount}
                  onChange={(e) => {
                    const v = e.target.value;
                    // not more than the vendor's advance can cover (an unchanged or lower bill is always fine)
                    if (advanceInfo && v !== "" && Number(v) > Math.max(advanceInfo.advance, advanceInfo.existing_bill)) {
                      setLowBalance(true);
                      return;
                    }
                    setLowBalance(false);
                    setEF("oem_bill_amount", v);
                  }}
                  disabled={!canManageOemBill}
                  className={fieldClass}
                />
                {advanceInfo && (
                  <p className={`mt-1 text-xs ${lowBalance ? "font-semibold text-red-600" : "text-slate-500"}`}>
                    {lowBalance
                      ? `Low balance: this vendor's advance is only ₹${Math.max(advanceInfo.advance, advanceInfo.existing_bill).toLocaleString("en-IN")}. The bill cannot be more than that. Ask Accounts to add the advance first.`
                      : `Vendor advance available: ₹${Math.max(advanceInfo.advance, 0).toLocaleString("en-IN")}`}
                  </p>
                )}
                <p className="mt-1 text-xs text-slate-400">Saving this debits the vendor's account (Lena hai) automatically.</p>
              </div>
            )}
            {!isVendor && (
              <div>
                <label className={labelClass}>Qty (on this bill line)<Req on={needsShipping} /></label>
                <input
                  type="number" min="1" step="1"
                  value={editForm.oem_bill_qty}
                  onChange={(e) => setEF("oem_bill_qty", e.target.value)}
                  disabled={!canManageOemBill}
                  className={fieldClass}
                />
                {editForm.oem_bill_amount !== "" && editForm.oem_bill_qty !== "" && Number(editForm.oem_bill_qty) > 0 ? (
                  <p className="mt-1 text-xs text-green-700">
                    = ₹{(Number(editForm.oem_bill_amount) / Number(editForm.oem_bill_qty)).toLocaleString("en-IN", { maximumFractionDigits: 2 })} per unit — auto-divided
                  </p>
                ) : (
                  <p className="mt-1 text-xs text-slate-400">Used to auto-calculate the credit on a partial return.</p>
                )}
              </div>
            )}
            {!isVendor && (
              <div>
                <label className={labelClass}>Boxes per unit</label>
                <div className="flex gap-2">
                  {[1, 2].map((n) => (
                    <button
                      key={n}
                      type="button"
                      disabled={!canManageOemBill}
                      onClick={() => setEF("boxes_per_unit", n)}
                      className={`rounded-md border px-3 py-2 text-sm font-medium ${
                        Number(editForm.boxes_per_unit) === n
                          ? "border-brand-500 bg-brand-50 text-brand-800"
                          : "border-slate-300 text-slate-600 hover:bg-slate-50"
                      } disabled:opacity-50`}
                    >
                      {n} box{n === 1 ? "" : "es"}
                    </button>
                  ))}
                </div>
                <p className="mt-1 text-xs text-slate-400">
                  {Number(editForm.boxes_per_unit) === 2 ? "e.g. Split AC — indoor + outdoor." : "e.g. Window AC, Refrigerator."}
                </p>
              </div>
            )}

            <div>
              <label className={labelClass}>Vendor</label>
              <select
                value={editForm.vendor_id}
                onChange={(e) => setEF("vendor_id", e.target.value)}
                disabled={isVendor}
                className={fieldClass}
              >
                <option value="">- None -</option>
                {vendors.map((v) => (
                  <option key={v.id} value={v.id}>{v.name}</option>
                ))}
              </select>
            </div>
            <div>
              <label className={labelClass}>Courier<Req on={needsShipping} /></label>
              <select
                value={editForm.courier_id}
                onChange={(e) => setEF("courier_id", e.target.value)}
                disabled={isVendor}
                className={fieldClass}
              >
                <option value="">- None -</option>
                {couriers.map((c) => (
                  <option key={c.id} value={c.id}>{c.name}</option>
                ))}
              </select>
            </div>
            {(() => {
              const selectedCourier = couriers.find((c) => String(c.id) === String(editForm.courier_id));
              const isTruckCourier = selectedCourier?.courier_type === "truck";
              return (
            <div className="sm:col-span-2">
              <label className={labelClass}>{isTruckCourier ? "Amount (₹) — agreed with driver/aggregator" : "Freight Amount (₹)"}<Req on={needsShipping} /></label>
              <div className="flex gap-2">
                <input
                  type="number" min="0" step="0.01"
                  value={editForm.freight_amount}
                  onChange={(e) => setEF("freight_amount", e.target.value)}
                  disabled={isVendor}
                  className={fieldClass}
                />
                {!isVendor && !isTruckCourier && editForm.courier_id !== "" && (
                  <button
                    type="button"
                    onClick={() => { setFreightCalcOpen((v) => !v); setFreightCalcResult(null); setFreightCalcErr(""); }}
                    className="whitespace-nowrap rounded-md border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {freightCalcOpen ? "Close calculator" : "Calculate"}
                  </button>
                )}
              </div>
              <p className="mt-1 text-xs text-slate-400">Saving this credits the courier's ledger automatically.</p>
              {isTruckCourier ? (
                <p className="mt-1 text-xs text-slate-400">
                  No rate card for this courier — just the reference/trip number (LRN No field below) and the agreed amount.
                </p>
              ) : (
              <p className="mt-1 text-xs text-slate-400">
                If ODA, this is just the dispatch estimate — correct it to the courier's actual confirmed ODA charge once it's delivered.
              </p>
              )}

              {!isTruckCourier && freightCalcOpen && (
                <div className="mt-2 rounded-md border border-brand-200 bg-brand-50/40 p-3">
                  <p className="mb-2 text-xs text-slate-600">
                    Destination: <span className="font-semibold">{editForm.customer_state || "— set Customer State first —"}</span>
                  </p>
                  <div className="mb-2 flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() => setFreightCalcForm((f) => ({ ...f, weight_only: false }))}
                      className={`rounded-full px-3 py-1 text-xs font-semibold ${!freightCalcForm.weight_only ? "bg-brand-600 text-white" : "border border-slate-300 text-slate-600"}`}
                    >
                      I know L × W × H
                    </button>
                    <button
                      type="button"
                      onClick={() => setFreightCalcForm((f) => ({ ...f, weight_only: true }))}
                      className={`rounded-full px-3 py-1 text-xs font-semibold ${freightCalcForm.weight_only ? "bg-brand-600 text-white" : "border border-slate-300 text-slate-600"}`}
                    >
                      I only know the weight
                    </button>
                    <button
                      type="button"
                      onClick={() => setFreightCalcForm((f) => ({ ...f, two_box: !f.two_box }))}
                      disabled={freightCalcForm.weight_only}
                      className={`rounded-full px-3 py-1 text-xs font-semibold disabled:opacity-40 ${freightCalcForm.two_box ? "bg-brand-600 text-white" : "border border-slate-300 text-slate-600"}`}
                    >
                      2 boxes (e.g. Split AC indoor + outdoor)
                    </button>
                  </div>

                  <div className="flex flex-wrap items-end gap-2">
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-700">{freightCalcForm.two_box ? "Box 1 weight (kg)" : "Weight (kg)"}</label>
                      <input type="number" value={freightCalcForm.weight_kg} onChange={(e) => setFreightCalcForm((f) => ({ ...f, weight_kg: e.target.value }))} className="w-24 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                    </div>
                    {!freightCalcForm.weight_only && (
                      <div>
                        <label className="mb-1 block text-xs font-medium text-slate-700">{freightCalcForm.two_box ? "Box 1 L×W×H (cm)" : "L×W×H (cm, optional)"}</label>
                        <div className="flex gap-1">
                          <input type="number" value={freightCalcForm.length_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, length_cm: e.target.value }))} placeholder="L" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                          <input type="number" value={freightCalcForm.width_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, width_cm: e.target.value }))} placeholder="W" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                          <input type="number" value={freightCalcForm.height_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, height_cm: e.target.value }))} placeholder="H" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                        </div>
                      </div>
                    )}
                    <div>
                      <label className="mb-1 block text-xs font-medium text-slate-700">Pincode (optional, ODA)</label>
                      <input value={freightCalcForm.destination_pincode} onChange={(e) => setFreightCalcForm((f) => ({ ...f, destination_pincode: e.target.value }))} placeholder="e.g. 800001" className="w-28 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                    </div>
                    <label className="flex items-center gap-1.5 pb-2 text-xs text-slate-700">
                      <input type="checkbox" checked={freightCalcForm.is_oda} onChange={(e) => setFreightCalcForm((f) => ({ ...f, is_oda: e.target.checked }))} />
                      ODA
                    </label>
                  </div>

                  {freightCalcForm.two_box && !freightCalcForm.weight_only && (
                    <div className="mt-2 flex flex-wrap items-end gap-2 rounded-md bg-white/70 p-2">
                      <div>
                        <label className="mb-1 block text-xs font-medium text-slate-700">Box 2 weight (kg)</label>
                        <input type="number" value={freightCalcForm.box2_weight_kg} onChange={(e) => setFreightCalcForm((f) => ({ ...f, box2_weight_kg: e.target.value }))} className="w-24 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                      </div>
                      <div>
                        <label className="mb-1 block text-xs font-medium text-slate-700">Box 2 L×W×H (cm)</label>
                        <div className="flex gap-1">
                          <input type="number" value={freightCalcForm.box2_length_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, box2_length_cm: e.target.value }))} placeholder="L" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                          <input type="number" value={freightCalcForm.box2_width_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, box2_width_cm: e.target.value }))} placeholder="W" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                          <input type="number" value={freightCalcForm.box2_height_cm} onChange={(e) => setFreightCalcForm((f) => ({ ...f, box2_height_cm: e.target.value }))} placeholder="H" className="w-14 rounded-md border border-slate-300 px-2 py-1.5 text-sm" />
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="mt-2">
                    <button type="button" onClick={runFreightCalc} disabled={freightCalcBusy} className="rounded-md bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-900 disabled:opacity-50">
                      {freightCalcBusy ? "Calculating…" : "Calculate"}
                    </button>
                  </div>

                  {freightCalcErr && <p className="mt-2 text-xs text-rose-700">{freightCalcErr}</p>}
                  {freightCalcResult && (
                    <div className="mt-2 rounded-md border border-slate-200 bg-white p-2">
                      <p className="mb-1 text-xs text-slate-500">
                        {freightCalcResult.source_zone || "?"} → {freightCalcResult.destination_zone || "?"} · chargeable {freightCalcResult.chargeable_weight_kg}kg
                      </p>
                      {freightCalcResult.lines.map((l, i) => (
                        <div key={i} className="flex justify-between border-b border-slate-100 py-1 text-xs">
                          <span className="text-slate-600">{l.label}</span>
                          {l.amount !== 0 && <span className="font-mono">₹{l.amount.toLocaleString("en-IN")}</span>}
                        </div>
                      ))}
                      <div className="mt-1 flex items-center justify-between text-sm font-bold">
                        <span>Total freight</span>
                        <span>₹{freightCalcResult.total.toLocaleString("en-IN")}</span>
                      </div>
                      <button
                        type="button"
                        onClick={useFreightCalcResult}
                        className="mt-2 w-full rounded-md bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-brand-700"
                      >
                        Use this amount
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
              );
            })()}

            {!isVendor && editForm.status === "Returned" && (
              <div className="sm:col-span-2 rounded-md border border-amber-200 bg-amber-50 p-3">
                <div className="mb-2 flex items-center justify-between">
                  <p className="text-sm font-medium text-amber-900">Return Freight</p>
                  <button
                    type="button"
                    onClick={() => setEF("status", "Shipped")}
                    className="whitespace-nowrap rounded-md border border-amber-300 bg-white px-2 py-1 text-xs font-medium text-amber-800 hover:bg-amber-100"
                  >
                    ↻ Not actually returned — set back to Shipped
                  </button>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label className={labelClass}>Return LR No</label>
                    <input
                      value={editForm.return_lrn_no}
                      onChange={(e) => setEF("return_lrn_no", e.target.value)}
                      placeholder="e.g. DLV-RTO-88213"
                      className={fieldClass}
                    />
                    <p className="mt-1 text-xs text-amber-700">The RTO leg's own waybill — separate from the outbound LRN.</p>
                  </div>
                  <div>
                    <label className={labelClass}>Return Freight Amount (₹)</label>
                    <input
                      type="number" min="0" step="0.01"
                      value={editForm.return_freight_amount}
                      onChange={(e) => setEF("return_freight_amount", e.target.value)}
                      className={fieldClass}
                    />
                    <p className="mt-1 text-xs text-amber-700">Saving this credits the courier's ledger as its own entry — not merged with the outbound freight.</p>
                  </div>
                </div>
              </div>
            )}

            <div>
              <label className={labelClass}>Customer Name</label>
              <input
                value={editForm.customer_name}
                onChange={(e) => setEF("customer_name", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Customer Contact<Req /></label>
              <input
                value={editForm.customer_contact}
                onChange={(e) => setEF("customer_contact", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Customer Email</label>
              <input
                type="email"
                value={editForm.customer_email}
                onChange={(e) => setEF("customer_email", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Customer City</label>
              <input
                value={editForm.customer_city}
                onChange={(e) => setEF("customer_city", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Customer State</label>
              <select
                value={editForm.customer_state}
                onChange={(e) => setEF("customer_state", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              >
                <option value="">- Select -</option>
                {INDIAN_STATES_UTS.map((state) => (
                  <option key={state} value={state}>{state}</option>
                ))}
              </select>
            </div>
            <div className="md:col-span-2">
              <label className={labelClass}>Customer Address</label>
              <textarea
                rows={2}
                value={editForm.customer_address}
                onChange={(e) => setEF("customer_address", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Market</label>
              <select
                value={editForm.market}
                onChange={(e) => setEditForm((f) => ({ ...f, market: e.target.value, csd_tier: (BUYER_TYPES_BY_MARKET[e.target.value] || []).some((t) => t.value === f.csd_tier) ? f.csd_tier : "" }))}
                disabled={isVendor && !canVendorEditPendingDetails}
                className={fieldClass}
              >
                <option value="">- Select -</option>
                {MARKET_OPTIONS.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
            </div>
            {hasBuyerTypes(editForm.market) && (
              <div>
                <label className={labelClass}>Buyer type</label>
                <select
                  value={editForm.csd_tier}
                  onChange={(e) => setEF("csd_tier", e.target.value)}
                  disabled={isVendor && !canVendorEditPendingDetails}
                  className={fieldClass}
                >
                  <option value="">Unset — needs a look</option>
                  {BUYER_TYPES_BY_MARKET[editForm.market].map((t) => (
                    <option key={t.value} value={t.value}>{t.label}</option>
                  ))}
                </select>
              </div>
            )}

            {(!isVendor || canVendorEditPendingDetails) && (
              <div className="md:col-span-2 space-y-4 border-t border-slate-200 pt-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-sky-900">Consignee addresses</span>
                  <button
                    type="button"
                    onClick={() => setEditConsignees((prev) => [...prev, { ...BLANK_CONSIGNEE }])}
                    className="text-sm font-medium text-brand-700 hover:text-brand-900"
                  >
                    + Add consignee
                  </button>
                </div>
                {editConsignees.map((row, idx) => (
                  <div key={`edit-consignee-${idx}`} className="rounded-md border border-sky-100 bg-sky-50/30 p-3">
                    <div className="mb-2 flex items-center justify-between">
                      <span className="text-xs font-medium uppercase text-sky-800">
                        Consignee {editConsignees.length > 1 ? idx + 1 : ""}
                      </span>
                      <button
                        type="button"
                        onClick={() => setEditConsignees((prev) => prev.filter((_, i) => i !== idx))}
                        className="text-xs text-rose-600"
                      >
                        Remove
                      </button>
                    </div>
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                      <input
                        placeholder="Consignee name (required)"
                        value={row.consignee_name}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, consignee_name: e.target.value } : r)))}
                        className={fieldClass}
                      />
                      <input
                        placeholder="Mobile number (required, 10 digits)"
                        aria-label={`Consignee ${idx + 1} mobile number`}
                        type="tel"
                        inputMode="numeric"
                        pattern="[0-9]{10}"
                        maxLength={10}
                        value={row.contact}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, contact: e.target.value.replace(/[^0-9]/g, "") } : r)))}
                        className={fieldClass}
                      />
                      <input
                        placeholder="Email"
                        value={row.email}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, email: e.target.value } : r)))}
                        className={fieldClass}
                      />
                      <input
                        placeholder="City"
                        value={row.city}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, city: e.target.value } : r)))}
                        className={fieldClass}
                      />
                      <select
                        value={row.state}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, state: e.target.value } : r)))}
                        className={fieldClass}
                      >
                        <option value="">State</option>
                        {INDIAN_STATES_UTS.map((state) => (
                          <option key={state} value={state}>{state}</option>
                        ))}
                      </select>
                      <textarea
                        rows={2}
                        placeholder="Consignee address"
                        value={row.address}
                        onChange={(e) => setEditConsignees((prev) => prev.map((r, i) => (i === idx ? { ...r, address: e.target.value } : r)))}
                        className={`${fieldClass} md:col-span-2`}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div>
              <label className={labelClass}>Expected Delivery Date</label>
              <input
                type="date"
                value={editForm.expected_delivery_date}
                onChange={(e) => setEF("expected_delivery_date", e.target.value)}
                disabled={isVendor && !canVendorEditPendingDetails && !canVendorEditShippedFields}
                className={fieldClass}
              />
            </div>

            {!canVendorEditPendingDetails && (
              <>
            <div>
              <label className={labelClass}>LRN No<Req on={needsLrn} /></label>
              <input
                value={editForm.lrn_no}
                onChange={(e) => setEF("lrn_no", e.target.value)}
                disabled={isVendor && !canVendorEditShippedFields}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Vendor Bill No</label>
              <input
                value={editForm.vendor_bill_no}
                onChange={(e) => setEF("vendor_bill_no", e.target.value)}
                disabled={isVendor && !canVendorEditShippedFields}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Vendor Bill Date</label>
              <input
                type="date"
                value={editForm.vendor_bill_date}
                onChange={(e) => setEF("vendor_bill_date", e.target.value)}
                disabled={isVendor && !canVendorEditShippedFields}
                className={fieldClass}
              />
            </div>
            <div>
              <label className={labelClass}>Actual Delivery Date</label>
              <input
                type="date"
                value={editForm.actual_delivery_date}
                onChange={(e) => setEF("actual_delivery_date", e.target.value)}
                disabled={isVendor && !canVendorEditShippedFields}
                className={fieldClass}
              />
            </div>
              </>
            )}
          </div>

          {isVendor && canVendorEditPendingDetails && (
            <div className="rounded-md bg-slate-50 px-3 py-2 text-sm text-slate-600">
              Update order details, customer information, and line items while the order is still Pending.
            </div>
          )}

          {canVendorEditPendingDetails && (
            <VendorOrderLineItemsEditor
              lineItems={editLineItems}
              setLineItems={setEditLineItems}
              itemOptions={itemOptions}
            />
          )}

          {isVendor && canVendorEditShippedFields && (
            <div className="rounded-md bg-slate-50 px-3 py-2 text-sm text-slate-600">
              After the order is shipped, you can update LRN No, Vendor Bill No, Vendor Bill Date, delivery status, and delivery dates here.
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={editSaving}
              className="rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
            >
              {editSaving ? "Saving..." : "Save Changes"}
            </button>
          </div>
        </form>
      </Modal>

      {progressTarget && (
        <InstallationStatusEdit
          installation={progressTarget}
          onClose={() => setProgressTarget(null)}
          onSaved={() => {
            setProgressTarget(null);
            loadInstallations();
          }}
        />
      )}

      <ScanSerialsModal
        open={!!scanScope}
        onClose={() => setScanScope(null)}
        scopeLabel={scanScope?.label}
        items={scanScope?.rows || []}
        allItems={order.items || []}
        isLocked={isItemLocked}
        onReview={reviewScannedSerials}
      />

      <Modal
        open={!!importPreview}
        onClose={closeImportPreview}
        title={importPreview?.itemCode ? `Review Import: ${importPreview.itemCode}` : "Review Import"}
        maxWidth="max-w-6xl"
      >
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-sm text-slate-700">
                Review imported rows before saving. Duplicate serial rows are highlighted in red and must be removed.
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Save is available only for admin and incool users.
              </p>
            </div>
            <div className="text-sm text-slate-600">
              {importPreview?.rows.length ?? 0} row(s)
            </div>
          </div>

          {csvErr && (
            <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">
              {csvErr}
            </div>
          )}
          {csvMsg && (
            <div className="rounded-md bg-green-50 px-3 py-2 text-sm text-green-700">
              {csvMsg}
            </div>
          )}

          <div className="overflow-x-auto rounded-lg border border-slate-200">
            <table className="min-w-full text-sm">
              <thead className="bg-slate-50 text-left text-slate-600">
                <tr>
                  <th className="px-3 py-2">CSV Row</th>
                  <th className="px-3 py-2">ID</th>
                  <th className="px-3 py-2">Item Name</th>
                  <th className="px-3 py-2">Item Code</th>
                  {previewSerialColumns.map((column) => (
                    <th key={column} className="px-3 py-2">{column}</th>
                  ))}
                  <th className="px-3 py-2">Issue</th>
                  <th className="px-3 py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {previewRowsWithDuplicates.map((row) => {
                  const hasDuplicate = row.duplicateReasons.length > 0;
                  return (
                    <tr
                      key={row.previewId}
                      className={hasDuplicate ? "bg-rose-50" : "bg-white"}
                    >
                      <td className="px-3 py-2 text-slate-500">{row.rowNumber}</td>
                      <td className="px-3 py-2 font-mono text-xs text-slate-700">{row.cells["ID"] || "-"}</td>
                      <td className="px-3 py-2 text-slate-700">{row.cells["Item Name"] || "-"}</td>
                      <td className="px-3 py-2 font-mono text-slate-700">{row.cells["Item Code"] || "-"}</td>
                      {previewSerialColumns.map((column) => (
                        <td key={column} className="px-3 py-2 font-mono text-xs text-slate-700">
                          {row.cells[column] || "-"}
                        </td>
                      ))}
                      <td className="px-3 py-2">
                        {hasDuplicate ? (
                          <span className="text-xs font-medium text-rose-700">
                            {row.duplicateReasons.join("; ")}
                          </span>
                        ) : (
                          <span className="text-xs text-green-700">Ready</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <button
                          type="button"
                          onClick={() => removePreviewRow(row.previewId)}
                          disabled={csvBusy}
                          className="rounded-md border border-rose-200 px-2 py-1 text-xs font-medium text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                        >
                          Delete
                        </button>
                      </td>
                    </tr>
                  );
                })}
                {previewRowsWithDuplicates.length === 0 && (
                  <tr>
                    <td colSpan={6 + previewSerialColumns.length} className="px-3 py-6 text-center text-slate-500">
                      No rows found in the import file.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          {previewRowsWithDuplicates.some((row) => row.duplicateReasons.length > 0) && (
            <div className="rounded-md bg-rose-50 px-3 py-2 text-sm text-rose-700">
              Remove all red rows before saving this import.
            </div>
          )}

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={closeImportPreview}
              onMouseDown={(e) => e.stopPropagation()}
              onPointerDown={(e) => e.stopPropagation()}
              onPointerUp={(e) => e.stopPropagation()}
              disabled={csvBusy}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm"
            >
              Cancel
            </button>
            <button
              type="button"
              onMouseDown={(e) => e.stopPropagation()}
              onPointerDown={(e) => e.stopPropagation()}
              onPointerUp={(e) => e.stopPropagation()}
              onClick={() => { void saveImportPreview(); }}
              disabled={csvBusy || previewHasIssues || !previewHasRows || !canManageItemCsv}
              className="rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
            >
              {csvBusy ? "Saving..." : "Save Import"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
