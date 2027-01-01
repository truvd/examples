"""A small shop to test: an API, web pages and a SQLite database. It needs only Python 3.

python3 shop/shop.py start   opens it on http://localhost:4711 (twice is fine)
python3 shop/shop.py stop    closes it
python3 shop/shop.py reset   closes it and forgets every order
"""
import email.parser
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from base64 import b64encode, urlsafe_b64decode
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from accounts import API_KEY, JWT_SECRET, MFA_KEY, PARTNER, PASSWORD, PEOPLE, SMS_CODE, WEBHOOK_KEY, authenticator_codes

HERE = Path(__file__).resolve().parent
DATABASE, PID, LOG = HERE / "shop.db", HERE / "shop.pid", HERE / "shop.log"
PORT = 4711
ADDRESS = f"http://localhost:{PORT}"

PRODUCTS = [
    {"id": 1, "name": "Blue mug", "kind": "Mugs", "price": 12.5, "stock": 80, "tags": ["mug", "gift"], "about": "Holds a big coffee and keeps it warm. The one we use ourselves."},
    {"id": 2, "name": "Tea pot", "kind": "Tea", "price": 34, "stock": 30, "tags": ["tea", "gift"], "about": "Enough for four cups. The spout does not drip."},
    {"id": 3, "name": "Milk jug", "kind": "Tea", "price": 9, "stock": 45, "tags": ["tea"], "about": "Small, light and easy to pour from."},
    {"id": 4, "name": "Gold cup", "kind": "Mugs", "price": 120, "stock": 0, "tags": ["mug"], "about": "Painted by hand, and gone in a day."},
    {"id": 5, "name": "Travel cup", "kind": "Coffee", "price": 22, "stock": 60, "tags": ["coffee"], "about": "Closes tight, and fits under most machines."},
    {"id": 6, "name": "Espresso set", "kind": "Coffee", "price": 28, "stock": 25, "tags": ["coffee", "gift"], "about": "Two small cups with saucers, for two."},
    {"id": 7, "name": "Big bowl", "kind": "Mugs", "price": 16, "stock": 40, "tags": ["mug"], "about": "For soup, for cereal, or for a very long morning."},
    {"id": 8, "name": "French press", "kind": "Coffee", "price": 45, "stock": 18, "tags": ["coffee"], "about": "Makes a whole pot in four minutes."},
]
COLORS = ["#c9d9ff", "#c3e6d6", "#ffd9cc", "#fbe3ae", "#d5dbe0", "#fff0d9", "#d7ecdb", "#f7d9b8"]  # behind the picture of each
COUNTRIES = {"France": 4.5, "Canada": 9, "Japan": 12}

signed_in = {}  # token: email
carts = {}  # token: {"items": {product id: count}, "coupon": code}
reviews = {}  # product id: what people wrote, newest first
report_tries = {}  # name: how often someone asked for it


# --- Database ---

one_at_a_time = threading.Lock()  # SQLite takes one writer

def run_sql(sql, values=()):
    """Runs one statement. Returns the rows, the new id and how many rows changed."""
    with one_at_a_time:
        connection = sqlite3.connect(DATABASE, timeout=20)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("pragma synchronous = off")  # faster, and nobody misses these orders after a power cut
            with connection:
                cursor = connection.execute(sql, values)
                return [dict(row) for row in cursor.fetchall()], cursor.lastrowid, cursor.rowcount
        finally:
            connection.close()


def make_tables():
    run_sql("pragma journal_mode = wal")  # others can read while the shop writes
    run_sql("""create table if not exists orders (id integer primary key autoincrement, email text, total real, country text,
        state text, placed text)""")
    run_sql("create table if not exists order_items (order_id integer, product text, count integer, price real)")
    run_sql("create table if not exists payments (id integer primary key autoincrement, order_id integer, amount real)")
    run_sql("create table if not exists coupons (id integer primary key autoincrement, code text unique, percent integer)")
    run_sql("insert or ignore into coupons (code, percent) values ('WELCOME10', 10)")


# --- What the shop can do. Each returns a status and an answer ---

routes = []


