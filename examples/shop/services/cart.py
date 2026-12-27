from dataclasses import dataclass, field

from services.catalog import find_product
from services.pricing import apply_coupon, line_total


@dataclass
class Cart:
    user: str
    items: list = field(default_factory=list)


CARTS = {}


def cart_for(user):
    """Return the user's cart, creating it the first time."""
    if user not in CARTS:
        CARTS[user] = Cart(user)
    return CARTS[user]


def add_item(user, name, qty):
    product = find_product(name)
    cart = cart_for(user)

    # Merge with an existing line, or add a new one
    for item in cart.items:
        if item["name"] == name:
            item["qty"] += qty
            break
    else:
        cart.items.append({"name": name, "price": product["price"], "qty": qty})

    return cart


def checkout(cart, coupon):
    if not cart.items:
        raise ValueError("your cart is empty")

    # Add up every line
    total = 0
    for item in cart.items:
        total += line_total(item)

    total = apply_coupon(total, coupon)
    receipt = {"user": cart.user, "lines": len(cart.items), "total": total}
    cart.items.clear()
    return receipt
