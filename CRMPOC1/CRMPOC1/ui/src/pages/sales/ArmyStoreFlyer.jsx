import { useMemo } from "react";
import qrcode from "qrcode-generator";

import logo from "../../assets/indcool-logo-tagline.jpg";
import patron from "../../assets/maj-gen-padhi.jpg";

// The flyer for one application link: the state or district comes from the link, the QR opens that link.
// Print it from here (Print flyer) or save the page as PDF; the posters on WhatsApp are screenshots of the same sheet.
const NAVY = "#2a4a96";
const HINDI = {
  "Andaman and Nicobar Islands": "अंडमान और निकोबार द्वीप समूह", "Andhra Pradesh": "आंध्र प्रदेश", "Arunachal Pradesh": "अरुणाचल प्रदेश", Assam: "असम",
  Bihar: "बिहार", Chandigarh: "चंडीगढ़", Chhattisgarh: "छत्तीसगढ़", "Dadra and Nagar Haveli and Daman and Diu": "दादरा और नगर हवेली और दमन और दीव",
  Delhi: "दिल्ली", Goa: "गोवा", Gujarat: "गुजरात", Haryana: "हरियाणा", "Himachal Pradesh": "हिमाचल प्रदेश", "Jammu and Kashmir": "जम्मू और कश्मीर",
  Jharkhand: "झारखंड", Karnataka: "कर्नाटक", Kerala: "केरल", Ladakh: "लद्दाख", Lakshadweep: "लक्षद्वीप", "Madhya Pradesh": "मध्य प्रदेश",
  Maharashtra: "महाराष्ट्र", Manipur: "मणिपुर", Meghalaya: "मेघालय", Mizoram: "मिज़ोरम", Nagaland: "नागालैंड", Odisha: "ओडिशा",
  Puducherry: "पुदुचेरी", Punjab: "पंजाब", Rajasthan: "राजस्थान", Sikkim: "सिक्किम", "Tamil Nadu": "तमिलनाडु", Telangana: "तेलंगाना",
  Tripura: "त्रिपुरा", "Uttar Pradesh": "उत्तर प्रदेश", Uttarakhand: "उत्तराखंड", "West Bengal": "पश्चिम बंगाल",
};

function qrImage(url) {
  const q = qrcode(0, "Q");
  q.addData(url);
  q.make();
  return q.createDataURL(8, 32);
}

const ICON = { fill: "none", stroke: NAVY, strokeWidth: 2.2, strokeLinecap: "round", strokeLinejoin: "round" };

