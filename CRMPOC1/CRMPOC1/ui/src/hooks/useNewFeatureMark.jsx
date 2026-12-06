import { useEffect, useState } from "react";

import { api } from "../api/client.js";

/** True while the red NEW mark should show for this feature (a person's first few logins, until 'Got it'). */
export function useNewFeatureMark(feature) {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let live = true;
    api.get("/api/auth/feature-marks").then((r) => live && setOn((r.data.show || []).includes(feature))).catch(() => {});
    return () => { live = false; };
  }, [feature]);
  function dismiss() {
    setOn(false);
    api.post(`/api/auth/feature-marks/${feature}/dismiss`).catch(() => {});
  }
  return [on, dismiss];
}

export function NewMark() {
  return <span className="ml-1.5 inline-block animate-pulse rounded-full bg-red-600 px-1.5 text-[10px] font-extrabold tracking-wider text-white">NEW</span>;
}
