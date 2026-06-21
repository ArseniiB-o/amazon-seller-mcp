"""Amazon Seller MCP Server — управление Amazon через Claude."""
import asyncio
import json
import os
import base64
from pathlib import Path
from typing import Any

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


def get_listings_api():
    from sp_api.api import ListingsItems
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return ListingsItems(credentials=CREDENTIALS, marketplace=mkt)


def get_catalog_api():
    from sp_api.api import CatalogItems
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return CatalogItems(credentials=CREDENTIALS, marketplace=mkt)


def get_pricing_api():
    from sp_api.api import ProductPricing
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return ProductPricing(credentials=CREDENTIALS, marketplace=mkt)


def get_orders_api():
    from sp_api.api import Orders
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return Orders(credentials=CREDENTIALS, marketplace=mkt)


def get_feeds_api():
    from sp_api.api import Feeds
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return Feeds(credentials=CREDENTIALS, marketplace=mkt)


def get_uploads_api():
    from sp_api.api import Uploads
    from sp_api.base import Marketplaces
    mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
    return Uploads(credentials=CREDENTIALS, marketplace=mkt)


app = Server("amazon-seller")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="amazon_list_listings",
            description="Получить список всех активных товаров продавца на Amazon",
            inputSchema={
                "type": "object",
                "properties": {
                    "seller_id": {"type": "string", "description": "ID продавца Amazon (найти в Seller Central → Account Info)"},
                    "status": {"type": "string", "enum": ["BUYABLE", "DISCOVERABLE"], "default": "BUYABLE"}
                },
                "required": ["seller_id"]
            }
        ),
        types.Tool(
            name="amazon_get_listing",
            description="Получить детали конкретного товара по SKU",
            inputSchema={
                "type": "object",
                "properties": {
                    "seller_id": {"type": "string", "description": "ID продавца"},
                    "sku": {"type": "string", "description": "SKU товара (например K1)"}
                },
                "required": ["seller_id", "sku"]
            }
        ),
        types.Tool(
            name="amazon_update_price",
            description="Изменить цену товара по SKU",
            inputSchema={
                "type": "object",
                "properties": {
                    "seller_id": {"type": "string"},
                    "sku": {"type": "string", "description": "SKU товара"},
                    "price": {"type": "number", "description": "Новая цена в EUR"},
                    "currency": {"type": "string", "default": "EUR"}
                },
                "required": ["seller_id", "sku", "price"]
            }
        ),
        types.Tool(
            name="amazon_update_listing_attribute",
            description="Обновить атрибут товара (название, описание, bullet points и др.)",
            inputSchema={
                "type": "object",
                "properties": {
                    "seller_id": {"type": "string"},
                    "sku": {"type": "string"},
                    "attribute_name": {
                        "type": "string",
                        "description": "Имя атрибута: item_name, bullet_point, product_description, purchasable_offer"
                    },
                    "value": {"type": "string", "description": "Новое значение атрибута"}
                },
                "required": ["seller_id", "sku", "attribute_name", "value"]
            }
        ),
        types.Tool(
            name="amazon_list_orders",
            description="Получить последние заказы",
            inputSchema={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "За последние N дней", "default": 30},
                    "status": {
                        "type": "string",
                        "enum": ["Pending", "Unshipped", "Shipped", "Canceled", "ALL"],
                        "default": "ALL"
                    }
                }
            }
        ),
        types.Tool(
            name="amazon_upload_gpsr_document",
            description="Загрузить PDF документ безопасности (GPSR) для товара",
            inputSchema={
                "type": "object",
                "properties": {
                    "pdf_path": {"type": "string", "description": "Полный путь к PDF файлу"},
                    "asin": {"type": "string", "description": "ASIN товара (например B0H52TPLYQ)"}
                },
                "required": ["pdf_path", "asin"]
            }
        ),
        types.Tool(
            name="amazon_get_inventory",
            description="Проверить уровень запасов товаров",
            inputSchema={
                "type": "object",
                "properties": {
                    "seller_id": {"type": "string"},
                    "sku": {"type": "string", "description": "Конкретный SKU (опционально — если не указан, все товары)"}
                },
                "required": ["seller_id"]
            }
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    try:
        if name == "amazon_list_listings":
            api = get_listings_api()
            seller_id = arguments["seller_id"]
            status = arguments.get("status", "BUYABLE")
            res = api.get_listings_items(
                sellerId=seller_id,
                marketplaceIds=[MARKETPLACE_ID],
                status=[status],
                pageSize=50
            )
            items = res.payload.get("items", [])
            result = []
            for item in items:
                result.append({
                    "sku": item.get("sku"),
                    "asin": item.get("asin"),
                    "status": item.get("status"),
                    "summaries": item.get("summaries", [{}])[0].get("itemName", "N/A") if item.get("summaries") else "N/A"
                })
            return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))]

        elif name == "amazon_get_listing":
            api = get_listings_api()
            res = api.get_listings_item(
                sellerId=arguments["seller_id"],
                sku=arguments["sku"],
                marketplaceIds=[MARKETPLACE_ID],
                includedData=["summaries", "attributes", "issues", "offers", "fulfillmentAvailability"]
            )
            return [types.TextContent(type="text", text=json.dumps(res.payload, ensure_ascii=False, indent=2))]

        elif name == "amazon_update_price":
            api = get_listings_api()
            seller_id = arguments["seller_id"]
            sku = arguments["sku"]
            price = arguments["price"]
            currency = arguments.get("currency", "EUR")
            patch = {
                "productType": "HOME_BED_AND_BATH",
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
            res = api.patch_listings_item(
                sellerId=seller_id,
                sku=sku,
                marketplaceIds=[MARKETPLACE_ID],
                body=patch
            )
            return [types.TextContent(type="text", text=f"✅ Цена обновлена: {price} {currency}\nСтатус: {res.payload.get('status')}")]

        elif name == "amazon_update_listing_attribute":
            api = get_listings_api()
            attr = arguments["attribute_name"]
            value = arguments["value"]
            patch = {
                "productType": "HOME_BED_AND_BATH",
                "patches": [
                    {
                        "op": "replace",
                        "path": f"/attributes/{attr}",
                        "value": [{"value": value, "marketplace_id": MARKETPLACE_ID, "language_tag": "de_DE"}]
                    }
                ]
            }
            res = api.patch_listings_item(
                sellerId=arguments["seller_id"],
                sku=arguments["sku"],
                marketplaceIds=[MARKETPLACE_ID],
                body=patch
            )
            return [types.TextContent(type="text", text=f"✅ Атрибут '{attr}' обновлён\nСтатус: {res.payload.get('status')}")]

        elif name == "amazon_list_orders":
            from datetime import datetime, timedelta
            api = get_orders_api()
            days = arguments.get("days", 30)
            status = arguments.get("status", "ALL")
            created_after = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            kwargs = {
                "MarketplaceIds": [MARKETPLACE_ID],
                "CreatedAfter": created_after,
            }
            if status != "ALL":
                kwargs["OrderStatuses"] = [status]
            res = api.get_orders(**kwargs)
            orders = res.payload.get("Orders", [])
            result = []
            for o in orders:
                result.append({
                    "id": o.get("AmazonOrderId"),
                    "status": o.get("OrderStatus"),
                    "date": o.get("PurchaseDate"),
                    "total": o.get("OrderTotal", {}).get("Amount", "N/A"),
                    "currency": o.get("OrderTotal", {}).get("CurrencyCode", ""),
                    "items": o.get("NumberOfItemsShipped", 0) + o.get("NumberOfItemsUnshipped", 0)
                })
            return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))]

        elif name == "amazon_upload_gpsr_document":
            pdf_path = arguments["pdf_path"]
            asin = arguments["asin"]
            if not Path(pdf_path).exists():
                return [types.TextContent(type="text", text=f"❌ Файл не найден: {pdf_path}")]
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()
            api = get_uploads_api()
            content_md5 = base64.b64encode(__import__("hashlib").md5(pdf_bytes).digest()).decode()
            upload_res = api.create_upload_destination_for_resource(
                marketplaceIds=[MARKETPLACE_ID],
                contentMD5=content_md5,
                resource=f"/aplus/2020-11-01/contentDocuments",
                contentType="application/pdf"
            )
            upload_url = upload_res.payload.get("uploadDestinationId")
            return [types.TextContent(
                type="text",
                text=f"📄 Upload destination создан: {upload_url}\n"
                     f"ASIN: {asin}\n"
                     f"Файл: {Path(pdf_path).name} ({len(pdf_bytes)} байт)\n"
                     f"⚠️ Для GPSR документов используй Amazon Seller Central → Compliance раздел напрямую — API GPSR пока в beta."
            )]

        elif name == "amazon_get_inventory":
            from sp_api.api import FbaInventory
            from sp_api.base import Marketplaces
            mkt = getattr(Marketplaces, MARKETPLACE, Marketplaces.DE)
            api = FbaInventory(credentials=CREDENTIALS, marketplace=mkt)
            kwargs = {"details": True, "marketplaceId": MARKETPLACE_ID}
            if "sku" in arguments and arguments["sku"]:
                kwargs["sellerSkus"] = [arguments["sku"]]
            res = api.get_inventory_summaries(**kwargs)
            inventories = res.payload.get("inventorySummaries", [])
            return [types.TextContent(type="text", text=json.dumps(inventories, ensure_ascii=False, indent=2))]

        else:
            return [types.TextContent(type="text", text=f"❌ Неизвестный инструмент: {name}")]

    except Exception as e:
        return [types.TextContent(type="text", text=f"❌ Ошибка: {type(e).__name__}: {e}")]


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
