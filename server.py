"""Amazon Seller MCP Server — управление Amazon через Claude."""
import asyncio
import json
import os
import base64
import hashlib
import time
import tempfile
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
}

MARKETPLACE = os.getenv("AMAZON_MARKETPLACE", "DE")
MARKETPLACE_ID = MARKETPLACE_IDS.get(MARKETPLACE, MARKETPLACE_IDS["DE"])

CREDENTIALS = {
    "refresh_token": os.getenv("AMAZON_REFRESH_TOKEN"),
    "lwa_app_id": os.getenv("AMAZON_CLIENT_ID"),
    "lwa_client_secret": os.getenv("AMAZON_CLIENT_SECRET"),
}

# --- Cache & State ---
_seller_id: Optional[str] = None


def make_response(success: bool, data: Any = None, error: Optional[str] = None) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=json.dumps({
        "success": success,
        "data": data,
        "error": error
    }, ensure_ascii=False, indent=2))]

def safe_api_call(api_func, *args, **kwargs):
    """Выполняет sync-вызов SP-API и возвращает (result, error_string)."""
    try:
        result = api_func(*args, **kwargs)
        return result, None
    except Exception as e:
        err_msg = str(e)
        hints = []
        if "Unauthorized" in err_msg or "401" in err_msg:
            hints.append("Проверьте refresh token и credentials в .env")
        elif "Forbidden" in err_msg or "403" in err_msg:
            hints.append("Проверьте права доступа к API в Seller Central")
        elif "NotFound" in err_msg or "404" in err_msg:
            hints.append("Проверьте правильность SKU/ASIN/Order ID")
        elif "TooManyRequests" in err_msg or "429" in err_msg:
            hints.append("Превышен лимит запросов (throttling). Подождите и повторите.")
        elif "InvalidInput" in err_msg or "400" in err_msg:
            hints.append("Проверьте корректность входных данных (формат, обязательные поля)")
        else:
            hints.append("Проверьте подключение и корректность параметров")
        return None, f"{type(e).__name__}: {err_msg}. {'; '.join(hints)}"

def get_marketplace_id(mkt_code: Optional[str] = None) -> str:
    code = mkt_code or MARKETPLACE
    return MARKETPLACE_IDS.get(code, MARKETPLACE_IDS["DE"])

def get_marketplace_enum(mkt_code: Optional[str] = None):
    from sp_api.base import Marketplaces
    code = mkt_code or MARKETPLACE
    return getattr(Marketplaces, code, Marketplaces.DE)

def set_marketplace(mkt_code: str) -> bool:
    global MARKETPLACE, MARKETPLACE_ID
    if mkt_code not in MARKETPLACE_IDS:
        return False
    MARKETPLACE = mkt_code
    MARKETPLACE_ID = MARKETPLACE_IDS[mkt_code]
    return True

def refresh_seller_id() -> Optional[str]:
    global _seller_id
    try:
        from sp_api.api import Sellers
        api = Sellers(credentials=CREDENTIALS, marketplace=get_marketplace_enum())
        res, err = safe_api_call(api.get_account)
        if err:
            res2, err2 = safe_api_call(api.get_marketplace_participation)
            if err2:
                return None
            payload = res2.payload
            if isinstance(payload, dict) and payload:
                first = list(payload.values())[0]
                _seller_id = first.get("sellerId") or first.get("merchantId")
            return _seller_id
        _seller_id = res.payload.get("sellerId") or res.payload.get("merchantId") or res.payload.get("id")
        return _seller_id
    except Exception:
        return None

def get_product_type_for_sku(sku: str, mkt_code: Optional[str] = None) -> str:
    if not _seller_id:
        return "PRODUCT"
    api = get_listings_api(mkt_code)
    res, err = safe_api_call(
        api.get_listings_item,
        sellerId=_seller_id,
        sku=sku,
        marketplaceIds=[get_marketplace_id(mkt_code)],
        includedData=["productTypes", "summaries"]
    )
    if err:
        return "PRODUCT"
    payload = res.payload
    if isinstance(payload, dict):
        pts = payload.get("productTypes")
        if pts and isinstance(pts, list) and pts[0].get("productType"):
            return pts[0]["productType"]
        summaries = payload.get("summaries")
        if summaries and isinstance(summaries, list):
            return summaries[0].get("productType", "PRODUCT")
    return "PRODUCT"