def route(method, path):
    """Says which function answers, as in route("GET", "/api/orders/{id}")."""
    pattern = re.compile("^" + path.replace("{id}", r"(\d+)").replace("{name}", r"([\w.-]+)") + "$")
    return lambda action: routes.append((method, pattern, action)) or action


def needs_account(action):
    def checked(request, *parts):
        return action(request, *parts) if request.person else (401, {"error": "Sign in first"})
    return checked


@route("GET", "/health")
def health(request):
    return 200, {"ok": True, "folder": str(HERE)}


@route("GET", "/api/products")
def products(request):
    found = [p for p in PRODUCTS if request.query.get("search", "").lower() in p["name"].lower()]
    if request.query.get("sort") in ("price", "name"):
        found.sort(key=lambda p: p[request.query["sort"]])
    return 200, {"count": len(found), "items": found}


def product_with(number):
    return next((p for p in PRODUCTS if str(p["id"]) == str(number)), None)


@route("GET", "/api/products/{id}")
def product(request, number):
    found = product_with(number)
    return (200, found) if found else (404, {"error": "There is no such product"})


@route("GET", "/api/products/{id}/reviews")
def product_reviews(request, number):
    time.sleep(0.8)  # so there is something to wait for
    always = {"name": "Alma", "stars": 5, "text": "Best morning ever.", "photo": None}
    return 200, {"items": reviews.get(int(number), []) + [always]}


@route("GET", "/api/price")
def price(request):
    count = int(request.query.get("count", 1))
    return 200, {"count": count, "price": round(12.5 * count * (0.9 if count >= 10 else 1), 2)}


@route("POST", "/api/users")
def sign_up(request):
    address, password = request.body.get("email") or "", request.body.get("password") or ""
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", address):
        return 422, {"error": "Write a full email address", "field": "email"}
    if len(password) < 8:
        return 422, {"error": "Use at least 8 characters", "field": "password"}
    return 201, {"id": secrets.token_hex(4), "email": address.lower(), "joined": now()}


@route("POST", "/api/sign-in")
def sign_in(request):
    address, code = request.body.get("email") or "sam@example.com", str(request.body.get("code") or "")
    if request.body.get("password") != PASSWORD and code != SMS_CODE:
        return 401, {"error": "Wrong password"}
    if address == "kim@example.com" and code not in authenticator_codes(MFA_KEY):
        return 401, {"error": "Write the code of your authenticator app", "next": "code"}
    token = secrets.token_hex(12)
    signed_in[token] = address
    request.cookies.append(f"session={token}; Path=/; HttpOnly")
    return 200, {"token": token, "user": {"name": PEOPLE.get(address, "Guest"), "email": address}}


@route("GET", "/api/me")
@needs_account
def me(request):
    return 200, {"name": PEOPLE.get(request.person, "Guest"), "email": request.person, "nickname": None, "roles": ["buyer", "reviewer"]}


@route("GET", "/api/orders")
@needs_account
def orders(request):
    rows, _, _ = run_sql("select * from orders where email = ? order by id desc limit 50", (request.person,))
    return 200, {"count": len(rows), "items": [{**row, "items": items_of(row["id"])} for row in rows]}


@route("POST", "/api/orders")
@needs_account
def place_order(request):
    return save_order(request.person, request.body)


def save_order(buyer, wish):
    """Saves an order such as {"items": [{"product_id": 1, "count": 2}], "country": "France", "coupon": "WELCOME10"}."""
    items, country = wish.get("items") or [], wish.get("country", "France")
    coupon = str(wish.get("coupon") or "").strip().upper()
    lines = [(product_with(item.get("product_id")), item.get("count", 1)) for item in items]
    if not lines or country not in COUNTRIES or not all(isinstance(count, int) and 1 <= count <= 20 for _, count in lines):
        return 422, {"error": "Choose 1 to 20 of something, and a country we ship to"}
    for item, _ in lines:
        if not item:
            return 404, {"error": "There is no such product"}
        if item["stock"] == 0:
            return 409, {"error": f"{item['name']} is sold out"}
    if coupon and not percent_of(coupon):
        return 404, {"error": "We don't know this coupon"}
    order = {"email": buyer, "total": costs(lines, country, coupon)["total"], "country": country, "state": "new", "placed": now()}
    _, number, _ = run_sql(f"insert into orders ({', '.join(order)}) values (?, ?, ?, ?, ?)", tuple(order.values()))
    for item, count in lines:
        run_sql("insert into order_items values (?, ?, ?, ?)", (number, item["name"], count, item["price"]))
    return 201, {"id": number, **order, "items": items_of(number)}


