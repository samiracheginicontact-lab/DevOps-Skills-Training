from fastapi import FastAPI, HTTPException

app = FastAPI(title="Mini Shop · Catalog")
PRODUCTS = [
    {"id": "notebook", "name": "Everyday notebook", "category": "Stationery", "price_cents": 1200, "symbol": "✎", "color": "lavender"},
    {"id": "mug", "name": "Morning mug", "category": "Desk essentials", "price_cents": 1800, "symbol": "☕", "color": "peach"},
    {"id": "headphones", "name": "Focus headphones", "category": "Electronics", "price_cents": 6500, "symbol": "♫", "color": "blue"},
    {"id": "plant", "name": "Little desk plant", "category": "Workspace", "price_cents": 1500, "symbol": "✿", "color": "green"},
    {"id": "lamp", "name": "Reading lamp", "category": "Workspace", "price_cents": 4200, "symbol": "☀", "color": "yellow"},
    {"id": "bottle", "name": "Go-anywhere bottle", "category": "Everyday carry", "price_cents": 2400, "symbol": "◒", "color": "pink"},
]


@app.get("/health/live")
@app.get("/health/ready")
def health():
    return {"status": "ok"}


@app.get("/products")
def products():
    return PRODUCTS


@app.get("/products/{product_id}")
def product(product_id: str):
    for item in PRODUCTS:
        if item["id"] == product_id:
            return item
    raise HTTPException(404, "Product not found")
