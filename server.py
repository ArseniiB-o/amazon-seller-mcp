"""Amazon Seller MCP Server — manage Amazon seller account via Claude Code."""
import asyncio
import json
import os
import base64
import hashlib
import time
import io
import csv
from pathlib import Path
from typing import Any, Optional
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types

load_dotenv(Path(__file__).parent / ".env")

MARKETPLACE_IDS = {
    "DE": "A1PA6795UKMFR9",
    "UK": "A1F83G8C2ARO7P",
    "FR": "A13V1IB3VIYZZH",
    "IT": "APJ6JRA9NG5V4",
    "ES": "A1RKKUPIHCS9HS",
    "NL": "A1805IZSGTT6HS",
    "PL": "A1C3SOZRARQ6R3",
    "IE": "A28R8C7NBKEWEA",
    "SE": "A2NODRKZP88ZB9",
    "AE": "A2VIGQ35RCS4UG",
    "BE": "AMEN7PMS3EDWL",
}

CREDENTIALS = {
    "refresh_token": os.getenv("AMAZON_REFRESH_TOKEN"),
    "lwa_app_id": os.getenv("AMAZON_CLIENT_ID"),
    "lwa_client_secret": os.getenv("AMAZON_CLIENT_SECRET"),
}

_current_marketplace = os.getenv("AMAZON_MARKETPLACE", "DE")
_seller_id: Optional[str] = None


def _marketplace_id() -> str:
    return MARKETPLACE_IDS.get(_current_marketplace, MARKETPLACE_IDS["DE"])


def _get_marketplace_enum():
    from sp_api.base import Marketplaces
    return getattr(Marketplaces, _current_marketplace, Marketplaces.DE)


def _api(api_class):
    return api_class(credentials=CREDENTIALS, marketplace=_get_marketplace_enum())


def _get_seller_id() -> str:
    global _seller_id
    if _seller_id is None:
        from sp_api.api import Sellers
        res = _api(Sellers).get_marketplace_participation()
        for p in res.payload:
            mp = p.get("marketplace", {})
            if mp.get("id") == _marketplace_id():
                _seller_id = p.get("participation", {}).get("sellerId", "")
                break
        if not _seller_id:
            for p in res.payload:
                part = p.get("participation", {})
                if part.get("isParticipating"):
                    _seller_id = part.get("sellerId", "")
                    break
    return _seller_id or ""


def _ok(data: Any) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=json.dumps(
        {"success": True, "data": data, "error": None},
        ensure_ascii=False, indent=2
    ))]


def _err(msg: str) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=json.dumps(
        {"success": False, "data": None, "error": msg},
        ensure_ascii=False, indent=2
    ))]


def _error_hint(e: Exception) -> str:
    msg = f"{type(e).__name__}: {e}"
    s = str(e)
    if "Unauthorized" in s or "401" in s:
        msg += " | Hint: check refresh_token and credentials in .env"
    elif "Forbidden" in s or "403" in s:
        msg += " | Hint: check API role permissions in Seller Central"
    elif "NotFound" in s or "404" in s:
        msg += " | Hint: check SKU/ASIN/OrderId"
    elif "TooManyRequests" in s or "429" in s:
        msg += " | Hint: rate limited, wait a moment and retry"
    elif "InvalidInput" in s or "400" in s:
        msg += " | Hint: check input parameters format"
    return msg


