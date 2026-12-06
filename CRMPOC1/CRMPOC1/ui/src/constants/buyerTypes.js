// The buyer types each market offers on an order. The values are what is stored (and checked on the server in
// api/app/services/csd_tier.py); keep both lists the same. The stored field is still called csd_tier.
export const BUYER_TYPES_BY_MARKET = {
  gem: [
    { value: "vendor", label: "GeM Vendor" },
    { value: "customer", label: "GeM Customer (government buyer)" },
    { value: "seller", label: "Seller / OEM on GeM" },
  ],
  csd: [
    { value: "retailer", label: "Retailer (depot / URC / canteen)" },
    { value: "end", label: "End customer (serving personnel / dependent)" },
  ],
  retail: [
    { value: "shop", label: "Retailer / shop" },
    { value: "consumer", label: "End consumer" },
    { value: "marketplace", label: "Online marketplace" },
  ],
  dealer: [
    { value: "dealer", label: "Dealer" },
    { value: "distributor", label: "Distributor" },
    { value: "subdealer", label: "Sub-dealer" },
  ],
  spare: [
    { value: "franchisee", label: "Service franchisee" },
    { value: "engineer", label: "Service engineer" },
    { value: "dealer", label: "Dealer" },
    { value: "end", label: "End customer" },
  ],
  tender: [
    { value: "govt", label: "Government department" },
    { value: "psu", label: "PSU / public body" },
    { value: "contractor", label: "Contractor" },
  ],
  corp: [
    { value: "corporate", label: "Corporate" },
    { value: "builder", label: "Builder / contractor" },
    { value: "consultant", label: "Consultant / architect" },
    { value: "institution", label: "Hospitality / institution" },
  ],
  export: [
    { value: "importer", label: "Importer / distributor" },
    { value: "end", label: "End customer" },
  ],
};

export function hasBuyerTypes(market) {
  return Boolean(BUYER_TYPES_BY_MARKET[market]);
}

export function buyerTypeLabel(market, value) {
  if (!value) return null;
  return (BUYER_TYPES_BY_MARKET[market] || []).find((t) => t.value === value)?.label || value;
}
