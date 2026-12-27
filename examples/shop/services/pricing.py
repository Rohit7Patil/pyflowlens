COUPONS = {"SAVE10": 10, "HALF": 50}


def line_total(item):
    return item["price"] * item["qty"]


def apply_coupon(total, coupon):
    """Take a percentage off when the coupon is known."""
    percent = COUPONS.get(coupon, 0)
    discount = total * percent // 100
    return total - discount