def costs(lines, country="France", coupon=None):
    """What a list of products and counts costs, with discount and shipping."""
    subtotal = sum(item["price"] * count for item, count in lines)
    discount = round(subtotal * percent_of(coupon) / 100, 2)
    shipping = 0 if subtotal - discount > 50 or not lines else COUNTRIES[country]
    return {"subtotal": subtotal, "discount": discount, "shipping": shipping, "total": round(subtotal - discount + shipping, 2)}


def percent_of(coupon):
    rows, _, _ = run_sql("select percent from coupons where code = ?", (coupon or "",))
    return rows[0]["percent"] if rows else 0


def items_of(number):
    return run_sql("select product, count, price from order_items where order_id = ?", (number,))[0]


def order_of(request, number):
    rows, _, _ = run_sql("select * from orders where id = ? and email = ?", (number, request.person))
    return {**rows[0], "items": items_of(number)} if rows else None


@route("GET", "/api/orders/{id}")
@needs_account
def one_order(request, number):
    order = order_of(request, number)
    return (200, order) if order else (404, {"error": "You have no such order"})


@route("DELETE", "/api/orders/{id}")
@needs_account
def cancel_order(request, number):
    _, _, gone = run_sql("delete from orders where id = ? and email = ?", (number, request.person))
    return (200, {"ok": True}) if gone else (404, {"error": "You have no such order"})


@route("POST", "/api/orders/{id}/pay")
@needs_account
def pay(request, number):
    order = order_of(request, number)
    if not order:
        return 404, {"error": "You have no such order"}
    _, _, changed = run_sql("update orders set state = 'paid' where id = ? and state = 'new'", (number,))
    if not changed:  # someone was faster
        return 409, {"error": "This order is paid already"}
    _, payment, _ = run_sql("insert into payments (order_id, amount) values (?, ?)", (number, order["total"]))
    return 200, {"id": f"pay_{payment}", "status": "paid", "amount": order["total"]}


@route("GET", "/api/orders/{id}/invoice")
@needs_account
def invoice(request, number):
    """The invoice is written in the background, 2 seconds after the order."""
    order = order_of(request, number)
    if not order or datetime.now(timezone.utc) - datetime.fromisoformat(order["placed"].replace("Z", "+00:00")) < timedelta(seconds=2):
        return 404, {"error": "The invoice is not ready"}
    due = datetime.now(timezone.utc) + timedelta(days=30)
    return 200, {"number": f"INV-{due.year}-{number}", "due": due.strftime("%d/%m/%Y"), "text": f"Please pay {order['total']:.2f} EUR"}


@route("POST", "/api/coupons")
@needs_account
def add_coupon(request):
    code, percent = str(request.body.get("code") or "").strip().upper(), request.body.get("percent")
    if not code:
        return 422, {"error": "Give the coupon a code", "field": "code"}
    if type(percent) is not int or not 1 <= percent <= 100:
        return 422, {"error": "Choose 1 to 100 percent", "field": "percent"}
    _, number, added = run_sql("insert or ignore into coupons (code, percent) values (?, ?)", (code, percent))
    if not added:
        return 409, {"error": f"There is a coupon {code} already", "field": "code"}
    return 201, {"id": number, "code": code, "percent": percent}


@route("DELETE", "/api/coupons/{id}")
@needs_account
def remove_coupon(request, number):
    run_sql("delete from coupons where id = ?", (number,))
    return 200, {"ok": True}


# --- The cart, which a cookie remembers ---

def cart_of(request, make=False):
    cookie = SimpleCookie(request.headers.get("Cookie")).get("cart")
    token = cookie.value if cookie else ""
    if token not in carts and make:
        token = secrets.token_hex(12)
        carts[token] = {"items": {}, "coupon": ""}
        request.cookies.append(f"cart={token}; Path=/; HttpOnly")
    return carts.get(token, {"items": {}, "coupon": ""})