def poll_report(report_id: str, timeout: int = 120):
    from sp_api.api import Reports
    api = Reports(credentials=CREDENTIALS, marketplace=get_marketplace_enum())
    start = time.time()
    while time.time() - start < timeout:
        res, err = safe_api_call(api.get_report, report_id)
        if err:
            return None, err
        status = res.payload.get("processingStatus")
        if status == "DONE":
            return res.payload, None
        if status in ("CANCELLED", "FATAL"):
            return None, f"Отчёт отменён/упал со статусом: {status}"
        time.sleep(10)
    return None, "Таймаут ожидания отчёта"


def get_listings_api(mkt_code: Optional[str] = None):
    from sp_api.api import ListingsItems
    return ListingsItems(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_catalog_api(mkt_code: Optional[str] = None):
    from sp_api.api import CatalogItems
    return CatalogItems(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_pricing_api(mkt_code: Optional[str] = None):
    from sp_api.api import ProductPricing
    return ProductPricing(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_orders_api(mkt_code: Optional[str] = None):
    from sp_api.api import Orders
    return Orders(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_feeds_api(mkt_code: Optional[str] = None):
    from sp_api.api import Feeds
    return Feeds(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_uploads_api(mkt_code: Optional[str] = None):
    from sp_api.api import Uploads
    return Uploads(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_sellers_api(mkt_code: Optional[str] = None):
    from sp_api.api import Sellers
    return Sellers(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_reports_api(mkt_code: Optional[str] = None):
    from sp_api.api import Reports
    return Reports(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_fba_inventory_api(mkt_code: Optional[str] = None):
    from sp_api.api import FbaInventory
    return FbaInventory(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

def get_product_fees_api(mkt_code: Optional[str] = None):
    from sp_api.api import ProductFees
    return ProductFees(credentials=CREDENTIALS, marketplace=get_marketplace_enum(mkt_code))

app = Server("amazon-seller")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="amazon_list_listings",
            description="Получить список активных товаров продавца",
            inputSchema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["BUYABLE", "DISCOVERABLE"], "default": "BUYABLE"}
                }
            }
        ),
        types.Tool(
            name="amazon_get_listing",
            description="Получить детали товара по SKU",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "description": "SKU товара"}
                },
                "required": ["sku"]
            }
        ),
        types.Tool(
            name="amazon_update_price",
            description="Изменить цену товара по SKU",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "price": {"type": "number", "description": "Новая цена"},
                    "currency": {"type": "string", "default": "EUR"}
                },
                "required": ["sku", "price"]
            }
        ),
        types.Tool(
            name="amazon_update_listing_attribute",
            description="Обновить атрибут товара (название, описание, bullet points и др.)",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "attribute_name": {"type": "string", "description": "Имя атрибута: item_name, bullet_point, product_description, purchasable_offer"},
                    "value": {"type": "string", "description": "Новое значение"}
                },
                "required": ["sku", "attribute_name", "value"]
            }
        ),
        types.Tool(
            name="amazon_list_orders",
            description="Получить последние заказы",
            inputSchema={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "default": 30},
                    "status": {"type": "string", "enum": ["Pending", "Unshipped", "Shipped", "Canceled", "ALL"], "default": "ALL"}
                }
            }
        ),
        types.Tool(
            name="amazon_upload_gpsr_document",
            description="Загрузить PDF документ безопасности (GPSR) для товара",
            inputSchema={
                "type": "object",
                "properties": {
                    "pdf_path": {"type": "string"},
                    "asin": {"type": "string"}
                },
                "required": ["pdf_path", "asin"]
            }
        ),
        types.Tool(
            name="amazon_get_inventory",
            description="Проверить уровень запасов",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "description": "Конкретный SKU (опционально)"}
                }
            }
        ),
        types.Tool(
            name="amazon_search_catalog",
            description="Поиск по каталогу Amazon по ключевому слову или ASIN",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Ключевое слово или ASIN"},
                    "query_type": {"type": "string", "enum": ["KEYWORD", "ASIN"], "default": "KEYWORD"}
                },
                "required": ["query"]
            }
        ),
        types.Tool(
            name="amazon_get_competitive_pricing",
            description="Получить конкурентные цены для ASIN",
            inputSchema={
                "type": "object",
                "properties": {
                    "asin": {"type": "string"}
                },
                "required": ["asin"]
            }
        ),
        types.Tool(
            name="amazon_get_my_fees",
            description="Оценить комиссии Amazon для ASIN",
            inputSchema={
                "type": "object",
                "properties": {
                    "asin": {"type": "string"},
                    "price": {"type": "number"},
                    "currency": {"type": "string", "default": "EUR"},
                    "is_fba": {"type": "boolean", "default": True}
                },
                "required": ["asin", "price"]
            }
        ),
        types.Tool(
            name="amazon_get_account_health",
            description="Информация об аккаунте и маркетплейсах",
            inputSchema={"type": "object", "properties": {}}
        ),
        types.Tool(
            name="amazon_create_listing",
            description="Создать новый листинг",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "product_type": {"type": "string", "description": "Например HOME_BED_AND_BATH"},
                    "attributes": {"type": "object", "description": "JSON атрибутов товара"}
                },
                "required": ["sku", "product_type", "attributes"]
            }
        ),
        types.Tool(
            name="amazon_delete_listing",
            description="Удалить/деактивировать листинг по SKU",
            inputSchema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string"}
                },
                "required": ["sku"]
            }
        ),
        types.Tool(
            name="amazon_get_all_listings",
            description="Получить ВСЕ листинги через отчёт Reports API",
            inputSchema={"type": "object", "properties": {}}
        ),
        types.Tool(
            name="amazon_get_sales_report",
            description="Сводка продаж за последние N дней через Reports API",
            inputSchema={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "default": 30}
                }
            }
        ),
        types.Tool(
            name="amazon_get_all_orders",
            description="Расширенные заказы с позициями (items)",
            inputSchema={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "default": 30},
                    "status": {"type": "string", "enum": ["Pending", "Unshipped", "Shipped", "Canceled", "ALL"], "default": "ALL"}
                }
            }
        ),
        types.Tool(
            name="amazon_switch_marketplace",
            description="Переключить активный маркетплейс",
            inputSchema={
                "type": "object",
                "properties": {
                    "marketplace": {"type": "string", "enum": list(MARKETPLACE_IDS.keys())}
                },
                "required": ["marketplace"]
            }
        ),
        types.Tool(
            name="amazon_list_marketplaces",
            description="Список доступных маркетплейсов",
            inputSchema={"type": "object", "properties": {}}
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    global _seller_id

    if not _seller_id:
        refresh_seller_id()
    if not _seller_id and name not in ("amazon_switch_marketplace", "amazon_list_marketplaces", "amazon_get_account_health"):
        return make_response(False, error="Не удалось определить seller_id. Проверьте credentials.")

    try:
        if name == "amazon_list_listings":
            api = get_listings_api()
            status = arguments.get("status", "BUYABLE")
            res, err = safe_api_call(
                api.get_listings_items,
                sellerId=_seller_id,
                marketplaceIds=[MARKETPLACE_ID],
                status=[status],
                pageSize=50
            )
            if err:
                return make_response(False, error=err)
            items = res.payload.get("items", [])
            data = []
            for item in items:
                data.append({
                    "sku": item.get("sku"),
                    "asin": item.get("asin"),
                    "status": item.get("status"),
                    "name": item.get("summaries", [{}])[0].get("itemName", "N/A") if item.get("summaries") else "N/A"
                })
            return make_response(True, data=data)

        elif name == "amazon_get_listing":
            api = get_listings_api()
            res, err = safe_api_call(
                api.get_listings_item,
                sellerId=_seller_id,
                sku=arguments["sku"],
                marketplaceIds=[MARKETPLACE_ID],
                includedData=["summaries", "attributes", "issues", "offers", "fulfillmentAvailability"]
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data=res.payload)

        elif name == "amazon_update_price":
            sku = arguments["sku"]
            price = arguments["price"]
            currency = arguments.get("currency", "EUR")
            product_type = get_product_type_for_sku(sku)
            patch = {
                "productType": product_type,
                "patches": [
                    {
                        "op": "replace",
                        "path": "/attributes/purchasable_offer",
                        "value": [{
                            "marketplace_id": MARKETPLACE_ID,
                            "currency": currency,
                            "our_price": [{"schedule": [{"value_with_tax": price}]}]
                        }]
                    }
                ]
            }
            api = get_listings_api()
            res, err = safe_api_call(
                api.patch_listings_item,
                sellerId=_seller_id,
                sku=sku,
                marketplaceIds=[MARKETPLACE_ID],
                body=patch
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data={"status": res.payload.get("status"), "price": price, "currency": currency})

        elif name == "amazon_update_listing_attribute":
            sku = arguments["sku"]
            attr = arguments["attribute_name"]
            value = arguments["value"]
            product_type = get_product_type_for_sku(sku)
            patch = {
                "productType": product_type,
                "patches": [
                    {
                        "op": "replace",
                        "path": f"/attributes/{attr}",
                        "value": [{"value": value, "marketplace_id": MARKETPLACE_ID, "language_tag": "de_DE"}]
                    }
                ]
            }
            api = get_listings_api()
            res, err = safe_api_call(
                api.patch_listings_item,
                sellerId=_seller_id,
                sku=sku,
                marketplaceIds=[MARKETPLACE_ID],
                body=patch
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data={"status": res.payload.get("status"), "attribute": attr})

        elif name == "amazon_list_orders":
            api = get_orders_api()
            days = arguments.get("days", 30)
            status = arguments.get("status", "ALL")
            created_after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            kwargs = {
                "MarketplaceIds": [MARKETPLACE_ID],
                "CreatedAfter": created_after,
            }
            if status != "ALL":
                kwargs["OrderStatuses"] = [status]
            res, err = safe_api_call(api.get_orders, **kwargs)
            if err:
                return make_response(False, error=err)
            orders = res.payload.get("Orders", [])
            data = []
            for o in orders:
                data.append({
                    "id": o.get("AmazonOrderId"),
                    "status": o.get("OrderStatus"),
                    "date": o.get("PurchaseDate"),
                    "total": o.get("OrderTotal", {}).get("Amount", "N/A"),
                    "currency": o.get("OrderTotal", {}).get("CurrencyCode", ""),
                    "items": o.get("NumberOfItemsShipped", 0) + o.get("NumberOfItemsUnshipped", 0)
                })
            return make_response(True, data=data)

        elif name == "amazon_upload_gpsr_document":
            pdf_path = arguments["pdf_path"]
            asin = arguments["asin"]
            if not Path(pdf_path).exists():
                return make_response(False, error=f"Файл не найден: {pdf_path}")
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()
            api = get_uploads_api()
            content_md5 = base64.b64encode(hashlib.md5(pdf_bytes).digest()).decode()
            res, err = safe_api_call(
                api.create_upload_destination_for_resource,
                marketplaceIds=[MARKETPLACE_ID],
                contentMD5=content_md5,
                resource="/aplus/2020-11-01/contentDocuments",
                contentType="application/pdf"
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data={
                "upload_destination_id": res.payload.get("uploadDestinationId"),
                "asin": asin,
                "filename": Path(pdf_path).name,
                "size": len(pdf_bytes),
                "note": "Для GPSR документов используйте Seller Central → Compliance напрямую — API GPSR в beta."
            })

        elif name == "amazon_get_inventory":
            api = get_fba_inventory_api()
            kwargs = {"details": True, "marketplaceId": MARKETPLACE_ID}
            sku = arguments.get("sku")
            if sku:
                kwargs["sellerSkus"] = [sku]
            res, err = safe_api_call(api.get_inventory_summaries, **kwargs)
            if err:
                return make_response(False, error=err)
            return make_response(True, data=res.payload.get("inventorySummaries", []))

        elif name == "amazon_search_catalog":
            query = arguments["query"]
            query_type = arguments.get("query_type", "KEYWORD")
            api = get_catalog_api()
            if query_type == "ASIN":
                res, err = safe_api_call(
                    api.get_catalog_item,
                    asin=query,
                    marketplaceIds=[MARKETPLACE_ID],
                    includedData=["summaries", "images", "attributes", "salesRanks"]
                )
                if err:
                    return make_response(False, error=err)
                return make_response(True, data=[res.payload])
            else:
                res, err = safe_api_call(
                    api.search_catalog_items,
                    marketplaceIds=[MARKETPLACE_ID],
                    keywords=[query],
                    includedData=["summaries", "images", "attributes", "salesRanks"]
                )
                if err:
                    return make_response(False, error=err)
                return make_response(True, data=res.payload.get("items", []))

        elif name == "amazon_get_competitive_pricing":
            asin = arguments["asin"]
            api = get_pricing_api()
            res, err = safe_api_call(api.get_competitive_pricing, asins=[asin], item_type="Asin")
            if err:
                return make_response(False, error=err)
            return make_response(True, data=res.payload)

        elif name == "amazon_get_my_fees":
            asin = arguments["asin"]
            price = arguments["price"]
            currency = arguments.get("currency", "EUR")
            is_fba = arguments.get("is_fba", True)
            api = get_product_fees_api()
            res, err = safe_api_call(
                api.get_my_fees_estimate_for_asin,
                asin, price, currency, is_fba=is_fba
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data=res.payload)

        elif name == "amazon_get_account_health":
            api = get_sellers_api()
            account_res, err = safe_api_call(api.get_account)
            if err:
                return make_response(False, error=err)
            part_res, err2 = safe_api_call(api.get_marketplace_participation)
            marketplaces = []
            if not err2 and isinstance(part_res.payload, dict):
                for mkt_id, info in part_res.payload.items():
                    marketplaces.append({
                        "marketplace_id": mkt_id,
                        "name": info.get("marketplace", {}).get("name"),
                        "country": info.get("marketplace", {}).get("countryCode"),
                        "participation": info.get("participation", {}).get("isParticipating")
                    })
            data = {
                "seller_id": _seller_id,
                "account": account_res.payload,
                "marketplaces": marketplaces
            }
            return make_response(True, data=data)

        elif name == "amazon_create_listing":
            sku = arguments["sku"]
            product_type = arguments["product_type"]
            attributes = arguments["attributes"]
            api = get_listings_api()
            body = {
                "productType": product_type,
                "attributes": attributes
            }
            res, err = safe_api_call(
                api.put_listings_item,
                sellerId=_seller_id,
                sku=sku,
                marketplaceIds=[MARKETPLACE_ID],
                body=body
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data={"status": res.payload.get("status"), "sku": sku})

        elif name == "amazon_delete_listing":
            sku = arguments["sku"]
            api = get_listings_api()
            res, err = safe_api_call(
                api.delete_listings_item,
                sellerId=_seller_id,
                sku=sku,
                marketplaceIds=[MARKETPLACE_ID]
            )
            if err:
                return make_response(False, error=err)
            return make_response(True, data={"status": res.payload.get("status"), "sku": sku, "action": "deleted"})

        elif name == "amazon_get_all_listings":
            api = get_reports_api()
            res, err = safe_api_call(
                api.create_report,
                reportType="GET_MERCHANT_LISTINGS_ALL_DATA",
                marketplaceIds=[MARKETPLACE_ID]
            )
            if err:
                return make_response(False, error=err)
            report_id = res.payload.get("reportId")
            payload, err = poll_report(report_id)
            if err:
                return make_response(False, error=err)
            document_id = payload.get("reportDocumentId")
            if not document_id:
                return make_response(False, error="Отсутствует reportDocumentId")
            tmp_path = os.path.join(tempfile.gettempdir(), f"listings_{report_id}.tsv")
            doc_res, err = safe_api_call(api.get_report_document, document_id, download=True, file=tmp_path)
            if err:
                return make_response(False, error=err)
            rows = []
            try:
                with open(tmp_path, "r", encoding="utf-8", newline="") as f:
                    reader = csv.DictReader(f, delimiter="\t")
                    rows = [row for row in reader]
            except Exception as parse_err:
                return make_response(False, error=f"Ошибка парсинга TSV: {parse_err}")
            return make_response(True, data={"count": len(rows), "listings": rows})

        elif name == "amazon_get_sales_report":
            days = arguments.get("days", 30)
            api = get_reports_api()
            end = datetime.now(timezone.utc)
            start = end - timedelta(days=days)
            res, err = safe_api_call(
                api.create_report,
                reportType="GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL",
                marketplaceIds=[MARKETPLACE_ID],
                dataStartTime=start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                dataEndTime=end.strftime("%Y-%m-%dT%H:%M:%SZ")
            )
            if err:
                return make_response(False, error=err)
            report_id = res.payload.get("reportId")
            payload, err = poll_report(report_id, timeout=180)
            if err:
                return make_response(False, error=err)
            document_id = payload.get("reportDocumentId")
            if not document_id:
                return make_response(False, error="Отсутствует reportDocumentId")
            tmp_path = os.path.join(tempfile.gettempdir(), f"sales_{report_id}.tsv")
            doc_res, err = safe_api_call(api.get_report_document, document_id, download=True, file=tmp_path)
            if err:
                return make_response(False, error=err)
            rows = []
            total_revenue = 0.0
            order_count = 0
            try:
                with open(tmp_path, "r", encoding="utf-8", newline="") as f:
                    reader = csv.DictReader(f, delimiter="\t")
                    for row in reader:
                        rows.append(row)
                        try:
                            amt = float(row.get("item-price", 0) or 0)
                            total_revenue += amt
                            order_count += 1
                        except (ValueError, TypeError):
                            pass
            except Exception as parse_err:
                return make_response(False, error=f"Ошибка парсинга TSV: {parse_err}")
            return make_response(True, data={
                "period_days": days,
                "order_count": order_count,
                "total_revenue": round(total_revenue, 2),
                "currency": "EUR",
                "sample": rows[:5]
            })

        elif name == "amazon_get_all_orders":
            api = get_orders_api()
            days = arguments.get("days", 30)
            status = arguments.get("status", "ALL")
            created_after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            kwargs = {
                "MarketplaceIds": [MARKETPLACE_ID],
                "CreatedAfter": created_after,
            }
            if status != "ALL":
                kwargs["OrderStatuses"] = [status]
            res, err = safe_api_call(api.get_orders, **kwargs)
            if err:
                return make_response(False, error=err)
            orders = res.payload.get("Orders", [])
            data = []
            for o in orders:
                order_id = o.get("AmazonOrderId")
                items = []
                if order_id:
                    items_res, items_err = safe_api_call(api.get_order_items, order_id)
                    if not items_err:
                        items = items_res.payload.get("OrderItems", [])
                data.append({
                    "id": order_id,
                    "status": o.get("OrderStatus"),
                    "date": o.get("PurchaseDate"),
                    "total": o.get("OrderTotal", {}).get("Amount", "N/A"),
                    "currency": o.get("OrderTotal", {}).get("CurrencyCode", ""),
                    "items": items
                })
            return make_response(True, data=data)

        elif name == "amazon_switch_marketplace":
            mkt = arguments.get("marketplace")
            if set_marketplace(mkt):
                refresh_seller_id()
                return make_response(True, data={"active_marketplace": MARKETPLACE, "marketplace_id": MARKETPLACE_ID})
            else:
                return make_response(False, error=f"Неверный код маркетплейса: {mkt}")

        elif name == "amazon_list_marketplaces":
            data = [{"code": k, "id": v} for k, v in MARKETPLACE_IDS.items()]
            return make_response(True, data=data)

        else:
            return make_response(False, error=f"Неизвестный инструмент: {name}")

    except Exception as e:
        return make_response(False, error=f"Внутренняя ошибка: {type(e).__name__}: {e}")


async def main():
    sid = refresh_seller_id()
    if sid:
        print(f"[startup] Seller ID detected: {sid}", flush=True)
    else:
        print("[startup] Warning: Seller ID not detected. Some tools may fail until credentials work.", flush=True)

    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
