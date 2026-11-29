import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";

import { api } from "../../api/client.js";
import { INDIAN_STATES } from "../../constants/indianStates.js";
import { districtsOf } from "../../constants/indianDistricts.js";

// Public page behind one board's or association's link: "Apply for an INDcool Army Store".
// INDcool Veteran Udyam Programme. The link code decides the source and the district on the server.

const field = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-[#2f50a0] focus:outline-none focus:ring-1 focus:ring-[#2f50a0]";
const label = "mb-1 block text-xs font-bold text-[#2f50a0]";

function newKey() {
  try { return crypto.randomUUID(); } catch { return `k-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`; }
}

export default function ArmyStoreApply() {
  const { code } = useParams();
  const [info, setInfo] = useState({ loading: true, error: "", link: null, options: null });
  const [form, setForm] = useState({
    name: "", mobile: "+91 ", state: "", district: "", pincode: "", category: "", premises: "", business_name: "", email: "",
    investment: "", id_type: "Aadhaar number", id_number: "", want_callback: true, want_whatsapp: true, privacy_ok: false, website: "",
  });
  const [key, setKey] = useState(newKey);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(null);
  // mobile check: the application is accepted only for a number that received and returned the one-time code
  const [otp, setOtp] = useState({ sent: false, code: "", token: "", phone: "", busy: false, msg: "", err: "", wait: 0, testCode: "" });
  const verified = Boolean(otp.token) && otp.phone === form.mobile;

  useEffect(() => {
    if (otp.wait <= 0) return undefined;
    const t = setTimeout(() => setOtp((o) => ({ ...o, wait: o.wait - 1 })), 1000);
    return () => clearTimeout(t);
  }, [otp.wait]);

  function changeMobile(value) {
    set("mobile", value);
    setOtp((o) => (o.sent || o.token ? { ...o, sent: false, code: "", token: "", phone: "", msg: "", err: "", testCode: "" } : o));
  }

  async function sendOtp() {
    setOtp((o) => ({ ...o, busy: true, err: "", msg: "" }));
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}/otp/send`, { mobile: form.mobile });
      setOtp((o) => ({ ...o, busy: false, sent: true, wait: data.resend_after_seconds || 30, msg: "A 6 digit code was sent to this number on WhatsApp.", testCode: data.test_code || "" }));
    } catch (e) {
      const d = e.response?.data?.detail;
      setOtp((o) => ({ ...o, busy: false, err: Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || "Could not send the code. Please try again." }));
    }
  }

  async function checkOtp() {
    setOtp((o) => ({ ...o, busy: true, err: "" }));
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}/otp/verify`, { mobile: form.mobile, otp: otp.code });
      setOtp((o) => ({ ...o, busy: false, token: data.token, phone: form.mobile, msg: "", err: "" }));
    } catch (e) {
      const d = e.response?.data?.detail;
      setOtp((o) => ({ ...o, busy: false, err: Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || "Could not check the code." }));
    }
  }

  useEffect(() => {
    Promise.all([api.get(`/api/public/veteran-udyam/${code}`), api.get("/api/public/veteran-udyam/options")])
      .then(([l, o]) => {
        setInfo({ loading: false, error: "", link: l.data, options: o.data });
        setForm((f) => ({ ...f, state: l.data.state || f.state, district: l.data.district || f.district }));
      })
      .catch((e) => setInfo({ loading: false, error: e.response?.data?.detail || "This link is not valid.", link: null, options: null }));
  }, [code]);

  const districts = useMemo(() => districtsOf(form.state), [form.state]);
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  async function submit(e) {
    e.preventDefault();
    setError("");
    if (!e.currentTarget.checkValidity()) { e.currentTarget.reportValidity(); return; }
    if (!verified) { setError("Please verify your mobile number with the OTP first."); return; }
    setBusy(true);
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}`, { ...form, key, otp_token: otp.token });
      setDone(data.reference);
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || "Could not send. Please try again, or call 1800 11 9515.");
    } finally {
      setBusy(false);
    }
  }

  function another() {
    setDone(null);
    setKey(newKey());
    setOtp({ sent: false, code: "", token: "", phone: "", busy: false, msg: "", err: "", wait: 0, testCode: "" });
    setForm((f) => ({ ...f, name: "", mobile: "+91 ", pincode: "", business_name: "", email: "", id_number: "", privacy_ok: false }));
  }

  if (info.loading) return <div className="p-8 text-center text-sm text-slate-500">Loading…</div>;
  if (info.error) return <div className="p-8 text-center text-sm text-rose-700">{info.error}</div>;
  const o = info.options;

  return (
    <div className="min-h-screen bg-white">
      <div className="bg-[#2a4a96] px-5 py-3 text-white">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-2">
          <b className="text-xl tracking-wide">INDcool&reg;</b>
          <span className="text-[11px] uppercase tracking-widest text-[#aebdce]">{o.campaign}</span>
        </div>
      </div>
      <main className="mx-auto max-w-3xl px-4 py-6">
        <div className="rounded-2xl border border-slate-200 p-6 shadow-md">
          {done ? (
            <div className="py-8 text-center">
              <div className="text-5xl text-emerald-600">&#10003;</div>
              <h1 className="mt-3 text-2xl font-bold text-[#2f50a0]">Application received</h1>
              <p className="mt-2 text-sm text-slate-600">
                Your INDcool Army Store application has been received. Reference <b>{done}</b>. Our team will review it and contact you through your selected channel.
              </p>
              <button type="button" onClick={another} className="mt-5 rounded-full bg-[#2f50a0] px-7 py-3 text-sm font-bold text-white">Submit another application</button>
            </div>
          ) : (
            <form onSubmit={submit}>
              <div className="text-[11px] font-bold uppercase tracking-widest text-[#2f50a0]">{o.campaign}</div>
              <h1 className="mt-1 text-2xl font-bold text-[#2f50a0]">Apply for an INDcool Army Store</h1>
              <p className="mb-5 mt-2 text-sm leading-relaxed text-slate-600">
                Open to applicants across India. Open an INDcool Army Store, an INDcool franchise outlet exclusively for ex-servicemen, serving personnel of the Army, Navy, Air Force, police, BSF and other paramilitary forces, and their families. Applications are free. Shortlisted candidates receive the proposed territory, investment and commercial terms in writing.
              </p>
              <input className="absolute -left-[9999px]" tabIndex={-1} autoComplete="off" value={form.website} onChange={(e) => set("website", e.target.value)} aria-hidden="true" />
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div><label className={label}>Full name *</label><input className={field} required value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="As on your ID" /></div>
                <div className="md:col-span-2">
                  <label className={label}>Mobile *</label>
                  <div className="flex flex-wrap items-center gap-2">
                    <input className={`${field} max-w-xs`} required inputMode="tel" value={form.mobile} onChange={(e) => changeMobile(e.target.value)} disabled={verified} />
                    {verified ? (
                      <span className="rounded-full bg-emerald-50 px-3 py-1.5 text-xs font-bold text-emerald-700">&#10003; Mobile verified</span>
                    ) : (
                      <button type="button" onClick={sendOtp} disabled={otp.busy || otp.wait > 0 || form.mobile.replace(/\D/g, "").length < 10} className="rounded-full border border-[#2f50a0] px-4 py-1.5 text-xs font-bold text-[#2f50a0] disabled:opacity-50">
                        {otp.wait > 0 ? `Resend in ${otp.wait}s` : otp.sent ? "Resend OTP" : "Send OTP on WhatsApp"}
                      </button>
                    )}
                  </div>
                  {otp.sent && !verified && (
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <input className={`${field} max-w-[11rem] tracking-widest`} inputMode="numeric" maxLength={6} placeholder="6 digit code" value={otp.code} onChange={(e) => setOtp((o) => ({ ...o, code: e.target.value.replace(/\D/g, "") }))} />
                      <button type="button" onClick={checkOtp} disabled={otp.busy || otp.code.length !== 6} className="rounded-full bg-[#2f50a0] px-4 py-1.5 text-xs font-bold text-white disabled:opacity-50">Verify</button>
                    </div>
                  )}
                  {otp.msg && !verified && <p className="mt-1 text-xs text-slate-600">{otp.msg}</p>}
                  {otp.testCode && !verified && <p className="mt-1 rounded bg-amber-50 px-2 py-1 text-xs text-amber-800">Test mode only: your code is {otp.testCode}. In real use it comes on WhatsApp.</p>}
                  {otp.err && <p className="mt-1 text-xs text-rose-700">{otp.err}</p>}
                </div>
                <div>
                  <label className={label}>State *</label>
                  <select className={field} required value={form.state} onChange={(e) => { set("state", e.target.value); set("district", ""); }}>
                    <option value="">Choose</option>
                    {INDIAN_STATES.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                </div>
                <div>
                  <label className={label}>District / city *</label>
                  {districts.length ? (
                    <select className={field} required value={form.district} onChange={(e) => set("district", e.target.value)}>
                      <option value="">Choose</option>
                      {districts.map((d) => <option key={d} value={d}>{d}</option>)}
                    </select>
                  ) : (
                    <input className={field} required value={form.district} onChange={(e) => set("district", e.target.value)} />
                  )}
                </div>
                <div><label className={label}>PIN code *</label><input className={field} required inputMode="numeric" maxLength={6} pattern="[0-9]{6}" value={form.pincode} onChange={(e) => set("pincode", e.target.value.replace(/\D/g, ""))} /></div>
                <div>
                  <label className={label}>Applicant category *</label>
                  <select className={field} required value={form.category} onChange={(e) => set("category", e.target.value)}>
                    <option value="">Choose</option>
                    {o.categories.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
                <div>
                  <label className={label}>Do you have premises available? *</label>
                  <select className={field} required value={form.premises} onChange={(e) => set("premises", e.target.value)}>
                    <option value="">Choose</option>
                    {o.premises.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
                <div>
                  <label className={label}>Investment range (optional)</label>
                  <select className={field} value={form.investment} onChange={(e) => set("investment", e.target.value)}>
                    <option value="">Choose</option>
                    {o.investment.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
                <div><label className={label}>Business name (optional)</label><input className={field} value={form.business_name} onChange={(e) => set("business_name", e.target.value)} /></div>
                <div><label className={label}>Email (optional)</label><input className={field} type="email" value={form.email} onChange={(e) => set("email", e.target.value)} /></div>
                <div>
                  <label className={label}>Service ID / Aadhaar / other government ID (optional)</label>
                  <select className={field} value={form.id_type} onChange={(e) => set("id_type", e.target.value)}>
                    {o.id_types.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                </div>
                <div><label className={label}>ID number (optional)</label><input className={field} autoComplete="off" value={form.id_number} onChange={(e) => set("id_number", e.target.value)} placeholder="Seen only by the approver" /></div>
                <p className="text-xs text-slate-500 md:col-span-2">
                  Optional. It helps us confirm your service quickly. It is kept encrypted, never shown in links, and seen only by the approver. If you skip it, we will ask for proof after your application is shortlisted.
                </p>
                <label className="flex items-start gap-2 text-sm md:col-span-2"><input type="checkbox" className="mt-1" checked={form.want_callback} onChange={(e) => set("want_callback", e.target.checked)} />I would like a callback about this application.</label>
                <label className="flex items-start gap-2 text-sm md:col-span-2"><input type="checkbox" className="mt-1" checked={form.want_whatsapp} onChange={(e) => set("want_whatsapp", e.target.checked)} />I agree to receive WhatsApp updates from INDcool about this Army Store application. I can opt out at any time.</label>
                <label className="flex items-start gap-2 text-sm md:col-span-2"><input type="checkbox" required className="mt-1" checked={form.privacy_ok} onChange={(e) => set("privacy_ok", e.target.checked)} />I have read the privacy notice and agree that INDcool may use these details to process my Army Store application. *</label>
              </div>
              {error && <div className="mt-4 rounded-lg border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800">{error}</div>}
              <button type="submit" disabled={busy} className="mt-5 rounded-full bg-[#2f50a0] px-8 py-3 text-sm font-bold text-white disabled:opacity-60">{busy ? "Sending…" : "Submit application"}</button>
              {o.whatsapp_url && <a href={o.whatsapp_url} target="_blank" rel="noreferrer" className="ml-3 mt-5 inline-block rounded-full border border-[#2f50a0] px-6 py-3 text-sm font-bold text-[#2f50a0]">Ask on WhatsApp</a>}
              <p className="mt-3 text-xs text-slate-500">Questions? Call toll free 1800 11 9515 or write to info@indcool.in.</p>
            </form>
          )}
        </div>
      </main>
    </div>
  );
}