def lines_of(cart):
    return [(product_with(number), count) for number, count in cart["items"].items()]


def told(cart):
    items = [{"product_id": item["id"], "name": item["name"], "count": count, "price": item["price"]} for item, count in lines_of(cart)]
    return {"count": sum(cart["items"].values()), "items": items, "coupon": cart["coupon"], **costs(lines_of(cart), coupon=cart["coupon"])}


@route("GET", "/api/cart")
def show_cart(request):
    return 200, told(cart_of(request))


@route("POST", "/api/cart")
def add_to_cart(request):
    item, count = product_with(request.body.get("product_id")), request.body.get("count", 1)
    if not item or not isinstance(count, int) or not 1 <= count <= 20:
        return 422, {"error": "Choose 1 to 20 of something we have"}
    if item["stock"] == 0:
        return 409, {"error": f"{item['name']} is sold out"}
    cart = cart_of(request, make=True)
    cart["items"][item["id"]] = min(20, cart["items"].get(item["id"], 0) + count)
    return 200, told(cart)


@route("POST", "/api/cart/coupon")
def use_coupon(request):
    code = (request.body.get("coupon") or "").strip().upper()
    if code and not percent_of(code):
        return 404, {"error": "We don't know this coupon"}
    cart = cart_of(request, make=True)
    cart["coupon"] = code
    return 200, told(cart)


@route("POST", "/api/photos")
def photo(request):
    file = request.files.get("photo")
    if not file:
        return 400, {"error": "There is no photo"}
    return 201, {"title": request.form.get("title"), "name": file["name"], "kind": file["kind"], "size": len(file["data"])}


@route("GET", "/api/report")
def report(request):
    """Breaks twice for each name, and then works. So there is something to try again."""
    name = request.query.get("name", "")
    report_tries[name] = report_tries.get(name, 0) + 1
    return (200, {"state": "ready", "tries": report_tries[name]}) if report_tries[name] > 2 else (503, {"error": "Busy, try again"})


@route("GET", "/api/slow")
def slow(request):
    time.sleep(3)
    return 200, {"ok": True}


@route("POST", "/api/webhooks")
def webhook(request):
    """Takes a message only with the right signature, the way payment services sign theirs."""
    wanted = hmac.new(WEBHOOK_KEY.encode(), str(request.body.get("event")).encode(), hashlib.sha256).hexdigest()
    right = hmac.compare_digest(wanted, request.headers.get("X-Signature", ""))
    return (202, {"accepted": True}) if right else (401, {"error": "The signature is wrong"})


# --- Every common way to sign in to an API ---

@route("GET", "/api/partners/key")
def with_key(request):
    return welcome(request.headers.get("X-Api-Key") == API_KEY)


@route("GET", "/api/partners/basic")
def with_basic(request):
    return welcome(request.headers.get("Authorization") == basic_header())


@route("GET", "/api/partners/digest")
def with_digest(request):
    said = dict(re.findall(r'(\w+)="?([^",]+)"?', request.headers.get("Authorization", "")))
    md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
    user = md5(f"{PARTNER}:shop:{PASSWORD}")
    wanted = md5(":".join([user, said.get("nonce", ""), said.get("nc", ""), said.get("cnonce", ""), said.get("qop", ""), md5(f"GET:{request.path}")]))
    if said.get("response") == wanted:
        return welcome(True)
    request.extra = {"WWW-Authenticate": f'Digest realm="shop", qop="auth", nonce="{secrets.token_hex(8)}"'}
    return welcome(False)


@route("GET", "/api/partners/jwt")
def with_jwt(request):
    try:
        head, claims, signature = request.headers.get("Authorization", "").replace("Bearer ", "").split(".")
        decode = lambda part: urlsafe_b64decode(part + "=" * (-len(part) % 4))
        right = hmac.compare_digest(hmac.new(JWT_SECRET.encode(), f"{head}.{claims}".encode(), hashlib.sha256).digest(), decode(signature))
        return welcome(right and json.loads(decode(claims)).get("sub") == PARTNER)
    except ValueError:
        return welcome(False)


