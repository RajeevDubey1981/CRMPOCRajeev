import json

from fastapi import FastAPI, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.release_build import RELEASE_BUILD
from app.services.input_security import sanitize_json
from app.routers import account_ledger, assistant, auth, bids, calls, field_photos, claims, complaints, couriers, courier_rate_profiles, dashboard, delhivery, email_send_logs, historical_installations, insurance, installation_callcenter, installations, item_master, lead_interest_public, manufacturers, market, orders, partner_agreements_public, partner_registrations, partner_registrations_public, pending_actions, projects, queries, roles, vendor_expense_requests, serials, services, shortage_claims, users
from app.routers import email_confirm_public, places, sarvam_api, web_orders, whatsapp_inbox
from app.marketing.router import router as marketing_router
from app.parts.router import router as parts_router
from app.sales.router import router as sales_router
from app.sales.router_ext import router as sales_ext_router
from app.sales.veteran import admin as veteran_admin_router, public as veteran_public_router
from app.routers import site_api, installation_returns
from app.routers import partner_integrations, partner_serials

from app.services.installation_return_guard import guard_installation_returns

app = FastAPI(
    dependencies=[Depends(guard_installation_returns)],
    title="Indcool CRM API",
    version="0.1.0",
    docs_url="/docs" if settings.api_docs_enabled else None,
    redoc_url="/redoc" if settings.api_docs_enabled else None,
    openapi_url="/openapi.json" if settings.api_docs_enabled else None,
)
settings.resolved_upload_dir.mkdir(parents=True, exist_ok=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def sanitize_json_request(request: Request, call_next):
    path = request.url.path
    is_oem_dealer_mapping = (
        request.method == "PUT"
        and path.startswith(f"{partner_integrations.router.prefix}/dealers/")
        and path.endswith("/oem-code")
    )
    if (
        path not in partner_serials.PARTNER_SERIAL_POST_PATHS
        and not is_oem_dealer_mapping
        and request.method in {"POST", "PUT", "PATCH"}
        and "application/json" in request.headers.get("content-type", "")
    ):
        body = await request.body()
        try:
            sanitized = json.dumps(sanitize_json(json.loads(body))).encode("utf-8")
        except (UnicodeDecodeError, json.JSONDecodeError):
            sanitized = body

        async def receive():
            return {"type": "http.request", "body": sanitized, "more_body": False}

        request._receive = receive
    return await call_next(request)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(roles.router)
app.include_router(dashboard.router)
app.include_router(complaints.router)
app.include_router(installations.router)
app.include_router(installation_returns.router)
app.include_router(installation_callcenter.router, prefix="/api/installations")
app.include_router(calls.router)
app.include_router(serials.router)
app.include_router(partner_serials.router)
app.include_router(partner_integrations.router)
app.include_router(historical_installations.router)
app.include_router(lead_interest_public.router)
app.include_router(projects.router)
app.include_router(item_master.router)
app.include_router(couriers.router)
app.include_router(assistant.router)
app.include_router(courier_rate_profiles.router)
app.include_router(manufacturers.router)
app.include_router(insurance.router)
app.include_router(orders.router)
app.include_router(claims.router)
app.include_router(shortage_claims.router)
app.include_router(market.router)
app.include_router(services.router)
app.include_router(pending_actions.router)
app.include_router(places.router)
app.include_router(partner_registrations.router)
app.include_router(partner_registrations_public.router)
app.include_router(partner_agreements_public.router)
app.include_router(email_send_logs.router)
app.include_router(bids.router)
app.include_router(field_photos.router)
app.include_router(account_ledger.router)
app.include_router(vendor_expense_requests.router)
app.include_router(delhivery.router)
app.include_router(queries.router)
app.include_router(sales_router)
app.include_router(veteran_admin_router)
app.include_router(veteran_public_router)
from app.sales.veteran import install_public_cors  # noqa: E402

install_public_cors(app)
app.include_router(sales_ext_router)
app.include_router(marketing_router)
app.include_router(parts_router)
app.include_router(sarvam_api.router)
app.include_router(email_confirm_public.router)
app.include_router(whatsapp_inbox.router)
app.include_router(web_orders.router)
app.include_router(site_api.router)
class PublicUploads(StaticFiles):
    """The uploads folder, except the files attached to conversations: those are only given to the people in them.
    Everything else needs a logged-in CRM session or, for a partner mid-onboarding, the access_token cookie
    scoped to their own registration -- see app/services/upload_access.py for why this exists."""

    async def get_response(self, path: str, scope):
        from fastapi import HTTPException

        from app.services.upload_access import is_authorized

        if path.replace("\\", "/").lstrip("/").startswith("queries/"):
            raise HTTPException(404)
        if not is_authorized(path, scope):
            raise HTTPException(403)
        response = await super().get_response(path, scope)
        # Every upload is already content-signature-checked and re-saved through Pillow before it's
        # stored, but this stops a browser from ever second-guessing the Content-Type we gave it.
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


app.mount("/uploads", PublicUploads(directory=str(settings.resolved_upload_dir)), name="uploads")


@app.on_event("startup")
def ensure_runtime_masters() -> None:
    from app.database import SessionLocal
    from app.seed import ensure_order_consignee_addresses_table
    from app.services.complaint_model_masters import ensure_complaint_model_masters

    ensure_order_consignee_addresses_table()
    with SessionLocal() as db:
        ensure_complaint_model_masters(db)

    from app.services.email_bounce import start_bounce_watcher

    start_bounce_watcher()

    from app.services.bid_service import start_bid_runner

    start_bid_runner()

    from app.sales.sync import start_sales_runner

    start_sales_runner()

    from app.services.queries_service import start_query_runner

    start_query_runner()

    from app.services.service_closure import start_document_window_runner

    start_document_window_runner()


@app.get("/health")
def health():
    return {"status": "ok", "build": RELEASE_BUILD}
