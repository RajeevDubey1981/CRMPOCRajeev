import { useEffect, useState } from "react";

import { api } from "../api/client.js";
import { formatApiError } from "../utils/apiError.js";

function Details({ value }) {
  if (value === null || value === undefined || value === "") return <span className="text-slate-400">-</span>;
  if (typeof value !== "object") return <span className="break-all">{String(value)}</span>;
  return (
    <dl className="space-y-1">
      {Object.entries(value).map(([key, item]) => (
        <div key={key} className="flex flex-wrap gap-2">
          <dt className="font-medium capitalize text-slate-500">{key.replaceAll("_", " ")}:</dt>
          <dd className="min-w-0 flex-1"><Details value={item} /></dd>
        </div>
      ))}
    </dl>
  );
}

function Lookup({ title, placeholder, button, path }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);

  async function submit(event) {
    event.preventDefault();
    setBusy(true); setError(""); setResult(null);
    try {
      const response = await api.get(`/api/delhivery/${path}/${encodeURIComponent(value.trim())}`);
      setResult(response.data.data);
    } catch (e) { setError(formatApiError(e, "Unable to reach Delhivery")); }
    finally { setBusy(false); }
  }

  return (
    <section className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
      <h2 className="text-sm font-semibold text-slate-800">{title}</h2>
      <form onSubmit={submit} className="mt-3 flex flex-wrap gap-2">
        <input value={value} onChange={(e) => setValue(e.target.value)} placeholder={placeholder} className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm" />
        <button type="submit" disabled={busy || !value.trim()} className="rounded-md bg-sky-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? "Checking…" : button}</button>
      </form>
      {error && <p role="alert" className="mt-3 text-sm text-rose-700">{error}</p>}
      {result !== null && <div className="mt-3 rounded-md bg-slate-50 p-3 text-sm text-slate-800"><Details value={result} /></div>}
    </section>
  );
}

export default function Delhivery() {
  const [info, setInfo] = useState(null);

  useEffect(() => {
    api.get("/api/delhivery/status").then((r) => setInfo(r.data)).catch(() => {});
  }, []);

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold text-slate-900">Delhivery (B2B)</h1>
      {info && !info.configured && <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">Not set up yet: the Delhivery username and password are not on the server.</p>}
      {info?.configured && info.environment === "test" && <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">Connected to Delhivery's TEST system. Real LR numbers will not be found.</p>}
      <Lookup title="Is a pincode serviceable?" placeholder="6-digit pincode" button="Check" path="pincode" />
      <Lookup title="Track a shipment" placeholder="LR number" button="Track" path="track" />
    </div>
  );
}