export default function ArmyStoreFlyer({ link, url, onClose }) {
  const state = link.state || "";
  const area = link.district ? `${link.district}, ${state}` : state;
  const tag = area ? `FOR ${area.toUpperCase()}` : "ALL INDIA";
  const hindi = area ? `${HINDI[state] || state} में` : "पूरे भारत में";
  const img = useMemo(() => { try { return qrImage(url); } catch { return ""; } }, [url]);

  return (
    <div className="fixed inset-0 z-50 overflow-auto bg-slate-900/60 p-3 print:static print:bg-white print:p-0">
      <style>{`@media print { body * { visibility: hidden !important; } #army-flyer, #army-flyer * { visibility: visible !important; } #army-flyer { position: absolute; left: 0; top: 0; width: 100%; box-shadow: none !important; } .no-print { display: none !important; } @page { margin: 8mm; } }`}</style>
      <div className="no-print mx-auto mb-3 flex max-w-[520px] items-center justify-between gap-2 rounded-lg bg-white px-3 py-2 text-sm shadow">
        <span className="truncate font-semibold text-slate-800">Flyer: {link.label}</span>
        <span className="flex gap-2">
          <button type="button" className="rounded-md bg-indcool-blue px-3 py-1.5 text-white" onClick={() => window.print()}>Print flyer</button>
          <button type="button" className="rounded-md border border-slate-300 px-3 py-1.5 text-slate-700" onClick={onClose}>Close</button>
        </span>
      </div>

      <div id="army-flyer" className="mx-auto max-w-[520px] overflow-hidden rounded-2xl bg-white shadow-xl" style={{ border: `3px solid ${NAVY}`, color: "#1d2b4f" }}>
        <div className="bg-white px-5 pb-2.5 pt-3.5 text-center"><img src={logo} alt="INDcool, Made in India Made for Indians" className="mx-auto h-16 w-auto max-w-full" /></div>
        <div className="px-5 py-5 text-center text-white" style={{ background: NAVY }}>
          <div className="text-[11px] font-black uppercase tracking-[.2em] opacity-90">INDcool Veteran Udyam Programme{area ? ` · ${area}` : ""}</div>
          <div className="mt-3 inline-block rounded-full bg-white px-6 py-1.5 text-lg font-black tracking-[.2em]" style={{ color: NAVY }}>{tag}</div>
          <h1 className="mt-2 text-[30px] font-black leading-tight">Now own an Army Appliance Store</h1>
          <div className="text-[17px] font-extrabold">{hindi} सिर्फ ₹10 लाख से शुरू कीजिए अपना आर्मी अप्लायंस स्टोर</div>
        </div>
        <div className="grid grid-cols-[110px_minmax(0,1fr)] items-center gap-4 border-b border-[#c9d3ee] bg-[#eef2fb] px-5 py-4">
          <img src={patron} alt="Major General Ramesh Chandra Padhi (Retd.)" className="h-32 w-[110px] rounded-xl object-cover object-top" style={{ border: `2px solid ${NAVY}` }} />
          <div>
            <div className="text-[11px] font-black uppercase tracking-[.14em]" style={{ color: NAVY }}>A Veteran Welfare &amp; Empowerment Initiative by</div>
            <div className="mt-1 text-xl font-black leading-snug" style={{ color: NAVY }}>Major General Ramesh Chandra Padhi (Retd.)</div>
          </div>
        </div>

        <div className="p-5">
          <div className="rounded-xl py-3.5 text-center text-white" style={{ background: NAVY }}>
            <div className="text-[13px] font-bold">Start from just</div>
            <div className="text-5xl font-black leading-none">₹10 lakh</div>
            <div className="mt-1 text-[13px] font-bold">Your own INDcool store, with brand and team support</div>
          </div>

          <p className="mb-2 mt-5 text-xs font-black uppercase tracking-[.14em]" style={{ color: NAVY }}>The INDcool CSD Approved Range</p>
          <div className="grid grid-cols-3 gap-2 text-center">
            {[["Split AC", <><rect x="6" y="10" width="68" height="24" rx="5" /><path d="M12 26h56M14 18h12M62 18h4M20 42c4 4 4 8 0 12M40 42c4 4 4 8 0 12M60 42c4 4 4 8 0 12" /></>],
              ["Window AC", <><rect x="8" y="12" width="64" height="40" rx="4" /><rect x="14" y="18" width="40" height="28" rx="2" /><path d="M20 24h28M20 30h28M20 36h28M60 38h6M60 44h6" /><circle cx="63" cy="24" r="3" /></>],
              ["Refrigerator", <><rect x="26" y="3" width="28" height="58" rx="4" /><path d="M26 22h28M32 11v7M32 28v10" /></>]].map(([name, shape]) => (
              <div key={name} className="rounded-xl border-2 border-[#c9d3ee] px-1 pb-2 pt-2.5">
                <svg viewBox="0 0 80 64" className="mx-auto h-16 w-full max-w-[84px]" {...ICON} aria-hidden="true">{shape}</svg>
                <b className="mt-0.5 block text-[13px]" style={{ color: NAVY }}>{name}</b>
              </div>
            ))}
          </div>

          <ul className="mt-4 grid gap-2 text-[15px] font-bold">
            {["Leads from customers in your area sent to your store", "Installation and service income on top of the margin", "INDcool brand and team support", "Apply free. Terms in writing before you pay anything"].map((t) => (
              <li key={t} className="flex gap-2"><span style={{ color: NAVY }}>✓</span>{t}</li>
            ))}
          </ul>

          <div className="mt-5 grid grid-cols-[minmax(0,1fr)_150px] items-center gap-3 rounded-2xl bg-[#eef2fb] p-3.5">
            <div>
              <h2 className="text-[22px] font-black leading-tight" style={{ color: NAVY }}>Apply in 2 minutes, from your phone</h2>
              <p className="mt-1 text-[13px] text-[#5a6fa5]">Scan the QR, or call toll free</p>
              <div className="mt-1 text-[26px] font-black tabular-nums" style={{ color: NAVY }}>1800 119 515</div>
            </div>
            {img ? <img src={img} alt="QR code to apply" className="h-[150px] w-[150px] rounded-lg bg-white" style={{ imageRendering: "pixelated" }} /> : <div className="grid h-[150px] w-[150px] place-items-center rounded-lg border-2 border-dashed text-xs text-slate-500">QR not drawn</div>}
          </div>

          <p className="mt-3.5 text-[11px] leading-relaxed text-[#5a6fa5]">Open to ex-servicemen, serving personnel of the Army, Navy and Air Force, police, BSF and other paramilitary forces, and their families. Applying is free and does not guarantee approval. Shortlisted candidates receive the territory, investment and commercial terms in writing, and no payment is taken before written approval.</p>
          <div className="mt-3 flex items-center justify-center gap-2 border-t border-[#c9d3ee] pt-2.5 text-[11px] font-bold whitespace-nowrap max-[480px]:text-[9px]" style={{ color: NAVY }}>
            <span>www.indcool.in</span><i className="h-3 w-px bg-[#c9d3ee]" /><span>Mobile 9212788681</span><i className="h-3 w-px bg-[#c9d3ee]" /><span>csdsalescentral@indcool.in</span>
          </div>
        </div>
        <div className="py-2.5 text-center text-[13px] font-bold text-white" style={{ background: "#1f3a7c" }}>Jai Hind</div>
      </div>
    </div>
  );
}