@route("POST", "/oauth/token")
def oauth_token(request):
    known = request.headers.get("Authorization") == basic_header()
    if not known and (request.form.get("client_id"), request.form.get("client_secret")) != (PARTNER, PASSWORD):
        return 401, {"error": "invalid_client"}
    token = secrets.token_hex(12)
    signed_in[token] = "partner@example.com"
    return 200, {"access_token": token, "token_type": "Bearer", "expires_in": 3600}


@route("GET", "/api/partners/oauth2")
def with_oauth2(request):
    return welcome(request.person == "partner@example.com")


def basic_header():
    return "Basic " + b64encode(f"{PARTNER}:{PASSWORD}".encode()).decode()


def welcome(right):
    return (200, {"partner": PARTNER}) if right else (401, {"error": "Who are you?"})


# --- Pages ---

def page(request, file, **values):
    """A page from the folder pages. Values are safe to show, those that end in _html are HTML already."""
    def fill(name, given):
        text = (HERE / "pages" / f"{name}.html").read_text(encoding="utf-8")
        safe = {key: str(value) if key.endswith("_html") else html.escape(str(value)) for key, value in given.items()}
        return re.sub(r"{{(\w+)}}", lambda name: safe[name[1]], text)
    in_cart = sum(cart_of(request)["items"].values()) or ""
    return fill("frame", {"title": values.get("title") or file.replace("-", " ").capitalize(), "in_cart": in_cart, "page_html": fill(file, values)})


def goes_to(request, place):
    request.extra = {"Location": place}
    return 303, ""


def picture(item):
    return item["name"].lower().replace(" ", "-")


def color(item):
    return COLORS[item["id"] - 1]


def money(amount):
    return f"{amount:.2f}"


@route("GET", "/files/{name}")
def file(request, name):
    path = HERE / "files" / name
    if not path.is_file():
        return 404, {"error": "There is nothing here"}
    request.kind = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}[path.suffix] + "; charset=utf-8"
    return 200, path.read_text(encoding="utf-8")


@route("GET", "/")
def home(request):
    cards = "".join(f"""<li class="product" data-name="{p['name']}" data-kind="{p['kind']}" data-price="{p['price']}">
        <a href="/products/{p['id']}" tabindex="-1" aria-hidden="true" style="background: {color(p)}"><img src="/files/{picture(p)}.svg" alt=""></a>
        <div><h3><a href="/products/{p['id']}">{p['name']}</a></h3><small class="quiet">{p['kind']}</small>
        <form class="add buy" data-id="{p['id']}" data-name="{p['name']}"><span class="price">€{money(p['price'])}</span>
        <button {'disabled' if p['stock'] == 0 else ''}>{'Sold out' if p['stock'] == 0 else 'Add to cart'}</button></form></div></li>""" for p in PRODUCTS)
    kinds = "".join(f'<button class="plain" type="button" aria-pressed="{str(kind == "All").lower()}">{kind}</button>' for kind in ["All", "Mugs", "Tea", "Coffee"])
    return 200, page(request, "home", title="Mugs, pots and cups", products_html=cards, kinds_html=kinds)


@route("GET", "/products/{id}")
def product_page(request, number):
    item = product_with(number)
    if not item:
        return 404, page(request, "message", title="We don't have that", text="Maybe we did once.", picture="big-bowl")
    gone = item["stock"] == 0
    return 200, page(request, "product", title=item["name"], name=item["name"], id=item["id"], about=item["about"], price=money(item["price"]), picture=picture(item),
                     color=color(item), disabled="disabled" if gone else "", action="Sold out" if gone else "Add to cart", stock="None left" if gone else f"{item['stock']} in stock")


@route("POST", "/products/{id}/reviews")
def write_review(request, number):
    photo = request.files.get("photo")
    kept = f"data:{photo['kind']};base64,{b64encode(photo['data']).decode()}" if photo else None
    review = {"name": request.form["name"], "stars": int(request.form["stars"]), "text": request.form["text"], "photo": kept}
    reviews[int(number)] = [review] + reviews.get(int(number), [])[:19]
    return goes_to(request, f"/products/{number}")


