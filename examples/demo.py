"""Plays three shop requests without a browser, for a quick first look."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "shop"))

from app import app

client = app.test_client()
client.post("/api/cart", json={"user": "asha", "product": "tea", "qty": 2})
client.post("/api/cart", json={"user": "asha", "product": "mug", "qty": 1})
client.post("/api/checkout", json={"user": "asha", "coupon": "SAVE10"})
