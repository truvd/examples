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
import time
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
    {"id": 1, "name": "Blue mug", "price": 12.5, "stock": 80, "tags": ["mug", "gift"]},
    {"id": 2, "name": "Tea pot", "price": 34, "stock": 30, "tags": ["tea", "gift"]},
    {"id": 3, "name": "Milk jug", "price": 9, "stock": 45, "tags": ["tea"]},
    {"id": 4, "name": "Gold cup", "price": 120, "stock": 0, "tags": ["mug"]},
]
COUNTRIES = {"France": 4.5, "Canada": 9, "Japan": 12}

signed_in = {}  # token: email
report_tries = {}  # name: how often someone asked for it


# --- Database ---

def run_sql(sql, values=()):
    """Runs one statement. Returns the rows, the new id and how many rows changed."""
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            cursor = connection.execute(sql, values)
            return [dict(row) for row in cursor.fetchall()], cursor.lastrowid, cursor.rowcount
    finally:
        connection.close()


def make_tables():
    run_sql("""create table if not exists orders (id integer primary key autoincrement, email text, product text, count integer,
        total real, country text, state text, placed text)""")
    run_sql("create table if not exists payments (id integer primary key autoincrement, order_id integer, amount real)")
    run_sql("create table if not exists coupons (id integer primary key autoincrement, code text unique, percent integer)")


# --- What the shop can do. Each returns a status and an answer ---

routes = []


def route(method, path):
    """Says which function answers, as in route("GET", "/api/orders/{id}")."""
    pattern = re.compile("^" + path.replace("{id}", r"(\d+)") + "$")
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


@route("GET", "/api/products/{id}")
def product(request, number):
    found = next((p for p in PRODUCTS if p["id"] == int(number)), None)
    return (200, found) if found else (404, {"error": "There is no such product"})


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
    request.cookies = [f"session={token}; Path=/; HttpOnly"]
    return 200, {"token": token, "user": {"name": PEOPLE.get(address, "Guest"), "email": address}}


@route("GET", "/api/me")
@needs_account
def me(request):
    return 200, {"name": PEOPLE.get(request.person, "Guest"), "email": request.person, "nickname": None, "roles": ["buyer", "reviewer"]}


@route("GET", "/api/orders")
@needs_account
def orders(request):
    rows, _, _ = run_sql("select * from orders where email = ? order by id desc limit 50", (request.person,))
    return 200, {"count": len(rows), "items": rows}


@route("POST", "/api/orders")
@needs_account
def place_order(request):
    status, answer = save_order(request.person, request.body)
    return status, answer


def save_order(buyer, wish):
    item = next((p for p in PRODUCTS if p["id"] == wish.get("product_id")), None)
    count, country = wish.get("count", 1), wish.get("country", "France")
    if not item:
        return 404, {"error": "There is no such product"}
    if item["stock"] == 0:
        return 409, {"error": f"{item['name']} is sold out"}
    if not isinstance(count, int) or not 1 <= count <= 20 or country not in COUNTRIES:
        return 422, {"error": "Choose 1 to 20, and a country we ship to"}
    total = item["price"] * count + (0 if item["price"] * count > 50 else COUNTRIES[country])
    order = {"email": buyer, "product": item["name"], "count": count, "total": total, "country": country, "state": "new", "placed": now()}
    _, number, _ = run_sql(f"insert into orders ({', '.join(order)}) values (?, ?, ?, ?, ?, ?, ?)", tuple(order.values()))
    return 201, {"id": number, **order}


def order_of(request, number):
    rows, _, _ = run_sql("select * from orders where id = ? and email = ?", (number, request.person))
    return rows[0] if rows else None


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
    code, percent = request.body.get("code"), request.body.get("percent")
    _, number, _ = run_sql("insert into coupons (code, percent) values (?, ?)", (code, percent))
    return 201, {"id": number, "code": code, "percent": percent}


@route("DELETE", "/api/coupons/{id}")
@needs_account
def remove_coupon(request, number):
    run_sql("delete from coupons where id = ?", (number,))
    return 200, {"ok": True}