@route("GET", "/cart")
def cart_page(request, problem=""):
    cart = cart_of(request)
    if not cart["items"]:
        return 200, page(request, "message", title="Your cart is empty", text="A blue mug would look good in it.", picture="blue-mug")
    lines = "".join(f"""<div class="line"><img src="/files/{picture(p)}.svg" alt="" style="background: {color(p)}"><b>{p['name']}</b>
        <form method="post" action="/cart"><input type="hidden" name="product" value="{p['id']}"><input name="count" type="number" min="1" max="20" value="{count}" aria-label="How many"></form>
        <span class="price">€{money(p['price'] * count)}</span>
        <form method="post" action="/cart"><input type="hidden" name="product" value="{p['id']}"><input type="hidden" name="count" value="0"><button class="link">Remove</button></form></div>""" for p, count in lines_of(cart))
    sums = {key: money(value) for key, value in costs(lines_of(cart), coupon=cart["coupon"]).items()}
    return 200, page(request, "cart", lines_html=lines, coupon=cart["coupon"], problem=problem, **sums)


@route("POST", "/cart")
def change_cart(request):
    items, number, count = cart_of(request, make=True)["items"], int(request.form["product"]), min(20, int(request.form.get("count") or 0))
    if count > 0 and product_with(number):
        items[number] = count
    else:
        items.pop(number, None)
    return goes_to(request, "/cart")


@route("POST", "/cart/coupon")
def coupon_form(request):
    request.body = request.form
    status, answer = use_coupon(request)
    return goes_to(request, "/cart") if status == 200 else cart_page(request, answer["error"])


@route("GET", "/checkout")
def checkout_page(request, problem=""):
    cart = cart_of(request)
    if not cart["items"]:
        return goes_to(request, "/cart")
    options = "".join(f"<option>{name}</option>" for name in COUNTRIES)
    lines = "".join(f"<p>{count} × {item['name']}</p>" for item, count in lines_of(cart))
    sums = costs(lines_of(cart), coupon=cart["coupon"])
    return 200, page(request, "checkout", email=request.person or "", countries_html=options, lines_html=lines, problem=problem, after=money(sums["subtotal"] - sums["discount"]))


@route("POST", "/checkout")
def checkout(request):
    cart = cart_of(request)
    items = [{"product_id": number, "count": count} for number, count in cart["items"].items()]
    status, order = save_order(request.form.get("email", ""), {"items": items, "country": request.form.get("country"), "coupon": cart["coupon"]})
    if status != 201:
        return checkout_page(request, order["error"])
    cart["items"], cart["coupon"] = {}, ""
    gift = " It is wrapped as a gift." if request.form.get("gift") else ""
    text = f"Order {order['id']} is on its way to {order['country']}. The total is €{money(order['total'])}.{gift}"
    return 200, page(request, "message", title="Thank you", text=text, picture="espresso-set")


@route("GET", "/sign-in")
def sign_in_page(request):
    return 200, page(request, "sign-in", problem="")


@route("POST", "/sign-in")
def sign_in_form(request):
    request.body = request.form
    status, answer = sign_in(request)
    return goes_to(request, "/account") if status == 200 else (status, page(request, "sign-in", problem=answer["error"]))


@route("GET", "/account")
def account(request):
    if not request.person:
        return goes_to(request, "/sign-in")
    cards = "".join(f"""<div class="card order"><b>Order {o['id']}</b><span>{', '.join(f"{i['count']} × {i['product']}" for i in o['items'])}</span>
        <span class="price">€{money(o['total'])}</span><span class="state">{o['state'].capitalize()}</span><form method="post" action="/account/cancel"
        onsubmit="return confirm('Cancel order {o['id']}?')"><input type="hidden" name="id" value="{o['id']}"><button class="link">Cancel</button></form></div>"""
        for o in orders(request)[1]["items"])
    return 200, page(request, "account", name=PEOPLE.get(request.person, "Guest"), orders_html=cards or '<p class="quiet">You have no orders yet.</p>')


@route("POST", "/account/cancel")
def cancel_form(request):
    if request.person:
        cancel_order(request, request.form["id"])
    return goes_to(request, "/account")


@route("GET", "/orders.csv")
def export(request):
    if not request.person:
        return goes_to(request, "/sign-in")
    lines = ["order,product,count,price"] + [f"{o['id']},{i['product']},{i['count']},{i['price']}" for o in orders(request)[1]["items"] for i in o["items"]]
    request.kind = "text/csv"
    return 200, "\n".join(lines) + "\n"


