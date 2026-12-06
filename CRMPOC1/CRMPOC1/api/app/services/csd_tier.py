"""The buyer-type rule shared by Orders, Sales leads and Marketing audiences: a buyer type belongs to a market, and
only one of that market's own values is accepted. Used as a backstop so a bad market/type combination can never be
written, no matter which write path it comes through. The stored field is still called csd_tier (20 characters).

Keep this the same as ui/src/constants/buyerTypes.js."""

CSD_TIERS_BY_MARKET = {
    "csd": {"retailer", "end"},
    "gem": {"vendor", "customer", "seller"},
    "retail": {"shop", "consumer", "marketplace"},
    "dealer": {"dealer", "distributor", "subdealer"},
    "spare": {"franchisee", "engineer", "dealer", "end"},
    "tender": {"govt", "psu", "contractor"},
    "corp": {"corporate", "builder", "consultant", "institution"},
    "export": {"importer", "end"},
}


def valid_csd_tier(market: str | None, csd_tier: str | None) -> bool:
    if csd_tier is None:
        return True
    return csd_tier in CSD_TIERS_BY_MARKET.get(market or "", set())
