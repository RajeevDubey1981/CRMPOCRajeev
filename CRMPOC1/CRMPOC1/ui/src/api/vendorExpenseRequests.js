import { api } from "./client.js";

export const vendorExpenseRequestsApi = {
  list: (params) => api.get("/api/vendor-expense-requests", { params }).then((r) => r.data),
  get: (id) => api.get(`/api/vendor-expense-requests/${id}`).then((r) => r.data),
  raise: (fields, file) => {
    const fd = new FormData();
    Object.entries(fields).forEach(([k, v]) => fd.append(k, v));
    fd.append("proof", file);
    return api.post("/api/vendor-expense-requests", fd, { headers: { "Content-Type": "multipart/form-data" } }).then((r) => r.data);
  },
  approve: (id, note) => api.post(`/api/vendor-expense-requests/${id}/approve`, { note: note || null }).then((r) => r.data),
  reject: (id, note) => api.post(`/api/vendor-expense-requests/${id}/reject`, { note }).then((r) => r.data),
};