@route("GET", "/broken")
def broken(request):
    return 200, page(request, "broken")


@route("GET", "/phone")
def phone(request):
    return 200, page(request, "message", title="Sam's phone", text=f"Your sign-in code is {SMS_CODE}", picture="travel-cup")


# --- Server ---

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Request(BaseHTTPRequestHandler):
    """One request, with what it sent, who sent it and what else to answer."""

    def answer(self):
        address = urlparse(self.path)
        self.query = {name: values[0] for name, values in parse_qs(address.query).items()}
        self.cookies, self.extra, self.kind = [], {}, None
        self.body, self.form, self.files = {}, {}, {}
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            self.read(data)
        except ValueError:
            return self.send(400, {"error": "This is not JSON"})
        cookie = SimpleCookie(self.headers.get("Cookie")).get("session")
        token = self.headers.get("Authorization", "").replace("Bearer ", "") or (cookie.value if cookie else "")
        self.person = signed_in.get(token)
        for method, pattern, action in routes:
            fits = pattern.match(address.path)
            if fits and method == self.command:
                try:
                    status, reply = action(self, *fits.groups())
                except Exception as problem:  # say it, and stay open
                    traceback.print_exc()
                    status, reply = 500, {"error": f"{type(problem).__name__}: {problem}"}
                return self.send(status, reply)
        self.send(404, {"error": "There is nothing here"})

    do_GET = do_POST = do_DELETE = answer

    def read(self, data):
        kind = self.headers.get("Content-Type", "")
        if kind.startswith("application/x-www-form-urlencoded"):
            self.form = {name: values[0] for name, values in parse_qs(data.decode()).items()}
        elif kind.startswith("multipart/form-data"):
            message = email.parser.BytesParser().parsebytes(b"Content-Type: " + kind.encode() + b"\r\n\r\n" + data)
            for part in message.get_payload():
                name, content = part.get_param("name", header="content-disposition"), part.get_payload(decode=True)
                if part.get_filename():
                    self.files[name] = {"name": part.get_filename(), "kind": part.get_content_type(), "data": content}
                else:
                    self.form[name] = content.decode()
        elif data:
            self.body = json.loads(data)

    def send(self, status, answer):
        is_text = isinstance(answer, str)
        data = (answer if is_text else json.dumps(answer)).encode()
        self.send_response(status)
        self.send_header("Content-Type", self.kind or ("text/html; charset=utf-8" if is_text else "application/json"))
        self.send_header("Content-Length", str(len(data)))
        for cookie in self.cookies:
            self.send_header("Set-Cookie", cookie)
        for name, value in self.extra.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows two shops could take the same port
    request_queue_size = 100


def is_open():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as answer:
            folder = json.load(answer).get("folder")
    except (OSError, ValueError, AttributeError):
        return False
    if folder != str(HERE):  # it has another database
        sys.exit(f"Another program uses port {PORT}: {folder or 'not this shop'}. Close it first")
    return True


def serve():
    server = Server(("127.0.0.1", PORT), Request)
    make_tables()
    PID.write_text(str(os.getpid()))
    server.serve_forever()


def start():
    if not is_open():
        with open(LOG, "a") as log:
            own = {"creationflags": 0x208} if os.name == "nt" else {"start_new_session": True}  # it stays open after this program
            subprocess.Popen([sys.executable, __file__, "serve"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, **own)
    for _ in range(80):
        if is_open():
            return print(f"The shop is open on {ADDRESS}")
        time.sleep(0.1)
    sys.exit(f"The shop did not open. {LOG} says why")


def stop():
    if is_open() and PID.exists():
        os.kill(int(PID.read_text()), signal.SIGTERM)
        while is_open():
            time.sleep(0.1)
    PID.unlink(missing_ok=True)
    print("The shop is closed")


def reset():
    stop()
    for file in HERE.glob("shop.db*"):
        file.unlink()


if __name__ == "__main__":
    commands = {"start": start, "stop": stop, "reset": reset, "serve": serve}
    chosen = commands.get(sys.argv[1] if len(sys.argv) > 1 else "")
    if not chosen:
        sys.exit(__doc__)
    chosen()
