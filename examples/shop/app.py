"""A tiny shop: a web page in static/ that talks to this Flask API."""
from flask import Flask, jsonify, request

from services.cart import add_item, cart_for, checkout

app = Flask(__name__, static_folder="static", static_url_path="")


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.post("/api/cart")
def add_to_cart():
    data = request.get_json()

    # Check the request
    if "product" not in data:
        return jsonify(error="no product"), 400

    cart = add_item(data["user"], data["product"], data.get("qty", 1))
    return jsonify(items=cart.items)


@app.post("/api/checkout")
def pay():
    data = request.get_json()
    cart = cart_for(data["user"])

    try:
        receipt = checkout(cart, data.get("coupon"))
    except ValueError as error:
        return jsonify(error=str(error)), 400

    return jsonify(receipt)


if __name__ == "__main__":
    app.run(port=5050, debug=False)