def _wait_for_report(reports, report_id: str, max_wait: int = 60) -> Optional[str]:
    for _ in range(max_wait // 3):
        time.sleep(3)
        status = reports.get_report(report_id)
        state = status.payload.get("processingStatus")
        if state == "DONE":
            doc_id = status.payload.get("reportDocumentId")
            doc = reports.get_report_document(doc_id, download=True)
            return doc.payload.get("document", "")
        if state in ("CANCELLED", "FATAL"):
            return None
    return None


def _parse_tsv(content: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(content.replace("﻿", "")), delimiter="\t")
    return [dict(row) for row in reader]


def _get_product_type(sku: str) -> str:
    from sp_api.api import ListingsItems
    sid = _get_seller_id()
    existing = _api(ListingsItems).get_listings_item(
        sellerId=sid, sku=sku, marketplaceIds=[_marketplace_id()],
        includedData=["summaries"],
    )
    return existing.payload.get("summaries", [{}])[0].get("productType", "PRODUCT")


app = Server("amazon-seller")


TOOLS = [
    types.Tool(
        name="amazon_list_marketplaces",
        description="Show all active marketplaces for this seller account",
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="amazon_switch_marketplace",
        description="Switch active marketplace (DE, UK, FR, IT, ES, NL, PL, IE, SE, AE, BE)",
        inputSchema={
            "type": "object",
            "properties": {
                "marketplace": {
                    "type": "string",
                    "enum": list(MARKETPLACE_IDS.keys()),
                    "description": "Country code",
                }
            },
            "required": ["marketplace"],
        },
    ),
    types.Tool(
        name="amazon_get_all_listings",
        description="Get ALL product listings with full details (name, SKU, ASIN, price, quantity, status). Uses Reports API.",
        inputSchema={
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["Active", "Inactive", "Incomplete", "All"],
                    "default": "All",
                }
            },
        },
    ),
    types.Tool(
        name="amazon_get_listing",
        description="Get detailed info for a specific product by SKU",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "Product SKU"},
            },
            "required": ["sku"],
        },
    ),
    types.Tool(
        name="amazon_search_catalog",
        description="Search Amazon catalog by keywords or identifiers",
        inputSchema={
            "type": "object",
            "properties": {
                "keywords": {"type": "string", "description": "Search keywords"},
                "asin": {"type": "string", "description": "Specific ASIN to look up"},
            },
        },
    ),
    types.Tool(
        name="amazon_update_price",
        description="Update product price by SKU",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "price": {"type": "number", "description": "New price"},
                "currency": {"type": "string", "default": "EUR"},
            },
            "required": ["sku", "price"],
        },
    ),
    types.Tool(
        name="amazon_update_quantity",
        description="Update product inventory quantity by SKU",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "quantity": {"type": "integer", "description": "New quantity"},
            },
            "required": ["sku", "quantity"],
        },
    ),
    types.Tool(
        name="amazon_update_listing",
        description="Update listing attributes (title, description, bullet points, etc.)",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "attribute": {
                    "type": "string",
                    "description": "Attribute name: item_name, bullet_point, product_description, generic_keyword, etc.",
                },
                "value": {"type": "string", "description": "New value"},
                "language": {"type": "string", "default": "de_DE", "description": "Language tag"},
            },
            "required": ["sku", "attribute", "value"],
        },
    ),
    types.Tool(
        name="amazon_create_listing",
        description="Create a new product listing",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "Your SKU for this product"},
                "product_type": {"type": "string", "description": "Amazon product type (e.g. HOME_BED_AND_BATH, CANDLE)"},
                "title": {"type": "string", "description": "Product title"},
                "description": {"type": "string", "description": "Product description"},
                "price": {"type": "number"},
                "currency": {"type": "string", "default": "EUR"},
                "quantity": {"type": "integer", "default": 1},
                "condition": {"type": "string", "default": "new_new"},
            },
            "required": ["sku", "product_type", "title", "price"],
        },
    ),
    types.Tool(
        name="amazon_delete_listing",
        description="Delete/deactivate a listing by SKU",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
            },
            "required": ["sku"],
        },
    ),
    types.Tool(
        name="amazon_list_orders",
        description="Get orders for the last N days",
        inputSchema={
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 30, "description": "Last N days"},
                "status": {
                    "type": "string",
                    "enum": ["Pending", "Unshipped", "Shipped", "Canceled", "All"],
                    "default": "All",
                },
                "include_items": {"type": "boolean", "default": False, "description": "Include order line items (slower)"},
            },
        },
    ),
    types.Tool(
        name="amazon_get_order",
        description="Get full details for a specific order including all items",
        inputSchema={
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Amazon Order ID"},
            },
            "required": ["order_id"],
        },
    ),
    types.Tool(
        name="amazon_get_inventory",
        description="Check inventory levels (FBA and merchant-fulfilled)",
        inputSchema={
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "Specific SKU (optional)"},
            },
        },
    ),
    types.Tool(
        name="amazon_get_competitive_pricing",
        description="Get competitive pricing data for ASINs",
        inputSchema={
            "type": "object",
            "properties": {
                "asins": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of ASINs (max 20)",
                },
            },
            "required": ["asins"],
        },
    ),
    types.Tool(
        name="amazon_get_fees_estimate",
        description="Get estimated fees for selling a product at a given price",
        inputSchema={
            "type": "object",
            "properties": {
                "asin": {"type": "string"},
                "price": {"type": "number", "description": "Listing price"},
                "currency": {"type": "string", "default": "EUR"},
                "is_fba": {"type": "boolean", "default": False},
            },
            "required": ["asin", "price"],
        },
    ),
    types.Tool(
        name="amazon_get_sales_report",
        description="Get sales summary report for the last N days",
        inputSchema={
            "type": "object",
            "properties": {
                "days": {"type": "integer", "default": 30},
            },
        },
    ),
    types.Tool(
        name="amazon_upload_document",
        description="Upload a PDF/image document for a product (e.g. GPSR safety document)",
        inputSchema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Full path to the file"},
                "asin": {"type": "string"},
            },
            "required": ["file_path", "asin"],
        },
    ),
]


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return TOOLS


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    try:
        return _handle_tool(name, arguments)
    except Exception as e:
        return _err(_error_hint(e))


