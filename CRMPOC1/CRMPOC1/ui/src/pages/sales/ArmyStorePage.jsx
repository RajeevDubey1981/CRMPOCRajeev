import { useState } from "react";
import { Link } from "react-router-dom";

import { salesApi } from "../../api/sales.js";
import { INDIAN_STATES } from "../../constants/indianStates.js";
import { districtsOf } from "../../constants/indianDistricts.js";
import { Notice, SalesTabs, btn, errText, fieldClass, useAsync, useSales } from "./salesUi.jsx";
import ArmyStoreFlyer from "./ArmyStoreFlyer.jsx";

// Who usually sends applicants. Each box below is a list to pick from and can also be typed in freely.
const SOURCE_CHOICES = [
  "District Sainik Board", "Zila Sainik Welfare Office", "Rajya Sainik Board", "Veterans Association", "Ex-Servicemen League",
  "Army Unit / Regimental Centre", "Police Welfare Association", "Paramilitary Welfare Association", "Website", "WhatsApp", "Social media", "Word of mouth", "Event or camp",
];

// Sales > Army Store: the INDcool Veteran Udyam Programme at a glance, and the links (one per board or association).
export default function ArmyStorePage() {
  const { status, has } = useSales();
  const { data: sum, reload: reloadSum } = useAsync(() => salesApi.armySummary(), []);
  const { data: links, reload: reloadLinks } = useAsync(() => (has("connect") || status?.is_admin ? salesApi.armyLinks() : Promise.resolve([])), []);
  const canLinks = has("connect") || status?.is_admin;
  const { data: cfg, reload: reloadCfg } = useAsync(() => salesApi.armySettings(), []);
  const [amounts, setAmounts] = useState(null);
  const [form, setForm] = useState({ label: "", source: "District Sainik Board", state: "", district: "" });
  const [msg, setMsg] = useState("");
  const [copied, setCopied] = useState("");
  const [flyerFor, setFlyerFor] = useState(null);
  // suggestions: the fixed list plus whatever was typed before, so a new board typed once is offered next time
  const sourceOptions = [...new Set([...SOURCE_CHOICES, ...(links || []).map((l) => l.source).filter(Boolean)])];
  const districtOptions = districtsOf(form.state);
  const nameOptions = [...new Set([form.district && `${form.source}, ${form.district}`, form.state && !form.district && `${form.source}, ${form.state}`, `${form.source}, all India`, ...(links || []).map((l) => l.label)].filter(Boolean))];

  async function add(e) {
    e.preventDefault();
    setMsg("");
    try {
      await salesApi.armyAddLink({ label: form.label, source: form.source, state: form.state || null, district: form.district || null });
      setForm({ label: "", source: "District Sainik Board", state: "", district: "" });
      reloadLinks();
    } catch (err) { setMsg(errText(err)); }
  }
  async function toggle(l) {
    try { await salesApi.armySwitchLink(l.id, !l.is_active); reloadLinks(); } catch (err) { setMsg(errText(err)); }
  }
  const full = (l) => l.url || `${window.location.origin}${l.path}`;
  async function copy(l) {
    try { await navigator.clipboard.writeText(full(l)); setCopied(l.code); setTimeout(() => setCopied(""), 1500); } catch { setMsg(full(l)); }
  }

  const t = sum?.totals || {};
  const tiles = [
    ["Applications", t.applications, false], ["Qualified", t.qualified, false], ["Approvals pending", t.approvals_pending, false],
    ["Overdue follow-ups", t.overdue, true], ["Territory to check", t.territory_review, true], ["Outlets live", t.live, false],
  ];

  return (
    <div>
      <SalesTabs />
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-slate-800">Army Appliance Store</h1>
          <p className="text-xs text-slate-500">INDcool Veteran Udyam Programme, a Veteran Welfare & Empowerment Initiative by Major General Ramesh Chandra Padhi (Retd.). Applications from ex-servicemen and serving personnel across India.</p>
        </div>
        <Link to="/sales/leads?campaign=veteran_udyam&status=all" className={btn.primary}>Open the applications</Link>
      </div>
      {msg && <Notice tone="bad">{msg}</Notice>}

      <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
        {tiles.map(([label, n, red]) => (
          <div key={label} className="rounded-lg border border-slate-200 bg-white p-3 shadow-sm">
            <div className={`text-2xl font-semibold tabular-nums ${red && n ? "text-rose-600" : "text-slate-800"}`}>{n ?? 0}</div>
            <div className="text-[11px] text-slate-500">{label}</div>
          </div>
        ))}
      </div>

      {cfg && (
        <section className="mb-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="mb-1 text-sm font-semibold text-slate-800">Franchise investment</h2>
          <p className="mb-2 text-xs text-slate-500">Per store: the refundable security and the opening stock are kept apart. Going live needs both verified by Finance and the stock confirmed ready by Operations.</p>
          {amounts ? (
            <div className="flex flex-wrap items-end gap-2">
              <div><label className="mb-1 block text-xs text-slate-500">Refundable security (Rs)</label><input className={`${fieldClass} !w-40`} type="number" value={amounts.security} onChange={(e) => setAmounts({ ...amounts, security: e.target.value })} /></div>
              <div><label className="mb-1 block text-xs text-slate-500">Opening stock (Rs)</label><input className={`${fieldClass} !w-40`} type="number" value={amounts.stock} onChange={(e) => setAmounts({ ...amounts, stock: e.target.value })} /></div>
              <button type="button" className={btn.primary} onClick={async () => { try { await salesApi.armyPutSettings({ security: Number(amounts.security), stock: Number(amounts.stock) }); setAmounts(null); reloadCfg(); } catch (err) { setMsg(errText(err)); } }}>Save</button>
              <button type="button" className={btn.plain} onClick={() => setAmounts(null)}>Cancel</button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-4 text-sm">
              <span>Security: <b>Rs {Number(cfg.security).toLocaleString("en-IN")}</b></span>
              <span>Opening stock: <b>Rs {Number(cfg.stock).toLocaleString("en-IN")}</b></span>
              <span>Total: <b>Rs {Number(cfg.security + cfg.stock).toLocaleString("en-IN")}</b></span>
              {status?.is_admin && <button type="button" className={btn.plain} onClick={() => setAmounts({ security: cfg.security, stock: cfg.stock })}>Change</button>}
            </div>
          )}
          <div className="mt-3 space-y-1 text-xs text-slate-600">
            <div>Apply on WhatsApp link: {cfg.apply_link ? <a className="text-indcool-blue underline" href={cfg.apply_link} target="_blank" rel="noreferrer">{cfg.apply_link}</a> : <i>set ARMY_WHATSAPP_NUMBER on the server</i>}</div>
            <div>Buyer link for the customer QR: {cfg.buyer_link ? <a className="text-indcool-blue underline" href={cfg.buyer_link} target="_blank" rel="noreferrer">{cfg.buyer_link}</a> : <i>set ARMY_WHATSAPP_NUMBER on the server</i>}. Buyers go into Sales as CSD leads, not as applications.</div>
          </div>
        </section>
      )}

      <section className="mb-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h2 className="mb-2 text-sm font-semibold text-slate-800">Where applications stand</h2>
        <div className="flex gap-2 overflow-x-auto pb-1">
          {(sum?.stages || []).map((s) => (
            <Link key={s.key} to={`/sales/leads?campaign=veteran_udyam&status=all&stage=${s.key}`} className="min-w-[8.5rem] rounded-lg bg-slate-50 p-2 hover:bg-sky-50">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">{s.label}</div>
              <div className="text-xl font-semibold text-slate-800">{s.count}</div>
            </Link>
          ))}
        </div>
      </section>

      <section className="mb-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h2 className="mb-2 text-sm font-semibold text-slate-800">By district and source</h2>
        <table className="min-w-full text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-slate-500"><tr><th className="py-1 pr-3">District</th><th className="pr-3">Source</th><th className="pr-3">Applications</th><th className="pr-3">Qualified</th><th>Live</th></tr></thead>
          <tbody className="divide-y divide-slate-100">
            {(sum?.by_district_source || []).map((r) => <tr key={r.district + r.source}><td className="py-1 pr-3">{r.district}</td><td className="pr-3">{r.source}</td><td className="pr-3">{r.applications}</td><td className="pr-3">{r.qualified}</td><td>{r.live}</td></tr>)}
            {(sum?.by_district_source || []).length === 0 && <tr><td colSpan={5} className="py-3 text-center text-slate-500">No applications yet.</td></tr>}
          </tbody>
        </table>
      </section>

      {canLinks && (
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="mb-1 text-sm font-semibold text-slate-800">Application links</h2>
          <p className="mb-3 text-xs text-slate-500">One link per board or association. The link decides the source. Leave state and district empty for an all-India link.</p>
          <form onSubmit={add} className="mb-3 flex flex-wrap items-end gap-2">
            <div><label className="mb-1 block text-xs text-slate-500">Source (pick or type)</label><input className={`${fieldClass} !w-56`} list="army-source-list" value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} placeholder="District Sainik Board" /></div>
            <div><label className="mb-1 block text-xs text-slate-500">State (pick or type)</label><input className={`${fieldClass} !w-48`} list="army-state-list" value={form.state} onChange={(e) => setForm({ ...form, state: e.target.value, district: INDIAN_STATES.includes(e.target.value) && e.target.value !== form.state ? "" : form.district })} placeholder="All India" /></div>
            <div><label className="mb-1 block text-xs text-slate-500">District (pick or type)</label><input className={`${fieldClass} !w-48`} list="army-district-list" value={form.district} onChange={(e) => setForm({ ...form, district: e.target.value })} placeholder={form.state ? "All districts" : "Pick a state first, or type"} /></div>
            <div><label className="mb-1 block text-xs text-slate-500">Name of the link * (pick or type)</label><input className={`${fieldClass} !w-72`} required list="army-name-list" value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} placeholder="District Sainik Board, Lucknow" /></div>
            <datalist id="army-source-list">{sourceOptions.map((v) => <option key={v} value={v} />)}</datalist>
            <datalist id="army-state-list">{INDIAN_STATES.map((v) => <option key={v} value={v} />)}</datalist>
            <datalist id="army-district-list">{districtOptions.map((v) => <option key={v} value={v} />)}</datalist>
            <datalist id="army-name-list">{nameOptions.map((v) => <option key={v} value={v} />)}</datalist>
            <button type="submit" className={btn.primary}>Make a link</button>
          </form>
          <table className="min-w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500"><tr><th className="py-1 pr-3">Name</th><th className="pr-3">Source</th><th className="pr-3">Area</th><th className="pr-3">Applications</th><th className="pr-3">Link</th><th></th></tr></thead>
            <tbody className="divide-y divide-slate-100">
              {(links || []).map((l) => (
                <tr key={l.id} className={l.is_active ? "" : "opacity-50"}>
                  <td className="py-1.5 pr-3 font-medium">{l.label}</td><td className="pr-3">{l.source}</td>
                  <td className="pr-3">{[l.district, l.state].filter(Boolean).join(", ") || "All India"}</td><td className="pr-3">{l.applications}</td>
                  <td className="pr-3"><a className="text-indcool-blue hover:underline" href={full(l)} target="_blank" rel="noreferrer">{full(l)}</a></td>
                  <td className="whitespace-nowrap">
                    <button type="button" className={btn.plain} onClick={() => copy(l)}>{copied === l.code ? "Copied" : "Copy link"}</button>
                    <button type="button" className={btn.plain} onClick={() => setFlyerFor(l)}>Flyer</button>
                    <button type="button" className={btn.plain} onClick={() => toggle(l)}>{l.is_active ? "Switch off" : "Switch on"}</button>
                  </td>
                </tr>
              ))}
              {(links || []).length === 0 && <tr><td colSpan={6} className="py-3 text-center text-slate-500">No link yet. Make the first one above.</td></tr>}
            </tbody>
          </table>
        </section>
      )}
      {flyerFor && <ArmyStoreFlyer link={flyerFor} url={full(flyerFor)} onClose={() => setFlyerFor(null)} />}
    </div>
  );
}
