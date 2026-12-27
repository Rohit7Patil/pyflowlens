PRODUCTS = [
    {"name": "tea", "price": 120},
    {"name": "coffee", "price": 250},
    {"name": "mug", "price": 399},
]


def find_product(name):
    """Look a product up by name."""
    for product in PRODUCTS:
        if product["name"] == name:
            return product
    raise KeyError(name)