@route("GET", "/api/cart")
def cart(request):
    rows, _, _ = run_sql("select percent from coupons where code = ?", (request.query.get("coupon", ""),))
    return 200, {"total": 100 - (rows[0]["percent"] if rows else 0)}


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

def page(file, **values):
    """A page from the folder pages. Values are safe to show, those that end in _html are HTML already."""
    text = (HERE / "pages" / f"{file}.html").read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value) if key.endswith("_html") else html.escape(str(value)))
    return (HERE / "pages" / "frame.html").read_text(encoding="utf-8").replace("{{page_html}}", text)


def goes_to(request, place):
    request.extra = {"Location": place}
    return 303, ""


@route("GET", "/")
def home(request):
    cards = "".join(f"""<li class="product"><b>{p['name']}</b> <span>{p['price']:.2f}</span>
        {'<em>Sold out</em>' if p['stock'] == 0 else f'<a href="/buy?product={p["id"]}">Buy</a>'}</li>""" for p in PRODUCTS)
    return 200, page("home", products_html=cards)


@route("GET", "/buy")
def buy_page(request):
    item = next((p for p in PRODUCTS if str(p["id"]) == request.query.get("product")), PRODUCTS[0])
    options = "".join(f"<option>{name}</option>" for name in COUNTRIES)
    return 200, page("buy", product=item["name"], id=item["id"], countries_html=options)


@route("POST", "/buy")
def buy(request):
    wish = {"product_id": int(request.form["product"]), "count": int(request.form.get("count") or 1), "country": request.form.get("country")}
    status, answer = save_order(request.form.get("email", ""), wish)
    if status != 201:
        return status, page("message", title="That did not work", text=answer["error"])
    gift = " It is wrapped as a gift." if request.form.get("gift") else ""
    return 200, page("message", title="Thank you", text=f"Order {answer['id']} is on its way to {answer['country']}. Total: {answer['total']:.2f}.{gift}")


@route("GET", "/sign-in")
def sign_in_page(request):
    return 200, page("sign-in", problem="")


@route("POST", "/sign-in")
def sign_in_form(request):
    request.body = request.form
    status, answer = sign_in(request)
    if status != 200:
        return status, page("sign-in", problem=answer["error"])
    return goes_to(request, "/account")


@route("GET", "/account")
def account(request):
    if not request.person:
        return goes_to(request, "/sign-in")
    rows = "".join(f"""<tr><td>Order {o['id']}</td><td>{o['product']}</td><td>{o['total']:.2f}</td><td>{o['state']}</td><td><form method="post"
        action="/account/cancel" onsubmit="return confirm('Cancel order {o['id']}?')"><input type="hidden" name="id" value="{o['id']}"><button>Cancel</button>
        </form></td></tr>""" for o in orders(request)[1]["items"])
    return 200, page("account", name=PEOPLE.get(request.person, "Guest"), orders_html=rows)


@route("POST", "/account/cancel")
def cancel_form(request):
    if request.person:
        cancel_order(request, request.form["id"])
    return goes_to(request, "/account")


@route("GET", "/orders.csv")
def export(request):
    if not request.person:
        return goes_to(request, "/sign-in")
    lines = ["id,product,total"] + [f"{o['id']},{o['product']},{o['total']}" for o in orders(request)[1]["items"]]
    request.kind = "text/csv"
    return 200, "\n".join(lines) + "\n"


@route("GET", "/playground")
def playground(request):
    return 200, page("playground")


@route("GET", "/broken")
def broken(request):
    return 200, page("broken")


@route("GET", "/phone")
def phone(request):
    return 200, page("message", title="Sam's phone", text=f"Your sign-in code is {SMS_CODE}")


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
                return self.send(*action(self, *fits.groups()))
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
    DATABASE.unlink(missing_ok=True)


if __name__ == "__main__":
    commands = {"start": start, "stop": stop, "reset": reset, "serve": serve}
    chosen = commands.get(sys.argv[1] if len(sys.argv) > 1 else "")
    if not chosen:
        sys.exit(__doc__)
    chosen()
