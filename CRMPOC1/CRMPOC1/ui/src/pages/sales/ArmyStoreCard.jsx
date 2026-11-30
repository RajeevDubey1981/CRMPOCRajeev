import { useState } from "react";

import { salesApi } from "../../api/sales.js";
import { btn, errText, fieldClass, fmtDateTime } from "./salesUi.jsx";
import ArmyStoreMoney from "./ArmyStoreMoney.jsx";

export const ARMY_STAGES = [
  ["new", "New application"], ["screening", "Contacted / Screening"], ["briefing", "Briefing / Site review"], ["approval", "Approval pending"],
  ["approved", "Approved"], ["agreement", "Agreement"], ["payment", "Payment / Stock"], ["live", "Outlet live"],
  ["hold", "On hold"], ["withdrawn", "Withdrawn"], ["rejected", "Rejected"],
];
export const stageLabel = (k) => (ARMY_STAGES.find(([key]) => key === k) || [k, k])[1];
const NEEDS_REASON = ["hold", "withdrawn", "rejected"];
const LOCKED = ["agreement", "payment", "live"];

export function StageChip({ stage }) {
  const bad = ["hold", "withdrawn", "rejected"].includes(stage);
  const good = stage === "live" || stage === "approved";
  const cls = bad ? "bg-rose-100 text-rose-800" : good ? "bg-emerald-100 text-emerald-800" : "bg-indigo-100 text-indigo-800";
  return <span className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold ${cls}`}>{stageLabel(stage || "new")}</span>;
}

// "Army Store application" card on a lead: the form's answers, the stage with its approval lock, and the ID (last 4 digits only
// until an approver chooses to see it).
export default function ArmyStoreCard({ lead, isApprover, perms = {}, reload }) {
  const a = lead.application;
  const [target, setTarget] = useState(a.stage || "new");
  const [reason, setReason] = useState("");
  const [approvalRef, setApprovalRef] = useState(a.approval_ref || "");
  const [briefingAt, setBriefingAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [fullId, setFullId] = useState("");

  async function run(fn, ok) {
    setBusy(true); setMsg("");
    try { await fn(); setMsg(ok); reload(); } catch (e) { setMsg(errText(e)); } finally { setBusy(false); }
  }
  const locked = LOCKED.includes(target) && !a.approval_ref;

  return (
    <section className="mt-3 rounded-xl border border-indigo-200 bg-white p-4 shadow-sm">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-slate-800">Army Appliance Store application</h3>
        <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs text-slate-700">{a.ref}</span>
        <StageChip stage={a.stage} />
        <span className="text-xs text-slate-500">INDcool Veteran Udyam Programme</span>
      </div>
      {a.territory_review && (
        <div className="mb-3 flex flex-wrap items-center gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          This person applied again from a different district. Check the territory. Nothing was reset.
          <button type="button" className={btn.plain} disabled={busy} onClick={() => run(() => salesApi.armyTerritoryOk(lead.id), "Territory accepted")}>Territory is fine</button>
        </div>
      )}
      <dl className="grid grid-cols-[10rem_1fr] gap-y-1 text-sm">
        <dt className="text-slate-500">Applicant category</dt><dd>{a.category || "—"}</dd>
        <dt className="text-slate-500">Premises</dt><dd>{a.premises || "—"}</dd>
        <dt className="text-slate-500">Investment range</dt><dd>{a.investment || "—"}</dd>
        <dt className="text-slate-500">Requested type</dt><dd>{a.requested_type || "—"} <span className="text-xs text-slate-400">(grants nothing until onboarded)</span></dd>
        <dt className="text-slate-500">Government ID</dt>
        <dd>
          {a.has_id ? (
            <>
              {a.id_type}: <span className="font-mono">XXXX {a.id_last4}</span>{" "}
              {isApprover && !fullId && <button type="button" className="ml-2 text-xs text-indcool-blue underline" disabled={busy} onClick={() => run(async () => { const r = await salesApi.armyShowId(lead.id); setFullId(r.number); }, "The view was recorded in the history")}>Show full number</button>}
              {fullId && <span className="ml-2 rounded bg-amber-50 px-2 py-0.5 font-mono text-xs">{fullId}</span>}
            </>
          ) : <span className="text-slate-500">Not given. Ask for proof after shortlisting.</span>}
        </dd>
        <dt className="text-slate-500">Consent</dt>
        <dd>
          WhatsApp updates: <b>{a.consent_whatsapp ? "Yes" : "No"}</b> · Callback: <b>{a.consent_callback ? "Yes" : "No"}</b>
          <div className="text-xs text-slate-400">Wording version {a.consent_version}{a.consent_at ? `, ${fmtDateTime(a.consent_at)}` : ""}</div>
        </dd>
        <dt className="text-slate-500">Written approval</dt>
        <dd>{a.approval_ref ? <span className="text-emerald-700">Attached: {a.approval_ref}</span> : <span className="text-rose-600">Not attached. Agreement, payment and going live are locked.</span>}</dd>
        {a.stage_reason && <><dt className="text-slate-500">Reason</dt><dd>{a.stage_reason}</dd></>}
      </dl>

      <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
        <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Move the application</div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <select className={`${fieldClass} !w-auto`} value={target} onChange={(e) => setTarget(e.target.value)}>
            {ARMY_STAGES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          {NEEDS_REASON.includes(target) && <input className={`${fieldClass} !w-64`} placeholder="Reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} />}
          {target === "briefing" && <input className={`${fieldClass} !w-72`} placeholder="Briefing date and time, e.g. 5 Dec, 11 am (sends the WhatsApp invitation)" value={briefingAt} onChange={(e) => setBriefingAt(e.target.value)} />}
          {target === "approved" && isApprover && <input className={`${fieldClass} !w-96`} placeholder="Written approval: who gave it, reference, date" value={approvalRef} onChange={(e) => setApprovalRef(e.target.value)} />}
          <button type="button" className={btn.primary} disabled={busy || target === a.stage || locked} onClick={() => run(() => salesApi.armyStage(lead.id, { stage: target, reason, approval_ref: approvalRef, briefing_at: briefingAt }), `Moved to ${stageLabel(target)}`)}>Move</button>
        </div>
        {locked && <p className="mt-1 text-xs text-rose-600">Locked: attach the written approval first (an approver marks it Approved).</p>}
        {target === "approved" && !isApprover && <p className="mt-1 text-xs text-slate-500">Only an approver can mark an application approved.</p>}
        {msg && <p className="mt-1 text-xs text-slate-600">{msg}</p>}
      </div>
      <ArmyStoreMoney lead={lead} perms={perms} reload={reload} />
    </section>
  );
}
