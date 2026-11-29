import { useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";

import { api } from "../../api/client.js";
import logo from "../../assets/indcool-logo-tagline.jpg";
import patron from "../../assets/maj-gen-padhi.jpg";
import { INDIAN_STATES } from "../../constants/indianStates.js";
import { districtsOf } from "../../constants/indianDistricts.js";

// Public page behind one board's or association's link: "Apply for an INDcool Army Store" (INDcool Veteran Udyam Programme).
// Built for a phone first: three short steps, big tap targets, 16px fields (no zoom on iPhone), a sticky action bar.
// The link code decides the source and the district on the server.

const NAVY = "#2a4a96";
const NAVY_TEXT = "#2f50a0";

const css = `
@keyframes vuRise { from { opacity: 0; transform: translateY(18px); } to { opacity: 1; transform: translateY(0); } }
@keyframes vuStep { from { opacity: 0; transform: translateX(26px); } to { opacity: 1; transform: translateX(0); } }
@keyframes vuPop { 0% { transform: scale(.4); opacity: 0; } 70% { transform: scale(1.12); opacity: 1; } 100% { transform: scale(1); } }
@keyframes vuDraw { to { stroke-dashoffset: 0; } }
@keyframes vuRing { 0% { transform: scale(.6); opacity: .7; } 100% { transform: scale(2.1); opacity: 0; } }
@keyframes vuConfetti { 0% { transform: translateY(0) rotate(0); opacity: 1; } 100% { transform: translateY(160px) rotate(300deg); opacity: 0; } }
@keyframes vuLogo { from { opacity: 0; transform: scale(.92) translateY(-6px); } to { opacity: 1; transform: none; } }
.vu-bg { background: #ffffff; }
.vu-rise { animation: vuRise .6s cubic-bezier(.2,.7,.2,1) both; }
.vu-step { animation: vuStep .38s cubic-bezier(.2,.7,.2,1) both; }
.vu-pop { animation: vuPop .45s cubic-bezier(.2,.8,.3,1.2) both; }
.vu-logo { animation: vuLogo .8s ease both; }
.vu-field { min-height: 48px; font-size: 16px; transition: box-shadow .2s, border-color .2s, transform .15s; }
.vu-field:focus { outline: none; border-color: ${NAVY_TEXT}; box-shadow: 0 0 0 4px rgba(47,80,160,.16); }
select.vu-field { appearance: none; background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='14' height='9' viewBox='0 0 14 9'><path d='M1 1l6 6 6-6' fill='none' stroke='%232f50a0' stroke-width='2' stroke-linecap='round'/></svg>"); background-repeat: no-repeat; background-position: right 14px center; padding-right: 38px; }
.vu-btn { min-height: 50px; background: ${NAVY}; transition: transform .15s, box-shadow .2s, opacity .2s, background .2s; box-shadow: 0 6px 16px rgba(42,74,150,.22); }
.vu-btn:hover:not(:disabled) { transform: translateY(-1px); background: #223d80; box-shadow: 0 10px 22px rgba(42,74,150,.3); }
.vu-btn:active:not(:disabled) { transform: scale(.97); }
.vu-btn:disabled { opacity: .5; box-shadow: none; }
.vu-ghost { min-height: 50px; transition: transform .15s, background .2s; }
.vu-ghost:active { transform: scale(.97); }
.vu-check path { stroke-dasharray: 48; stroke-dashoffset: 48; animation: vuDraw .7s .25s ease forwards; }
.vu-ringp { animation: vuRing 1.6s ease-out infinite; }
.vu-conf { position: absolute; top: 0; width: 9px; height: 14px; border-radius: 2px; animation: vuConfetti 2.2s ease-in infinite; }
.vu-bar { transition: width .5s cubic-bezier(.3,.7,.2,1); }
@media (prefers-reduced-motion: reduce) { .vu-rise, .vu-step, .vu-pop, .vu-logo, .vu-btn, .vu-check path, .vu-ringp, .vu-conf, .vu-bar { animation: none !important; transition: none !important; } .vu-check path { stroke-dashoffset: 0; } }
`;

const labelCls = "mb-1.5 block text-[13px] font-bold tracking-wide text-[#2f50a0]";
const fieldCls = "vu-field w-full rounded-xl border border-[#b9c5e3] bg-white px-4 text-[#1d2f66] placeholder:text-[#8a9bc6]";
const STEPS = ["Verify", "Eligibility", "Finish"];
const PATRON_NAME = "Major General Ramesh Chandra Padhi (Retd.)";

// His portrait beside the form (above it on a phone), and the programme's tagline.
function Patron() {
  return (
    <aside className="vu-rise mb-4 flex items-center gap-4 rounded-3xl border border-[#2a4a96]/20 bg-white p-4 shadow-[0_12px_40px_-18px_rgba(42,74,150,.35)] lg:sticky lg:top-6 lg:order-2 lg:mb-0 lg:block lg:p-5 lg:text-center">
      <img src={patron} alt={PATRON_NAME} className="h-20 w-20 shrink-0 rounded-2xl object-cover object-top lg:mx-auto lg:h-72 lg:w-full" />
      <div>
        <div className="text-[11px] font-bold uppercase tracking-[.18em] text-[#2f50a0] lg:mt-4">A Veteran Welfare &amp; Empowerment Initiative by</div>
        <div className="mt-1 text-[17px] font-extrabold leading-snug text-[#2a4a96] lg:text-xl">{PATRON_NAME}</div>
        <p className="mt-3 hidden border-t border-[#2a4a96]/15 pt-3 text-[13px] leading-relaxed text-[#3a4f8a] lg:block">
          The INDcool Veteran Udyam Programme: an INDcool Army Store franchise opportunity for ex-servicemen and the armed forces.
        </p>
      </div>
    </aside>
  );
}

function newKey() {
  try { return crypto.randomUUID(); } catch { return `k-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`; }
}

function Check({ size = 88 }) {
  return (
    <svg className="vu-check" width={size} height={size} viewBox="0 0 52 52" fill="none" aria-hidden="true">
      <circle cx="26" cy="26" r="24" fill="#ffffff" stroke="#2a4a96" strokeWidth="2" />
      <path d="M15 27l8 8 15-17" stroke="#2a4a96" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Confetti() {
  const colors = ["#2a4a96", "#1f3a7d", "#2f50a0", "#2a4a96", "#223d80"];
  return (
    <div className="pointer-events-none absolute inset-x-0 top-0 h-40 overflow-hidden" aria-hidden="true">
      {Array.from({ length: 22 }).map((_, i) => (
        <span key={i} className="vu-conf" style={{ left: `${(i * 4.7) % 100}%`, background: colors[i % colors.length], animationDelay: `${(i % 7) * 0.18}s`, animationDuration: `${1.8 + (i % 5) * 0.25}s` }} />
      ))}
    </div>
  );
}

export default function ArmyStoreApply() {
  const { code } = useParams();
  const [info, setInfo] = useState({ loading: true, error: "", link: null, options: null });
  const [form, setForm] = useState({
    name: "", mobile: "+91 ", state: "", district: "", pincode: "", category: "", premises: "", business_name: "", email: "",
    investment: "", id_type: "Aadhaar number", id_number: "", want_callback: true, want_whatsapp: true, privacy_ok: false, website: "",
  });
  const [step, setStep] = useState(0);
  const [key, setKey] = useState(newKey);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(null);
  const panel = useRef(null);
  // mobile check: the application is accepted only for a number that received and returned the one-time code
  const [otp, setOtp] = useState({ sent: false, code: "", token: "", phone: "", busy: false, msg: "", err: "", wait: 0, testCode: "" });
  const verified = Boolean(otp.token) && otp.phone === form.mobile;

  useEffect(() => {
    if (otp.wait <= 0) return undefined;
    const t = setTimeout(() => setOtp((o) => ({ ...o, wait: o.wait - 1 })), 1000);
    return () => clearTimeout(t);
  }, [otp.wait]);

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  function changeMobile(value) {
    set("mobile", value);
    setOtp((o) => (o.sent || o.token ? { ...o, sent: false, code: "", token: "", phone: "", msg: "", err: "", testCode: "" } : o));
  }

  const detail = (e, fallback) => {
    const d = e.response?.data?.detail;
    return Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || fallback;
  };

  async function sendOtp() {
    setOtp((o) => ({ ...o, busy: true, err: "", msg: "" }));
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}/otp/send`, { mobile: form.mobile });
      setOtp((o) => ({ ...o, busy: false, sent: true, wait: data.resend_after_seconds || 30, msg: "A 6 digit code was sent to this number on WhatsApp.", testCode: data.test_code || "" }));
    } catch (e) {
      setOtp((o) => ({ ...o, busy: false, err: detail(e, "Could not send the code. Please try again.") }));
    }
  }

  async function checkOtp() {
    setOtp((o) => ({ ...o, busy: true, err: "" }));
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}/otp/verify`, { mobile: form.mobile, otp: otp.code });
      setOtp((o) => ({ ...o, busy: false, token: data.token, phone: form.mobile, msg: "", err: "" }));
    } catch (e) {
      setOtp((o) => ({ ...o, busy: false, err: detail(e, "Could not check the code.") }));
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

  // the fields of the step on screen must be valid before moving on
  function stepIsValid() {
    const els = panel.current ? [...panel.current.querySelectorAll("input, select")] : [];
    for (const el of els) {
      if (!el.checkValidity()) { el.reportValidity(); return false; }
    }
    return true;
  }

  function next() {
    setError("");
    if (!stepIsValid()) return;
    if (step === 0 && !verified) { setError("Please verify your mobile number with the OTP first."); return; }
    setStep((s) => Math.min(2, s + 1));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  function back() {
    setError("");
    setStep((s) => Math.max(0, s - 1));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function submit(e) {
    e.preventDefault();
    if (step < 2) { next(); return; }
    setError("");
    if (!stepIsValid()) return;
    if (!verified) { setError("Please verify your mobile number with the OTP first."); setStep(0); return; }
    setBusy(true);
    try {
      const { data } = await api.post(`/api/public/veteran-udyam/${code}`, { ...form, key, otp_token: otp.token });
      setDone(data.reference);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      setError(detail(err, "Could not send. Please try again, or call 1800 11 9515."));
    } finally {
      setBusy(false);
    }
  }

  function another() {
    setDone(null);
    setStep(0);
    setKey(newKey());
    setOtp({ sent: false, code: "", token: "", phone: "", busy: false, msg: "", err: "", wait: 0, testCode: "" });
    setForm((f) => ({ ...f, name: "", mobile: "+91 ", pincode: "", business_name: "", email: "", id_number: "", privacy_ok: false }));
  }

  if (info.loading) return <div className="grid min-h-screen place-items-center text-sm text-[#5a6fa5]"><style>{css}</style>Loading…</div>;
  if (info.error) return <div className="grid min-h-screen place-items-center px-6 text-center text-sm font-semibold text-[#2a4a96]">{info.error}</div>;
  const o = info.options;

  return (
    <div className="vu-bg relative min-h-screen overflow-x-hidden" style={{ paddingBottom: "max(24px, env(safe-area-inset-bottom))" }}>
      <style>{css}</style>

      <header className="relative text-white" style={{ background: NAVY }}>
        <div className="mx-auto flex max-w-5xl items-center justify-between gap-3 px-4 py-3">
          <span className="text-[11px] font-semibold uppercase tracking-[.18em] text-blue-100 sm:text-xs">{o.campaign}</span>
          <span className="rounded-full bg-white/15 px-3 py-1 text-[11px] font-semibold tracking-wide text-white">Made in India</span>
        </div>
        <div className="border-t border-white/20 px-4 py-1.5 text-center text-[12px] font-semibold tracking-wide text-blue-50">A Veteran Welfare &amp; Empowerment Initiative by {PATRON_NAME}</div>
      </header>

      <main className="relative mx-auto max-w-5xl px-3 pb-28 pt-5 sm:px-4 sm:pt-8">
        <div className={done ? "" : "lg:grid lg:grid-cols-[minmax(0,1fr)_300px] lg:items-start lg:gap-6"}>
        {!done && <Patron />}
        <div className="vu-rise relative overflow-hidden rounded-3xl lg:order-1 border border-[#2a4a96]/20 bg-white shadow-[0_12px_40px_-18px_rgba(42,74,150,.35)]">
          {done && <Confetti />}
          <div className="p-5 sm:p-8">
            {done ? (
              <div className="relative py-6 text-center">
                <div className="relative mx-auto grid h-24 w-24 place-items-center">
                  <span className="vu-ringp absolute inset-0 rounded-full bg-[#2a4a96]/25" />
                  <span className="vu-pop relative"><Check /></span>
                </div>
                <h1 className="vu-rise mt-5 text-2xl font-extrabold text-[#2f50a0] sm:text-3xl">Application received</h1>
                <div className="vu-rise mt-3 inline-block rounded-full bg-[#eef2fb] px-5 py-2 font-mono text-base font-bold tracking-wider text-[#2f50a0]" style={{ animationDelay: ".15s" }}>{done}</div>
                <p className="vu-rise mx-auto mt-4 max-w-md text-[15px] leading-relaxed text-[#3a4f8a]" style={{ animationDelay: ".25s" }}>
                  Your INDcool Army Store application has been received. Reference <b>{done}</b>. Our team will review it and contact you through your selected channel.
                </p>
                <div className="vu-rise mx-auto mt-8 max-w-sm rounded-3xl border border-[#2a4a96]/20 bg-white p-4 shadow-[0_12px_40px_-18px_rgba(42,74,150,.35)]" style={{ animationDelay: ".35s" }}>
                  <img src={patron} alt={PATRON_NAME} className="mx-auto h-72 w-full rounded-2xl object-cover object-top sm:h-80" />
                  <div className="mt-4 text-[11px] font-bold uppercase tracking-[.18em] text-[#2f50a0]">A Veteran Welfare &amp; Empowerment Initiative by</div>
                  <div className="mt-1 text-2xl font-extrabold leading-snug text-[#2a4a96]">{PATRON_NAME}</div>
                </div>
                <img src={logo} alt="INDcool, Made in India Made for Indians" className="mx-auto mt-7 h-16 w-auto opacity-90 mix-blend-multiply" />
                <button type="button" onClick={another} className="vu-ghost mt-6 rounded-full border-2 border-[#2f50a0] px-7 text-sm font-bold text-[#2f50a0] hover:bg-[#eef2fb]">Submit another application</button>
              </div>
            ) : (
              <form onSubmit={submit} noValidate>
                {/* top: title on the left, the INDcool logo where the page has its empty corner */}
                <div className="flex flex-col-reverse items-center gap-4 sm:flex-row sm:items-start sm:justify-between">
                  <div className="text-center sm:text-left">
                    <div className="text-[11px] font-bold uppercase tracking-[.2em] text-[#2f50a0]">{o.campaign}</div>
                    <h1 className="mt-1 text-[26px] font-extrabold leading-tight text-[#2a4a96] sm:text-3xl">Apply for an INDcool Army Store</h1>
                  </div>
                  <img src={logo} alt="INDcool, Made in India Made for Indians" className="vu-logo h-16 w-auto shrink-0 mix-blend-multiply sm:h-[76px]" />
                </div>
                <p className="mt-3 text-center text-[15px] leading-relaxed text-[#3a4f8a] sm:text-left">
                  Open to applicants across India. Open an INDcool Army Store, an INDcool franchise outlet exclusively for ex-servicemen, serving personnel of the Army, Navy, Air Force, police, BSF and other paramilitary forces, and their families. Applications are free. Shortlisted candidates receive the proposed territory, investment and commercial terms in writing.
                </p>
                <div className="mt-3 flex flex-wrap justify-center gap-2 sm:justify-start">
                  {["Free to apply", "All India", "Terms in writing"].map((t) => <span key={t} className="rounded-full bg-[#eef2fb] px-3 py-1 text-xs font-semibold text-[#2f50a0]">{t}</span>)}
                </div>

                {/* progress */}
                <div className="mt-6" aria-label={`Step ${step + 1} of 3`}>
                  <div className="relative h-2 overflow-hidden rounded-full bg-[#eef2fb]">
                    <div className="vu-bar absolute inset-y-0 left-0 rounded-full" style={{ width: `${((step + 1) / 3) * 100}%`, background: NAVY }} />
                  </div>
                  <div className="mt-2 grid grid-cols-3 text-center text-xs font-semibold">
                    {STEPS.map((s, i) => (
                      <button key={s} type="button" onClick={() => i < step && setStep(i)} className={`${i <= step ? "text-[#2a4a96]" : "text-[#8a9bc6]"} py-1`}>
                        <span className={`mx-auto mb-1 grid h-7 w-7 place-items-center rounded-full text-[12px] ${i < step ? "bg-[#2a4a96] text-white" : i === step ? "vu-pop bg-[#2a4a96] text-white" : "bg-[#e8edf8] text-[#5a6fa5]"}`}>{i < step ? "✓" : i + 1}</span>
                        {s}
                      </button>
                    ))}
                  </div>
                </div>

                <input className="absolute -left-[9999px]" tabIndex={-1} autoComplete="off" value={form.website} onChange={(e) => set("website", e.target.value)} aria-hidden="true" />

                <div ref={panel} key={step} className="vu-step mt-5 grid grid-cols-1 gap-4 sm:grid-cols-2">
                  {step === 0 && (
                    <>
                      <div className="sm:col-span-2"><label className={labelCls}>Full name *</label><input className={fieldCls} required autoComplete="name" value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="As on your ID" /></div>
                      <div className="sm:col-span-2">
                        <label className={labelCls}>Mobile *</label>
                        <div className="flex flex-wrap items-center gap-2">
                          <input className={`${fieldCls} sm:max-w-xs`} required inputMode="tel" autoComplete="tel" value={form.mobile} onChange={(e) => changeMobile(e.target.value)} disabled={verified} />
                          {verified ? (
                            <span className="vu-pop rounded-full bg-[#2a4a96] px-4 py-2 text-sm font-bold text-white">✓ Mobile verified</span>
                          ) : (
                            <button type="button" onClick={sendOtp} disabled={otp.busy || otp.wait > 0 || form.mobile.replace(/\D/g, "").length < 10} className="vu-ghost rounded-full border-2 border-[#2f50a0] px-5 text-sm font-bold text-[#2f50a0] disabled:opacity-50">
                              {otp.wait > 0 ? `Resend in ${otp.wait}s` : otp.sent ? "Resend OTP" : "Send OTP on WhatsApp"}
                            </button>
                          )}
                        </div>
                        {otp.sent && !verified && (
                          <div className="vu-step mt-3 flex flex-wrap items-center gap-2">
                            <input className={`${fieldCls} !w-44 text-center text-lg tracking-[.4em]`} inputMode="numeric" autoComplete="one-time-code" maxLength={6} placeholder="• • • • • •" value={otp.code} onChange={(e) => setOtp((x) => ({ ...x, code: e.target.value.replace(/\D/g, "") }))} />
                            <button type="button" onClick={checkOtp} disabled={otp.busy || otp.code.length !== 6} className="vu-btn rounded-full px-6 text-sm font-bold text-white">Verify</button>
                          </div>
                        )}
                        {otp.msg && !verified && <p className="mt-2 text-sm text-[#3a4f8a]">{otp.msg}</p>}
                        {otp.testCode && !verified && <p className="mt-2 rounded-lg border border-[#2a4a96]/30 bg-[#eef2fb] px-3 py-2 text-sm text-[#2a4a96]">Test mode only: your code is {otp.testCode}. In real use it comes on WhatsApp.</p>}
                        {otp.err && <p className="mt-2 text-sm font-semibold text-[#2a4a96]">{otp.err}</p>}
                      </div>
                    </>
                  )}

                  {step === 1 && (
                    <>
                      <div>
                        <label className={labelCls}>State *</label>
                        <select className={fieldCls} required value={form.state} onChange={(e) => { set("state", e.target.value); set("district", ""); }}>
                          <option value="">Choose</option>
                          {INDIAN_STATES.map((s) => <option key={s} value={s}>{s}</option>)}
                        </select>
                      </div>
                      <div>
                        <label className={labelCls}>District / city *</label>
                        {districts.length ? (
                          <select className={fieldCls} required value={form.district} onChange={(e) => set("district", e.target.value)}>
                            <option value="">Choose</option>
                            {districts.map((d) => <option key={d} value={d}>{d}</option>)}
                          </select>
                        ) : (
                          <input className={fieldCls} required value={form.district} onChange={(e) => set("district", e.target.value)} placeholder="Choose a state first" />
                        )}
                      </div>
                      <div><label className={labelCls}>PIN code *</label><input className={fieldCls} required inputMode="numeric" autoComplete="postal-code" maxLength={6} pattern="[0-9]{6}" title="6 digit PIN code" value={form.pincode} onChange={(e) => set("pincode", e.target.value.replace(/\D/g, ""))} /></div>
                      <div>
                        <label className={labelCls}>Applicant category *</label>
                        <select className={fieldCls} required value={form.category} onChange={(e) => set("category", e.target.value)}>
                          <option value="">Choose</option>
                          {o.categories.map((c) => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </div>
                      <div>
                        <label className={labelCls}>Do you have premises available? *</label>
                        <select className={fieldCls} required value={form.premises} onChange={(e) => set("premises", e.target.value)}>
                          <option value="">Choose</option>
                          {o.premises.map((c) => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </div>
                      <div>
                        <label className={labelCls}>Investment range (optional)</label>
                        <select className={fieldCls} value={form.investment} onChange={(e) => set("investment", e.target.value)}>
                          <option value="">Choose</option>
                          {o.investment.map((c) => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </div>
                    </>
                  )}

                  {step === 2 && (
                    <>
                      <div><label className={labelCls}>Business name (optional)</label><input className={fieldCls} value={form.business_name} onChange={(e) => set("business_name", e.target.value)} /></div>
                      <div><label className={labelCls}>Email (optional)</label><input className={fieldCls} type="email" autoComplete="email" inputMode="email" value={form.email} onChange={(e) => set("email", e.target.value)} /></div>
                      <div>
                        <label className={labelCls}>Service ID / Aadhaar / other government ID (optional)</label>
                        <select className={fieldCls} value={form.id_type} onChange={(e) => set("id_type", e.target.value)}>
                          {o.id_types.map((c) => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </div>
                      <div><label className={labelCls}>ID number (optional)</label><input className={fieldCls} autoComplete="off" value={form.id_number} onChange={(e) => set("id_number", e.target.value)} placeholder="Seen only by the approver" /></div>
                      <p className="rounded-xl bg-[#f3f6fd] px-4 py-3 text-[13px] leading-relaxed text-[#3a4f8a] sm:col-span-2">
                        &#128274; Optional. It helps us confirm your service quickly. It is kept encrypted, never shown in links, and seen only by the approver. If you skip it, we will ask for proof after your application is shortlisted.
                      </p>
                      {[
                        ["want_callback", "I would like a callback about this application."],
                        ["want_whatsapp", "I agree to receive WhatsApp updates from INDcool about this Army Store application. I can opt out at any time."],
                      ].map(([k, text]) => (
                        <label key={k} className="flex cursor-pointer items-start gap-3 rounded-xl border border-[#d5ddf0] px-4 py-3 text-[15px] leading-snug transition hover:border-[#2f50a0]/50 sm:col-span-2">
                          <input type="checkbox" className="mt-0.5 h-5 w-5 shrink-0 accent-[#2f50a0]" checked={form[k]} onChange={(e) => set(k, e.target.checked)} />{text}
                        </label>
                      ))}
                      <label className="flex cursor-pointer items-start gap-3 rounded-xl border border-[#d5ddf0] px-4 py-3 text-[15px] leading-snug transition hover:border-[#2f50a0]/50 sm:col-span-2">
                        <input type="checkbox" required className="mt-0.5 h-5 w-5 shrink-0 accent-[#2f50a0]" checked={form.privacy_ok} onChange={(e) => set("privacy_ok", e.target.checked)} />
                        I have read the privacy notice and agree that INDcool may use these details to process my Army Store application. *
                      </label>
                    </>
                  )}
                </div>

                {error && <div className="vu-pop mt-4 rounded-xl border-2 border-[#2a4a96] bg-[#eef2fb] px-4 py-3 text-sm font-semibold text-[#2a4a96]">{error}</div>}

                {/* actions: a sticky bar on a phone, inline on a desktop */}
                <div className="fixed inset-x-0 bottom-0 z-20 border-t border-[#d5ddf0] bg-white/90 px-4 pt-3 backdrop-blur sm:static sm:mt-6 sm:border-0 sm:bg-transparent sm:p-0 sm:backdrop-blur-none" style={{ paddingBottom: "max(12px, env(safe-area-inset-bottom))" }}>
                  <div className="mx-auto flex max-w-3xl items-center gap-3">
                    {step > 0 && <button type="button" onClick={back} className="vu-ghost rounded-full border-2 border-[#b9c5e3] px-6 text-sm font-bold text-[#3a4f8a]">Back</button>}
                    {step < 2 ? (
                      <button type="button" onClick={next} className="vu-btn flex-1 rounded-full px-8 text-base font-bold text-white sm:flex-none">Continue</button>
                    ) : (
                      <button type="submit" disabled={busy} className="vu-btn flex-1 rounded-full px-8 text-base font-bold text-white sm:flex-none">{busy ? "Sending…" : "Submit application"}</button>
                    )}
                  </div>
                </div>
                <p className="mt-6 text-center text-xs text-[#5a6fa5] sm:text-left">Questions? Call toll free 1800 11 9515 or write to info@indcool.in.</p>
                {o.whatsapp_url && <a href={o.whatsapp_url} target="_blank" rel="noreferrer" className="vu-ghost mt-3 grid place-items-center rounded-full border-2 border-[#2f50a0] px-6 text-sm font-bold text-[#2f50a0] sm:inline-grid">Ask on WhatsApp</a>}
              </form>
            )}
          </div>
        </div>
        </div>
      </main>
    </div>
  );
}