def _handle_tool(name: str, args: dict[str, Any]) -> list[types.TextContent]:
    global _current_marketplace, _seller_id

    if name == "amazon_list_marketplaces":
        from sp_api.api import Sellers
        res = _api(Sellers).get_marketplace_participation()
        result = []
        for p in res.payload:
            mp = p.get("marketplace", {})
            part = p.get("participation", {})
            result.append({
                "country": mp.get("countryCode"),
                "name": mp.get("name"),
                "id": mp.get("id"),
                "active": part.get("isParticipating"),
                "current": mp.get("countryCode") == _current_marketplace,
            })
        return _ok(result)

    if name == "amazon_switch_marketplace":
        code = args["marketplace"].upper()
        if code not in MARKETPLACE_IDS:
            return _err(f"Unknown marketplace: {code}. Available: {list(MARKETPLACE_IDS.keys())}")
        _current_marketplace = code
        _seller_id = None
        return _ok({"marketplace": code, "marketplace_id": MARKETPLACE_IDS[code]})

    if name == "amazon_get_all_listings":
        from sp_api.api import Reports
        reports = _api(Reports)
        res = reports.create_report(
            reportType="GET_MERCHANT_LISTINGS_ALL_DATA",
            marketplaceIds=[_marketplace_id()],
        )
        content = _wait_for_report(reports, res.payload["reportId"])
        if content is None:
            return _err("Report generation failed or timed out")
        rows = _parse_tsv(content)
        status_filter = args.get("status", "All")
        if status_filter != "All":
            rows = [r for r in rows if r.get("status") == status_filter]
        listings = []
        for r in rows:
            listings.append({
                "sku": r.get("seller-sku"),
                "asin": r.get("asin1"),
                "title": r.get("item-name"),
                "price": r.get("price"),
                "quantity": r.get("quantity"),
                "status": r.get("status"),
                "fulfillment": r.get("fulfillment-channel"),
                "image_url": r.get("image-url"),
                "open_date": r.get("open-date"),
                "condition": r.get("item-condition"),
            })
        return _ok({"total": len(listings), "marketplace": _current_marketplace, "listings": listings})

    if name == "amazon_get_listing":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        res = _api(ListingsItems).get_listings_item(
            sellerId=sid,
            sku=args["sku"],
            marketplaceIds=[_marketplace_id()],
            includedData=["summaries", "attributes", "issues", "offers", "fulfillmentAvailability"],
        )
        return _ok(res.payload)

    if name == "amazon_search_catalog":
        from sp_api.api import CatalogItems
        api = _api(CatalogItems)
        if args.get("asin"):
            res = api.get_catalog_item(
                asin=args["asin"],
                marketplaceIds=[_marketplace_id()],
                includedData=["summaries", "images", "productTypes"],
            )
            return _ok(res.payload)
        keywords = args.get("keywords", "")
        if not keywords:
            return _err("Provide keywords or asin")
        res = api.search_catalog_items(
            keywords=keywords,
            marketplaceIds=[_marketplace_id()],
            includedData=["summaries", "images"],
            pageSize=10,
        )
        items = res.payload.get("items", [])
        return _ok({"total": len(items), "items": items})

    if name == "amazon_update_price":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        sku = args["sku"]
        product_type = _get_product_type(sku)
        price = args["price"]
        currency = args.get("currency", "EUR")
        patch = {
            "productType": product_type,
            "patches": [{
                "op": "replace",
                "path": "/attributes/purchasable_offer",
                "value": [{
                    "marketplace_id": _marketplace_id(),
                    "currency": currency,
                    "our_price": [{"schedule": [{"value_with_tax": price}]}],
                }],
            }],
        }
        res = _api(ListingsItems).patch_listings_item(
            sellerId=sid, sku=sku, marketplaceIds=[_marketplace_id()], body=patch,
        )
        return _ok({"sku": sku, "new_price": price, "currency": currency, "status": res.payload.get("status")})

    if name == "amazon_update_quantity":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        sku = args["sku"]
        product_type = _get_product_type(sku)
        patch = {
            "productType": product_type,
            "patches": [{
                "op": "replace",
                "path": "/attributes/fulfillment_availability",
                "value": [{"fulfillment_channel_code": "DEFAULT", "quantity": args["quantity"]}],
            }],
        }
        res = _api(ListingsItems).patch_listings_item(
            sellerId=sid, sku=sku, marketplaceIds=[_marketplace_id()], body=patch,
        )
        return _ok({"sku": sku, "new_quantity": args["quantity"], "status": res.payload.get("status")})

    if name == "amazon_update_listing":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        sku = args["sku"]
        product_type = _get_product_type(sku)
        attr = args["attribute"]
        value = args["value"]
        lang = args.get("language", "de_DE")
        patch = {
            "productType": product_type,
            "patches": [{
                "op": "replace",
                "path": f"/attributes/{attr}",
                "value": [{"value": value, "marketplace_id": _marketplace_id(), "language_tag": lang}],
            }],
        }
        res = _api(ListingsItems).patch_listings_item(
            sellerId=sid, sku=sku, marketplaceIds=[_marketplace_id()], body=patch,
        )
        return _ok({"sku": sku, "attribute": attr, "status": res.payload.get("status")})

    if name == "amazon_create_listing":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        sku = args["sku"]
        price = args["price"]
        currency = args.get("currency", "EUR")
        body = {
            "productType": args["product_type"],
            "requirements": "LISTING",
            "attributes": {
                "item_name": [{"value": args["title"], "marketplace_id": _marketplace_id(), "language_tag": "de_DE"}],
                "purchasable_offer": [{
                    "marketplace_id": _marketplace_id(),
                    "currency": currency,
                    "our_price": [{"schedule": [{"value_with_tax": price}]}],
                }],
                "fulfillment_availability": [{"fulfillment_channel_code": "DEFAULT", "quantity": args.get("quantity", 1)}],
                "condition_type": [{"value": args.get("condition", "new_new")}],
            },
        }
        if args.get("description"):
            body["attributes"]["product_description"] = [
                {"value": args["description"], "marketplace_id": _marketplace_id(), "language_tag": "de_DE"}
            ]
        res = _api(ListingsItems).put_listings_item(
            sellerId=sid, sku=sku, marketplaceIds=[_marketplace_id()], body=body,
        )
        return _ok({"sku": sku, "status": res.payload.get("status"), "issues": res.payload.get("issues", [])})

    if name == "amazon_delete_listing":
        from sp_api.api import ListingsItems
        sid = _get_seller_id()
        res = _api(ListingsItems).delete_listings_item(
            sellerId=sid, sku=args["sku"], marketplaceIds=[_marketplace_id()],
        )
        return _ok({"sku": args["sku"], "status": res.payload.get("status")})

    if name == "amazon_list_orders":
        from sp_api.api import Orders
        api = _api(Orders)
        days = args.get("days", 30)
        created_after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        kwargs: dict[str, Any] = {"MarketplaceIds": [_marketplace_id()], "CreatedAfter": created_after}
        status = args.get("status", "All")
        if status != "All":
            kwargs["OrderStatuses"] = [status]
        res = api.get_orders(**kwargs)
        orders = res.payload.get("Orders", [])
        include_items = args.get("include_items", False)
        result = []
        for o in orders:
            entry = {
                "order_id": o.get("AmazonOrderId"),
                "status": o.get("OrderStatus"),
                "date": o.get("PurchaseDate"),
                "total": o.get("OrderTotal", {}).get("Amount"),
                "currency": o.get("OrderTotal", {}).get("CurrencyCode"),
                "items_count": (o.get("NumberOfItemsShipped", 0) + o.get("NumberOfItemsUnshipped", 0)),
                "fulfillment": o.get("FulfillmentChannel"),
                "ship_city": o.get("ShippingAddress", {}).get("City"),
            }
            if include_items:
                items_res = api.get_order_items(o["AmazonOrderId"])
                entry["items"] = items_res.payload.get("OrderItems", [])
            result.append(entry)
        return _ok({"total": len(result), "days": days, "marketplace": _current_marketplace, "orders": result})

    if name == "amazon_get_order":
        from sp_api.api import Orders
        api = _api(Orders)
        order_id = args["order_id"]
        order = api.get_order(order_id).payload
        items = api.get_order_items(order_id).payload.get("OrderItems", [])
        order["OrderItems"] = items
        return _ok(order)

    if name == "amazon_get_inventory":
        from sp_api.api import Inventories
        api = _api(Inventories)
        kwargs: dict[str, Any] = {"details": True, "marketplaceIds": [_marketplace_id()]}
        if args.get("sku"):
            kwargs["sellerSkus"] = [args["sku"]]
        res = api.get_inventory_summaries(**kwargs)
        return _ok(res.payload.get("inventorySummaries", []))

    if name == "amazon_get_competitive_pricing":
        from sp_api.api import Products
        api = _api(Products)
        asins = args["asins"][:20]
        res = api.get_competitive_pricing_for_asins(asins)
        return _ok(res.payload)

    if name == "amazon_get_fees_estimate":
        from sp_api.api import Products
        api = _api(Products)
        asin = args["asin"]
        price = args["price"]
        currency = args.get("currency", "EUR")
        is_fba = args.get("is_fba", False)
        estimate_request = {
            "FeesEstimateRequest": {
                "MarketplaceId": _marketplace_id(),
                "IsAmazonFulfilled": is_fba,
                "PriceToEstimateFees": {
                    "ListingPrice": {"CurrencyCode": currency, "Amount": price},
                },
                "Identifier": f"estimate-{asin}",
            }
        }
        res = api.get_my_fees_estimate_for_asin(asin, estimate_request)
        return _ok(res.payload)

    if name == "amazon_get_sales_report":
        from sp_api.api import Reports
        reports = _api(Reports)
        days = args.get("days", 30)
        start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        res = reports.create_report(
            reportType="GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL",
            marketplaceIds=[_marketplace_id()],
            dataStartTime=start,
            dataEndTime=end,
        )
        content = _wait_for_report(reports, res.payload["reportId"], max_wait=90)
        if content is None:
            return _err("Sales report generation failed or timed out")
        rows = _parse_tsv(content)
        total_revenue = 0.0
        total_orders = len(rows)
        for r in rows:
            try:
                total_revenue += float(r.get("item-price", "0") or "0")
            except ValueError:
                pass
        return _ok({
            "days": days,
            "total_orders": total_orders,
            "total_revenue": round(total_revenue, 2),
            "marketplace": _current_marketplace,
            "orders": rows[:50],
        })

    if name == "amazon_upload_document":
        file_path = args["file_path"]
        asin = args["asin"]
        if not Path(file_path).exists():
            return _err(f"File not found: {file_path}")
        with open(file_path, "rb") as f:
            file_bytes = f.read()
        content_md5 = base64.b64encode(hashlib.md5(file_bytes).digest()).decode()
        from sp_api.api import Uploads
        api = _api(Uploads)
        upload_res = api.create_upload_destination_for_resource(
            marketplaceIds=[_marketplace_id()],
            contentMD5=content_md5,
            resource="/aplus/2020-11-01/contentDocuments",
            contentType="application/pdf",
        )
        return _ok({
            "upload_destination": upload_res.payload.get("uploadDestinationId"),
            "asin": asin,
            "file": Path(file_path).name,
            "size_bytes": len(file_bytes),
            "note": "For GPSR documents, also submit via Seller Central > Compliance section",
        })

    return _err(f"Unknown tool: {name}")


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
